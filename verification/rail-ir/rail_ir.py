#!/usr/bin/env python3
"""DC voltage drop on the vss, vbn and iref rails of the drawn array (issue #279).

    python3 verification/rail-ir/rail_ir.py            # solve and print the summary
    python3 verification/rail-ir/rail_ir.py --record   # also write records/<stamp>.{json,md}
    python3 verification/rail-ir/rail_ir.py --check    # CI: conservation, coarse vs fine,
                                                       # newest record matches the stream

Computed, not measured. Inputs: the committed layout stream, the generator's
terminal positions (so a resize needs only a rerun), resistances.json,
layout/switching_sequence.json and the sim/unit-gmid record that
spec/sizing/size.py reads. --check
needs the pip `klayout` package (exit 2 without it) and no PDK; --record needs
the PDK, to verify resistances.json against it.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
RECORDS = HERE / "records"
GDS = ROOT / "layout" / "gf180-current-dac-analog.gds"
TABLE = ROOT / "layout" / "switching_sequence.json"

# Full scale at the top of the DR-0011 budget: 21 uA reference, ratio 1.02 high.
I_IREF = 21e-6
RATIO_HIGH = 1.02
T_HOT_C, T_COLD_C = 125, -40
# Low end of the budget, and the nominal load.
LOW_END = (19e-6, 0.98)
NOMINAL = (20e-6, 1.0)
GMID_POINTS = (("gmid_namin", 1.7595), ("gmid_natyp", 2.0))     # measurement, uA
LEVELS = ("1", "2", "3", "4")
CONVERGENCE_TOL = 0.02      # coarse vs fine, as a fraction of the largest cell-to-reference drop
CONSERVATION_TOL = 1e-9     # relative
RECORD_TOL = 0.005          # relative, newest record vs a fresh solve
WORST_KEYS = ("ratio_error", "inl_endpoint_lsb", "inl_bestfit_lsb", "dnl_lsb")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ inputs

def gmid_evidence() -> tuple[str, dict]:
    """(record path, {(process, temp_c): measurements}) for the drawn source device.

    Reads the record that spec/sizing/size.py reads, with its netlist-hash and
    drawn-geometry checks, and requires the whole process x temperature sweep
    of sim/unit-gmid/request.json.
    """
    size = _load("size", ROOT / "spec" / "sizing" / "size.py")
    drawn = size.geometry_um(size.load_analog(ROOT).CS)
    try:
        _, corners = size.load_gmid_evidence(ROOT, drawn)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    req = json.loads((ROOT / "sim" / "unit-gmid" / "request.json").read_text())["corners"]
    want = {(p["name"], t) for p in req["process"] for t in req["temperature_c"]}
    got = {}
    for c in corners:
        m = {x["name"]: x["value"] for x in c["measurements"] if x["status"] == "pass"}
        if c["status"] == "pass" and all(name in m for name, _ in GMID_POINTS):
            got[(c["process"], c["temperature_c"])] = m
    if set(got) != want:
        raise SystemExit(f"{size.GMID_RECORD}: incomplete gm/Id sweep, missing {want - set(got)}")
    return size.GMID_RECORD.as_posix(), got


def gmid_at(process: str, temp_c: int) -> float:
    """gm/Id of the drawn source device at 2.0 uA and one corner."""
    return gmid_evidence()[1][(process, temp_c)]["gmid_natyp"]


def gmid_worst() -> dict:
    """Largest gm/Id of the drawn source device over the recorded sweep."""
    record, corners = gmid_evidence()
    value, process, temp_c, i_ua = max(
        (m[name], p, t, i) for (p, t), m in corners.items() for name, i in GMID_POINTS)
    return {"gmid_per_v": value, "process": process, "temp_c": temp_c,
            "id_ua": i_ua, "record": record}


def resistances() -> dict:
    return json.loads((HERE / "resistances.json").read_text())


def resistance_set(res: dict, metal: str, via: str, temp_c: float):
    return mix_set(res, {"metal": dict.fromkeys(LEVELS, metal),
                         "via": dict.fromkeys(LEVELS, via)}, temp_c)


def mix_set(res: dict, mix: dict, temp_c: float = T_HOT_C):
    """Per-level resistances. `mix` {"metal": {level: min|nom|max},
    "via": {level: min|nom|max|ideal}}. "ideal" is 1e-4 of max and stands for the
    techlef via minimum of 0 ohm."""
    k = 1 + res["tc1_per_k"] * (temp_c - res["tnom_c"])
    rsh = {int(lv): r * k for lv, r in res["metal_ohm_per_sq"]["max"].items()}
    rsh.update({int(lv): res["metal_ohm_per_sq"][c][lv] * k for lv, c in mix["metal"].items()})
    via = res["via_ohm_per_cut"]
    rvia = {int(lv): (via["max"] * 1e-4 if c == "ideal" else via[c]) * k
            for lv, c in mix["via"].items()}
    return rsh, rvia


def covered_mixes() -> list[dict]:
    """Every metal level at min or max with every via level at max or ideal (256),
    and every other via level at nominal with the metal at max (15)."""
    def mix(metal, via_mask, low):
        return {"metal": {lv: "min" if metal >> i & 1 else "max" for i, lv in enumerate(LEVELS)},
                "via": {lv: low if via_mask >> i & 1 else "max" for i, lv in enumerate(LEVELS)}}
    return ([mix(m, v, "ideal") for m in range(16) for v in range(16)]
            + [mix(0, v, "nom") for v in range(1, 16)])


def mix_label(mix: dict) -> str:
    low = [f"M{lv} {c}" for lv, c in mix["metal"].items() if c != "max"]
    low += [f"Via{lv} {c}" for lv, c in mix["via"].items() if c != "max"]
    return ", ".join(low) if low else "all max"


def verify_pdk(res: dict) -> None:
    pin = json.loads((ROOT / "sim" / "pdk.json").read_text())
    if pin["revision"] != res["pdk_revision"]:
        raise SystemExit("resistances.json pdk_revision differs from sim/pdk.json")
    roots = [os.environ.get("PDK_ROOT")] + pin["roots"]
    for r in filter(None, roots):
        base = Path(r).expanduser() / "ciel/gf180mcu/versions" / pin["revision"] / pin["variant"]
        if base.is_dir():
            break
    else:
        raise SystemExit("PDK not found: --record verifies resistances.json against it")
    for corner in ("min", "nom", "max"):
        layer, metal, via = None, {}, set()
        for line in (base / res["techlef"].format(corner=corner)).read_text().splitlines():
            m = re.match(r"LAYER (\w+)", line)
            if m:
                layer = m[1]
            m = re.match(r"\s*RESISTANCE (RPERSQ )?([\d.]+) ;", line)
            if m and layer and layer.startswith("Metal") and m[1]:
                metal[layer[5:]] = float(m[2])
            if m and layer and layer.startswith("Via") and not m[1] and len(layer) == 4:
                via.add(float(m[2]))
        if metal != res["metal_ohm_per_sq"][corner] or via != {res["via_ohm_per_cut"][corner]}:
            raise SystemExit(f"resistances.json differs from the {corner} techlef: {metal} {via}")
    spice = (base / res["ngspice_model"]).read_text()
    tcs = set(re.findall(r"^\.subckt rm[1-4] .*? r_tc1=([\d.e+-]+)", spice, re.M))
    if {float(t) for t in tcs} != {res["tc1_per_k"]}:
        raise SystemExit(f"rm1..rm4 r_tc1 in the ngspice model is {tcs}")
    rsh = [eval_sum(x) for x in re.findall(r"^\.param rsh_rm[1-4]=(.*)$", spice, re.M)]
    if max(rsh) > res["metal_ohm_per_sq"]["max"]["1"]:
        raise SystemExit(f"ngspice sheet resistance {max(rsh)} exceeds the techlef max")


def eval_sum(text: str) -> float:
    """'0.09+0.012' or 0.09 from a .param line."""
    return sum(float(t) for t in re.findall(r"[+-]?\d*\.?\d+(?:e-?\d+)?", text.strip("' ")))


# ------------------------------------------------------------------ layout

class Layout:
    """The committed stream: net geometry, and where every cell's terminals are."""

    def __init__(self, gds: Path = GDS):
        import klayout.db as db

        gen = _load("gen_array", ROOT / "layout" / "gen_array.py")
        net = _load("network", HERE / "network.py")
        self.gen, self.net = gen, net
        ly = db.Layout()
        ly.read(str(gds))
        top = ly.top_cell()
        self.geo = net.Geometry(db, top, {i: ly.layer(*gen.M[i]) for i in gen.M},
                                {i: ly.layer(*gen.V[i]) for i in gen.V})
        scratch = db.Layout()
        scratch.dbu = gen.DBU
        lib = gen.Lib(scratch)
        g = gen.Geom(lib)
        self.g = g
        labels = {}
        for lvl in gen.M:
            li = ly.find_layer(gen.M[lvl][0], gen.LABEL_DT)
            if li is not None:
                for s in top.shapes(li).each():
                    labels[s.text_string] = (lvl, s.text.x, s.text.y)
        self.labels = labels
        units, bias = [], []

        def walk(cell, x, y, path):
            for inst in cell.each_inst():
                name = inst.cell.name
                for p in gen.placement_origins(inst):
                    if name == "unit_cell":
                        units.append((x + p.x, y + p.y, path))
                    elif name == "bias":
                        for sub in inst.cell.each_inst():
                            if sub.cell.name == "prim_cs":
                                bb = sub.bbox()
                                bias.append((x + p.x + bb.left, y + p.y + bb.bottom))
                    elif name not in ("dummy_cell", "driver") and not name.startswith("prim_"):
                        walk(inst.cell, x + p.x, y + p.y, path + (name,))

        walk(top, 0, 0, ())
        units.sort(key=lambda u: (u[1], u[0]))
        bias.sort()
        if (len(units), len(bias)) != (gen.N_LIVE_UNITS, gen.IREF_MIRROR_UNITS):
            raise SystemExit(f"found {len(units)} array and {len(bias)} reference units")
        self.units, self.bias = units, bias

        def term(prim, t, x, y):
            b = lib.terms[prim][t].moved(x, y)
            return (1, (b.left, b.bottom, b.right, b.top))

        cells = [(f"u{i}", x, y) for i, (x, y, _) in enumerate(units)]
        refs = [(f"r{k}", x, y) for k, (x, y) in enumerate(bias)]
        self.ports = {"vss": {}, "vbn": {}, "iref": {}}
        for name, x, y in cells + refs:
            self.ports["vss"][name] = term("prim_cs", "S", x, y)
            self.ports["vbn"][name] = term("prim_cs", "G", x, y)
        for name, x, y in cells:
            self.ports["iref"][name] = term("prim_cas", "G", x, y + g.y1)
        for name, x, y in refs:
            self.ports["vbn"][name + "d"] = term("prim_cs", "D", x, y)
            self.ports["vbn"][name + "s"] = term("prim_cas", "S", x, y + g.y1)
            self.ports["iref"][name] = term("prim_cas", "D", x, y + g.y1)

        def at(lvl, x, y):
            return (lvl, (x - gen.W // 2, y - gen.W // 2, x + gen.W // 2, y + gen.W // 2))

        # external connection: the pin labels
        for n in ("vss", "iref"):
            self.ports[n]["pin"] = at(*labels[n])
        # alternative vss connection points, for the sensitivity table
        lvl, lx, ly_top = labels["vss"]
        far = (g.px * (gen.SIDE * gen.EL + 2 * gen.RING - 1)
               + gen.cx(lib.terms["prim_cs"]["S"]))
        self.ports["vss"]["top_far"] = at(lvl, far, ly_top)
        self.ports["vss"]["bottom"] = at(lvl, lx, gen.RAIL_BOT["vss"])
        self.ports["vss"]["bottom_far"] = at(lvl, far, gen.RAIL_BOT["vss"])
        self.net_ids = {
            "vss": self.geo.net_at(*self._centre("vss", "pin")),
            "iref": self.geo.net_at(*self._centre("iref", "pin")),
            "vbn": self.geo.net_at(*self._centre("vbn", "r0")),
        }
        if len(set(self.net_ids.values())) != 3:
            raise SystemExit(f"vss / vbn / iref are not three separate nets: {self.net_ids}")

    def _centre(self, net, port):
        lvl, (x0, y0, x1, y1) = self.ports[net][port]
        return lvl, (x0 + x1) // 2, (y0 + y1) // 2

    def network(self, name: str, fine: bool):
        return self.net.Network(self.geo, self.net_ids[name], self.ports[name], fine)


# ------------------------------------------------------------------ solving

def currents(load=(I_IREF, RATIO_HIGH)) -> tuple[float, float]:
    """(per array unit, per reference unit) for (reference current, mirror ratio
    relative to nominal); by default the top of the budget."""
    iref, ratio = load
    return iref / 10 * ratio, iref / 10


def vss_currents(lay: Layout, load) -> dict[str, float]:
    i_cell, i_ref = currents(load)
    inj = {f"u{i}": i_cell for i in range(len(lay.units))}
    inj.update({f"r{k}": i_ref for k in range(len(lay.bias))})
    return inj


class Solution:
    """Voltages at every unit for one mesh and resistance set, gm/Id applied."""

    def __init__(self, lay: Layout, nets: dict, rsh, rvia, gmid: float, ground=("pin",),
                 load=(I_IREF, RATIO_HIGH)):
        n_u, n_r = len(lay.units), len(lay.bias)
        _, i_ref = currents(load)
        net = nets["vss"]
        inj = vss_currents(lay, load)
        fac = net.factor(rsh, rvia, ground)
        v = fac.solve(inj)
        total = sum(inj.values())
        self.injected_a, self.returned_a = total, fac.ground_current(v)
        self.v_cell = [net.port_voltage(v, f"u{i}") for i in range(n_u)]
        self.v_ref = [net.port_voltage(v, f"r{k}") for k in range(n_r)]
        self.gate_cell = [0.0] * n_u
        self.gate_ref = [0.0] * n_r
        self.iref_cell = [0.0] * n_u
        self.iref_ref = [0.0] * n_r
        if "vbn" in nets:
            # Each reference source sinks a current shifted by its own source
            # voltage; the cascodes deliver equal currents; vbn carries the rest.
            net = nets["vbn"]
            mean = sum(self.v_ref) / n_r
            inj = {}
            for k, vr in enumerate(self.v_ref):
                inj[f"r{k}s"] = i_ref
                inj[f"r{k}d"] = -i_ref * (1 - gmid * (vr - mean))
            w = net.factor(rsh, rvia, ("r0",)).solve(inj)
            self.gate_cell = [net.port_voltage(w, f"u{i}") for i in range(n_u)]
            self.gate_ref = [net.port_voltage(w, f"r{k}") for k in range(n_r)]
        if "iref" in nets:
            net = nets["iref"]
            w = net.factor(rsh, rvia, ("pin",)).solve({f"r{k}": -i_ref for k in range(n_r)})
            self.iref_cell = [net.port_voltage(w, f"u{i}") for i in range(n_u)]
            self.iref_ref = [net.port_voltage(w, f"r{k}") for k in range(n_r)]
        # gate-source shift relative to the reference mean: positive lowers the current
        u_ref = [s - g for s, g in zip(self.v_ref, self.gate_ref)]
        self.u_ref_mean = sum(u_ref) / n_r
        self.du_cell = [s - g - self.u_ref_mean for s, g in zip(self.v_cell, self.gate_cell)]
        self.delta = [-gmid * d for d in self.du_cell]   # relative current error per array unit
        self.ratio_error = sum(self.delta) / n_u


def linearity(lay: Layout, delta: list[float]) -> dict:
    """Static INL / DNL of the deterministic per-unit errors over all 1024 codes."""
    table = json.loads(TABLE.read_text())
    n_bits = len(lay.gen.BINARY_UNITS)
    group: dict[str, float] = {}
    for (_, _, path), d in zip(lay.units, delta):
        key = path[-1]
        group[key] = group.get(key, 0.0) + 1 + d
    unary = [group[s["cell"]] for s in sorted(table["sites"], key=lambda s: s["position"])
             if s["role"] == "unary"]
    binary = [group[f"elem_b{j}"] for j in range(n_bits)]
    out = []
    thermo = [0.0]
    for x in unary:
        thermo.append(thermo[-1] + x)
    for code in range(lay.gen.N_LIVE_UNITS + 1):
        lo = code % (1 << n_bits)
        out.append(thermo[code >> n_bits] + sum(b for j, b in enumerate(binary) if lo >> j & 1))
    n = len(out)
    lsb = (out[-1] - out[0]) / (n - 1)
    endpoint = [(y - out[0]) / lsb - c for c, y in enumerate(out)]
    xm, ym = (n - 1) / 2, sum(out) / n
    slope = (sum((c - xm) * (y - ym) for c, y in enumerate(out))
             / sum((c - xm) ** 2 for c in range(n)))
    best = [(y - ym - slope * (c - xm)) / slope for c, y in enumerate(out)]
    dnl = [(b - a) / lsb - 1 for a, b in zip(out, out[1:])]
    worst = max(range(n), key=lambda c: abs(endpoint[c]))
    return {"inl_endpoint_lsb": max(map(abs, endpoint)), "inl_endpoint_code": worst,
            "inl_bestfit_lsb": max(map(abs, best)), "dnl_lsb": max(map(abs, dnl))}


def summary(lay: Layout, s: Solution) -> dict:
    g_ref = s.gate_ref
    return {
        "injected_a": s.injected_a,
        "returned_a": s.returned_a,
        "v_cell_min_v": min(s.v_cell), "v_cell_max_v": max(s.v_cell),
        "v_ref_min_v": min(s.v_ref), "v_ref_max_v": max(s.v_ref),
        "v_ref_mean_v": sum(s.v_ref) / len(s.v_ref),
        "v_cell_mean_v": sum(s.v_cell) / len(s.v_cell),
        "cell_to_cell_v": max(s.v_cell) - min(s.v_cell),
        "ref_to_cell_max_v": max(abs(c - r) for c in (min(s.v_cell), max(s.v_cell))
                                 for r in (min(s.v_ref), max(s.v_ref))),
        "cell_to_ref_mean_max_v": max(map(abs, s.du_cell)),
        "vbn_array_spread_v": max(s.gate_cell) - min(s.gate_cell),
        "vbn_ref_spread_v": max(g_ref) - min(g_ref),
        "iref_array_spread_v": max(s.iref_cell) - min(s.iref_cell),
        "iref_pin_to_ref_v": max(map(abs, s.iref_ref)),
        "unit_error_min": min(s.delta), "unit_error_max": max(s.delta),
        "ratio_error": s.ratio_error,
        **linearity(lay, s.delta),
    }


def convergence(coarse: Solution, fine: Solution) -> float:
    """Largest coarse-fine difference of a cell's drop, as a fraction of the largest drop."""
    return (max(abs(a - b) for a, b in zip(coarse.du_cell, fine.du_cell))
            / max(map(abs, fine.du_cell)))


def solve_bound(lay: Layout):
    """(coarse, fine, nets_coarse, nets_fine) with every resistance at max."""
    res, gmid = resistances(), gmid_worst()["gmid_per_v"]
    rsh, rvia = resistance_set(res, "max", "max", T_HOT_C)
    out = []
    for fine in (False, True):
        nets = {n: lay.network(n, fine) for n in ("vss", "vbn", "iref")}
        out.append((Solution(lay, nets, rsh, rvia, gmid), nets))
    return out[0][0], out[1][0], out[0][1], out[1][1]


def check_solutions(coarse: Solution, fine: Solution) -> list[str]:
    errs = []
    for label, s in (("coarse", coarse), ("fine", fine)):
        if abs(s.returned_a - s.injected_a) > CONSERVATION_TOL * s.injected_a:
            errs.append(f"{label}: {s.returned_a} A leaves vss, {s.injected_a} A injected")
    c = convergence(coarse, fine)
    if c > CONVERGENCE_TOL:
        errs.append(f"coarse and fine networks differ by {c:.3%} (> {CONVERGENCE_TOL:.0%})")
    return errs


def sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def current_inputs(lay: Layout) -> dict:
    res = resistances()
    pin = json.loads((ROOT / "sim" / "pdk.json").read_text())
    return {"gds": {"path": GDS.relative_to(ROOT).as_posix(), "sha256": sha(GDS)},
            "switching_sequence_sha256": sha(TABLE),
            "pdk_revision": pin["revision"],
            "resistances": res,
            "gmid": gmid_worst(),
            "i_array_unit_a": currents()[0], "i_reference_unit_a": currents()[1],
            "connection": {"net": "vss", "label_level_x_y_dbu": list(lay.labels["vss"])}}


def differs(a: float, b: float, scale: float | None = None) -> bool:
    return abs(a - b) > RECORD_TOL * (abs(a) if scale is None else scale)


def compare_record(rec: dict, inputs: dict, bound: dict, cells: dict,
                   worst: dict) -> list[str]:
    """Everything in a record that the spec consumes, against a fresh solve.
    `worst` {metric: coarse value at the record's worst-case mix}."""
    errs = [f"input {key} differs from the record" for key, val in inputs.items()
            if rec["inputs"].get(key) != val]
    for key, b in bound.items():
        # the returned current is checked by conservation, and equals injected_a
        a = rec["bound"].get(key)
        if a is None or differs(a, b):
            errs.append(f"{key} is {a}, a fresh solve gives {b}")
    flat = lambda t: ([v for row in t["array_rows"] for v in row]
                      + t["reference_left_to_right"])
    a, b = flat(rec["vss_at_units"]), flat(cells)
    scale = max(abs(v) for v in b if v is not None)
    if len(a) != len(b) or any((x is None) != (y is None)
                               or (x is not None and differs(x, y, scale))
                               for x, y in zip(a, b)):
        errs.append("vss_at_units differs from a fresh solve")
    for key, b in worst.items():
        w = rec["worst_case"][key]
        if differs(w["coarse"], b):
            errs.append(f"worst-case {key} is {w['coarse']} coarse, a fresh solve gives {b}")
        if abs(w["value"] - w["coarse"]) > CONVERGENCE_TOL * abs(w["coarse"]):
            errs.append(f"worst-case {key}: fine {w['value']} and coarse {w['coarse']} differ")
        if abs(w["value"]) < abs(rec["bound"][key]):
            errs.append(f"worst-case {key} is smaller than the all-max solve")
    return errs


def check_record(lay: Layout, fine: Solution, nets_coarse: dict) -> list[str]:
    paths = sorted(RECORDS.glob("*.json"))
    if not paths:
        return ["no record under verification/rail-ir/records/"]
    rec = json.loads(paths[-1].read_text())
    res, gmid = resistances(), gmid_worst()["gmid_per_v"]
    solved, worst = {}, {}
    for key, w in rec.get("worst_case", {}).items():
        label = mix_label(w["mix"])
        if label not in solved:
            solved[label] = summary(lay, Solution(lay, {"vss": nets_coarse["vss"]},
                                                  *mix_set(res, w["mix"]), gmid))
        worst[key] = solved[label][key]
    if set(worst) != set(WORST_KEYS):
        errs = ["record has no complete worst_case"]
    else:
        errs = compare_record(rec, current_inputs(lay), summary(lay, fine),
                              cell_tables(lay, fine), worst)
    return [f"{paths[-1].name}: {e}: rerun with --record and update decision record 0011"
            for e in errs]


# ------------------------------------------------------------------ record

def extras(lay: Layout, nets: dict) -> dict:
    """Sensitivity runs on the coarse network: corners, connection points, layers,
    widths, mix."""
    res, gmid = resistances(), gmid_worst()["gmid_per_v"]
    only = {"vss": nets["vss"]}
    keys = ("cell_to_cell_v", "cell_to_ref_mean_max_v", "ratio_error",
            "inl_endpoint_lsb", "inl_bestfit_lsb", "dnl_lsb")

    def run(rsh, rvia, ground=("pin",), use=only, gm=gmid, load=(I_IREF, RATIO_HIGH)):
        s = summary(lay, Solution(lay, use, rsh, rvia, gm, ground, load))
        return {k: s[k] for k in keys}

    hot = resistance_set(res, "max", "max", T_HOT_C)
    out = {"conditions": {}, "connection": {}, "without_layer": {}, "wider": {}}
    for label, metal, via, temp, gm in (
            ("all max: max R at 125 C, largest gm/Id (ff, -40 C)", "max", "max", T_HOT_C, gmid),
            ("same temperature: max R and ff gm/Id at 125 C", "max", "max", T_HOT_C,
             gmid_at("ff", 125)),
            ("same temperature: max R and ff gm/Id at -40 C", "max", "max", T_COLD_C,
             gmid_at("ff", -40)),
            ("high load: nom R at 25 C, tt gm/Id at 27 C", "nom", "nom", 25, gmid_at("tt", 27))):
        out["conditions"][label] = run(*resistance_set(res, metal, via, temp), use=nets, gm=gm)
    out["conditions"]["nominal load (20 uA, ratio 1.00): nom R at 25 C, tt gm/Id at 27 C"] = run(
        *resistance_set(res, "nom", "nom", 25), use=nets, gm=gmid_at("tt", 27), load=NOMINAL)
    for label, ground in (("vss pin label, top rail (assumed)", ("pin",)),
                          ("far end of the top rail", ("top_far",)),
                          ("bottom rail, under the label", ("bottom",)),
                          ("far end of the bottom rail", ("bottom_far",)),
                          ("top and bottom rails together", ("pin", "bottom"))):
        out["connection"][label] = run(*hot, ground=ground)
    tiny = 1e-4
    for label in ("M1", "M2", "M3", "M4", "vias"):
        rsh, rvia = dict(hot[0]), dict(hot[1])
        if label == "vias":
            rvia = {k: v * tiny for k, v in rvia.items()}
        else:
            rsh[int(label[1])] *= tiny
        out["without_layer"][label] = run(rsh, rvia)
    # sheet resistance divided by k stands for wires k times wider, vias unchanged
    for label, layers in (("M2 and M4 (horizontal)", (2, 4)), ("M3 (vertical)", (3,)),
                          ("M1 to M4", (1, 2, 3, 4))):
        for k in (2, 4, 8, 16):
            rsh = {lv: r / k if lv in layers else r for lv, r in hot[0].items()}
            out["wider"][f"{label} x{k}"] = run(rsh, hot[1])
    return out


def worst_cases(lay: Layout, nets_c: dict, nets_f: dict, fine: Solution) -> tuple[dict, dict]:
    """Largest magnitude of each metric over covered_mixes(), each metric on its
    own: screened on the coarse `vss` mesh, then solved on the fine mesh of all
    three nets. Also the low end of the budget at the worst-ratio mix."""
    res, gmid = resistances(), gmid_worst()["gmid_per_v"]
    screened = []
    for mix in covered_mixes():
        s = Solution(lay, {"vss": nets_c["vss"]}, *mix_set(res, mix), gmid)
        screened.append((mix, summary(lay, s)))
    base = summary(lay, fine)
    solved, worst = {}, {}
    for key in WORST_KEYS:
        mix, coarse = max(screened, key=lambda c: abs(c[1][key]))
        label = mix_label(mix)
        if label not in solved:
            solved[label] = summary(lay, Solution(lay, nets_f, *mix_set(res, mix), gmid))
        value = max(solved[label][key], base[key], key=abs)
        worst[key] = {"value": value, "coarse": coarse[key], "mix": mix}
    low = Solution(lay, nets_c, *mix_set(res, worst["ratio_error"]["mix"]), gmid, load=LOW_END)
    i_cell, i_ref = currents(LOW_END)
    return worst, {"reference_a": LOW_END[0], "ratio": LOW_END[1], "i_array_unit_a": i_cell,
                   "i_reference_unit_a": i_ref, "ratio_error": low.ratio_error}


def cell_tables(lay: Layout, s: Solution) -> dict:
    """vss at every unit, in microvolts above the connection point."""
    px, py = lay.g.px, lay.g.py
    n = lay.gen.SIDE * lay.gen.EL + 2 * lay.gen.RING
    grid = [[None] * n for _ in range(n)]
    for (x, y, _), v in zip(lay.units, s.v_cell):
        grid[y // py][x // px] = round(v * 1e6, 3)
    return {"unit": "uV above the vss connection point",
            "array": "rows from the bottom, columns from the left; null is a dummy",
            "array_rows": grid,
            "reference_left_to_right": [round(v * 1e6, 3) for v in s.v_ref]}


def write_record(lay: Layout, coarse: Solution, fine: Solution, nets_c, nets_f) -> Path:
    worst, low_end = worst_cases(lay, nets_c, nets_f, fine)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    rec = {
        "schema_version": 2,
        "kind": "computed, not measured",
        "inputs": current_inputs(lay),
        "network": {n: {"nodes_coarse": nets_c[n].n, "nodes_fine": nets_f[n].n} for n in nets_f},
        "checks": {"conservation_relative": abs(fine.returned_a - fine.injected_a) / fine.injected_a,
                   "coarse_vs_fine": convergence(coarse, fine),
                   "coarse_vs_fine_tolerance": CONVERGENCE_TOL},
        "bound": summary(lay, fine),
        "worst_case": worst,
        "covered_mixes": len(covered_mixes()),
        "low_end": low_end,
        "sensitivity": extras(lay, nets_c),
        "vss_at_units": cell_tables(lay, fine),
    }
    RECORDS.mkdir(exist_ok=True)
    path = RECORDS / f"{stamp}.json"
    path.write_text(json.dumps(rec, indent=1) + "\n")
    path.with_suffix(".md").write_text(markdown(rec, stamp))
    return path


def markdown(rec: dict, stamp: str) -> str:
    b, inp, chk = rec["bound"], rec["inputs"], rec["checks"]
    gm = inp["gmid"]
    mv = lambda v: f"{v * 1e3:.3f} mV"
    pc = lambda v: f"{v * 100:+.3f} %"
    lsb = lambda v: f"{v:.3f} LSB"
    low = rec["low_end"]
    lines = [
        f"# Rail voltage-drop record {stamp}", "",
        "**Computed, not measured.** A DC resistor network meshed from the drawn metal of",
        "`vss`, `vbn` and `iref`; first-order gm/Id conversion. No random mismatch, no",
        "gradient, no switching transient, no substrate or diffusion conduction, no contact",
        "resistance. Method and assumptions: [`../README.md`](../README.md).", "",
        f"- Stream `{inp['gds']['path']}`, `{inp['gds']['sha256']}`",
        f"- Resistances from PDK `{inp['resistances']['pdk_revision']}` (`resistances.json`)",
        f"- gm/Id {gm['gmid_per_v']} per volt ({gm['process']}, {gm['temp_c']} C, "
        f"{gm['id_ua']} uA), `{gm['record']}`",
        f"- Loads: {inp['i_array_unit_a'] * 1e6:.3f} uA per array unit, "
        f"{inp['i_reference_unit_a'] * 1e6:.3f} uA per reference unit; connection at the "
        "`vss` pin label (top M4 rail)",
        "- Mismatch model: none (deterministic). Monte Carlo samples: 0. Gradient: not modelled.",
        "",
        "## Worst case over the covered resistance mixes (125 C, largest gm/Id)", "",
        f"{rec['covered_mixes']} mixes: each metal level at min or max with each via level at max",
        "or ideal (256), and each via level at max or nominal with the metal at max (15 more).",
        "Each metric takes its own worst mix, solved on the fine mesh. These are the",
        "largest values over the cases covered, within the fixed-load first-order model;",
        "resistances between the covered values are not searched.", "",
        "| quantity | worst | mix (levels not at max) |", "|---|---|---|",
        *[f"| {name} | **{fmt(rec['worst_case'][k]['value'])}** | "
          f"{mix_label(rec['worst_case'][k]['mix'])} |" for k, name, fmt in (
              ("ratio_error", "mirror ratio change", pc),
              ("inl_endpoint_lsb", "static INL, endpoint", lsb),
              ("inl_bestfit_lsb", "static INL, best-fit", lsb),
              ("dnl_lsb", "static DNL", lsb))],
        "",
        f"Low end of the budget ({low['reference_a'] * 1e6:.0f} uA, ratio {low['ratio']}): "
        f"{low['i_array_unit_a'] * 1e6:.3f} uA per array unit, "
        f"{low['i_reference_unit_a'] * 1e6:.3f} uA per reference unit, ratio change "
        f"{pc(low['ratio_error'])} at the worst-ratio mix (coarse mesh).", "",
        "## All sheet and via resistances at max (125 C, largest gm/Id)", "",
        "| quantity | value |", "|---|---|",
        f"| vss at array units, min to max | {mv(b['v_cell_min_v'])} to {mv(b['v_cell_max_v'])} |",
        f"| vss at reference units, min to max | {mv(b['v_ref_min_v'])} to {mv(b['v_ref_max_v'])} |",
        f"| largest difference between two array units | {mv(b['cell_to_cell_v'])} |",
        f"| largest difference, a reference unit and an array unit | {mv(b['ref_to_cell_max_v'])} |",
        f"| `vbn` spread over array gates / reference gates | {b['vbn_array_spread_v'] * 1e6:.0f} uV / "
        f"{b['vbn_ref_spread_v'] * 1e6:.0f} uV |",
        f"| `iref` spread over array cascode gates | {b['iref_array_spread_v'] * 1e3:.2f} mV |",
        f"| `iref` pin to reference cascode drains | {mv(b['iref_pin_to_ref_v'])} |",
        f"| unit current error, min to max | {pc(b['unit_error_min'])} to {pc(b['unit_error_max'])} |",
        f"| **mirror ratio change** | **{pc(b['ratio_error'])}** |",
        f"| **static INL, endpoint** | **{b['inl_endpoint_lsb']:.3f} LSB** "
        f"(code {b['inl_endpoint_code']}) |",
        f"| static INL, best-fit | {b['inl_bestfit_lsb']:.3f} LSB |",
        f"| static DNL | {b['dnl_lsb']:.3f} LSB |", "",
        "INL is over all 1024 codes: thermometer elements in `layout/switching_sequence.json`",
        "order, plus the four binary groups at their own unit positions. Endpoint INL is the",
        "deviation from the line through codes 0 and 1023; best-fit is the least-squares line.",
        "The voltage at every unit is in the JSON record (`vss_at_units`).", "",
        "## Checks", "",
        f"- Current leaving `vss` minus current injected: {chk['conservation_relative']:.1e} "
        "(relative)",
        f"- Coarse vs fine mesh, largest cell difference: {chk['coarse_vs_fine']:.3%} of the "
        f"largest drop (tolerance {chk['coarse_vs_fine_tolerance']:.0%})",
        "- Nodes, coarse / fine: " + ", ".join(
            f"`{n}` {v['nodes_coarse']} / {v['nodes_fine']}" for n, v in rec["network"].items()),
    ]
    head = ("| case | cell to cell | cell to reference mean | ratio change | INL endpoint | "
            "INL best-fit | DNL |\n|---|---|---|---|---|---|---|")
    row = lambda k, r: (f"| {k} | {mv(r['cell_to_cell_v'])} | {mv(r['cell_to_ref_mean_max_v'])} | "
                        f"{pc(r['ratio_error'])} | {r['inl_endpoint_lsb']:.3f} | "
                        f"{r['inl_bestfit_lsb']:.3f} | {r['dnl_lsb']:.3f} |")
    sens = rec["sensitivity"]
    for title, key in (("Resistance condition", "conditions"),
                       ("Connection point (all-max resistances, coarse mesh, `vss` only)",
                        "connection"),
                       ("One layer made ideal (shows which rail carries the drop)",
                        "without_layer"),
                       ("Wider wires: sheet resistance divided by k, vias unchanged "
                        "(all-max resistances, coarse mesh)", "wider")):
        lines += ["", f"## {title}", "", head] + [row(k, r) for k, r in sens[key].items()]
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--record", action="store_true")
    a = ap.parse_args()
    try:
        import klayout.db  # noqa: F401
    except ModuleNotFoundError:
        print("SKIP   klayout not importable (pin: layout/toolchain.json)", file=sys.stderr)
        return 2 if a.check else 1
    if a.record:
        verify_pdk(resistances())
    lay = Layout()
    coarse, fine, nets_c, nets_f = solve_bound(lay)
    s = summary(lay, fine)
    errs = check_solutions(coarse, fine)
    if a.check:
        errs += check_record(lay, fine, nets_c)
    for key, val in s.items():
        print(f"{key} = {val}")
    print(f"coarse_vs_fine = {convergence(coarse, fine):.4%}")
    if a.record and not errs:
        print(f"wrote {write_record(lay, coarse, fine, nets_c, nets_f).relative_to(ROOT)}")
    for e in errs:
        print(f"FAIL   {e}", file=sys.stderr)
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
