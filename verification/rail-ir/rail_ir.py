#!/usr/bin/env python3
"""DC voltage drop on the vss, vbn and iref rails of the drawn array (issue #279).

    python3 verification/rail-ir/rail_ir.py            # solve and print the summary
    python3 verification/rail-ir/rail_ir.py --record   # also write records/<stamp>.{json,md}
    python3 verification/rail-ir/rail_ir.py --check    # CI: conservation, coarse vs fine,
                                                       # newest record matches the stream

Computed, not measured. Inputs: the committed layout stream, the generator's
terminal positions (so a resize needs only a rerun), resistances.json,
layout/switching_sequence.json and the newest sim/unit-gmid record. --check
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
CONVERGENCE_TOL = 0.02      # coarse vs fine, as a fraction of the largest cell-to-reference drop
CONSERVATION_TOL = 1e-9     # relative
RECORD_TOL = 0.005          # relative, newest record vs a fresh solve


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ inputs

def gmid_at(process: str, temp_c: int) -> float:
    """Typical-current gm/Id of the drawn source device at one corner of the newest record."""
    path = ROOT / gmid_worst()["record"]
    m = re.search(rf"^\| {process} \| {temp_c}C \| [\d.]+ \| ([\d.]+) \|", path.read_text(), re.M)
    return float(m[1])


def gmid_worst() -> dict:
    """Largest gm/Id of the drawn source device (column `n a`) in the newest record."""
    path = sorted((ROOT / "sim" / "unit-gmid" / "records").glob("*.md"))[-1]
    best = None
    for line in path.read_text().splitlines():
        m = re.match(r"\| (tt|ff|ss|fs|sf) \| (-?\d+)C \| ([\d.]+) \| ([\d.]+) \|", line)
        if m:
            for col, i_ua in ((3, 1.7595), (4, 2.0)):
                v = float(m[col])
                if best is None or v > best["gmid_per_v"]:
                    best = {"gmid_per_v": v, "process": m[1], "temp_c": int(m[2]),
                            "id_ua": i_ua, "record": path.relative_to(ROOT).as_posix()}
    if best is None:
        raise SystemExit(f"{path}: no gm/Id rows found")
    return best


def resistances() -> dict:
    return json.loads((HERE / "resistances.json").read_text())


def resistance_set(res: dict, metal: str, via: str, temp_c: float):
    k = 1 + res["tc1_per_k"] * (temp_c - res["tnom_c"])
    rsh = {int(lv): r * k for lv, r in res["metal_ohm_per_sq"][metal].items()}
    rvia = {lv: res["via_ohm_per_cut"][via] * k for lv in (1, 2, 3, 4)}
    return rsh, rvia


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

def currents() -> tuple[float, float]:
    """(per array unit, per reference unit) at the budget's full scale."""
    return I_IREF / 10 * RATIO_HIGH, I_IREF / 10


def vss_currents(lay: Layout) -> dict[str, float]:
    i_cell, i_ref = currents()
    inj = {f"u{i}": i_cell for i in range(len(lay.units))}
    inj.update({f"r{k}": i_ref for k in range(len(lay.bias))})
    return inj


class Solution:
    """Voltages at every unit for one mesh and resistance set, gm/Id applied."""

    def __init__(self, lay: Layout, nets: dict, rsh, rvia, gmid: float, ground=("pin",)):
        n_u, n_r = len(lay.units), len(lay.bias)
        i_cell, i_ref = currents()
        net = nets["vss"]
        inj = vss_currents(lay)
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
    """(coarse, fine, nets_coarse, nets_fine) at the bounding resistance set."""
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


def check_record(fine: dict) -> list[str]:
    paths = sorted(RECORDS.glob("*.json"))
    if not paths:
        return ["no record under verification/rail-ir/records/"]
    rec = json.loads(paths[-1].read_text())
    errs = []
    if rec["inputs"]["gds"]["sha256"] != sha(GDS):
        errs.append(f"{paths[-1].name} is for another layout stream: rerun with --record "
                    "and update decision record 0011")
    if rec["inputs"]["resistances"] != resistances():
        errs.append(f"{paths[-1].name} used other resistances: rerun with --record")
    if rec["inputs"]["gmid"] != gmid_worst():
        errs.append(f"{paths[-1].name} used another gm/Id record: rerun with --record")
    for key in ("cell_to_cell_v", "ref_to_cell_max_v", "ratio_error", "inl_endpoint_lsb"):
        a, b = rec["bound"][key], fine[key]
        if abs(a - b) > RECORD_TOL * abs(a):
            errs.append(f"{paths[-1].name}: {key} is {a}, a fresh solve gives {b}")
    return errs


# ------------------------------------------------------------------ record

def extras(lay: Layout, nets: dict) -> dict:
    """Sensitivity runs on the coarse network: corners, connection points, layers,
    widths, mix."""
    res, gmid = resistances(), gmid_worst()["gmid_per_v"]
    only = {"vss": nets["vss"]}
    keys = ("cell_to_cell_v", "cell_to_ref_mean_max_v", "ratio_error",
            "inl_endpoint_lsb", "inl_bestfit_lsb")

    def run(rsh, rvia, ground=("pin",), use=only, gm=gmid):
        s = summary(lay, Solution(lay, use, rsh, rvia, gm, ground))
        return {k: s[k] for k in keys}

    hot = resistance_set(res, "max", "max", T_HOT_C)
    out = {"conditions": {}, "connection": {}, "without_layer": {}, "wider": {}}
    for label, metal, via, temp, gm in (
            ("bound: max R at 125 C, largest gm/Id (ff, -40 C)", "max", "max", T_HOT_C, gmid),
            ("same temperature: max R and ff gm/Id at 125 C", "max", "max", T_HOT_C,
             gmid_at("ff", 125)),
            ("same temperature: max R and ff gm/Id at -40 C", "max", "max", T_COLD_C,
             gmid_at("ff", -40)),
            ("typical: nom R at 25 C, tt gm/Id at 27 C", "nom", "nom", 25, gmid_at("tt", 27))):
        out["conditions"][label] = run(*resistance_set(res, metal, via, temp), use=nets, gm=gm)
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
    # every mix of each metal and the vias at their lowest or highest value
    lo = resistance_set(res, "min", "max", T_HOT_C)
    worst = dict.fromkeys(keys, 0.0)
    for mask in range(32):
        rsh = {lv: (lo if mask >> (lv - 1) & 1 else hot)[0][lv] for lv in hot[0]}
        rvia = {k: v * (tiny if mask & 16 else 1) for k, v in hot[1].items()}
        r = run(rsh, rvia)
        worst = {k: max(worst[k], r[k], key=abs) for k in keys}
    out["layer_mix_worst"] = worst
    return out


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
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    i_cell, i_ref = currents()
    rec = {
        "schema_version": 1,
        "kind": "computed, not measured",
        "inputs": {
            "gds": {"path": GDS.relative_to(ROOT).as_posix(), "sha256": sha(GDS)},
            "switching_sequence_sha256": sha(TABLE),
            "resistances": resistances(),
            "gmid": gmid_worst(),
            "i_array_unit_a": i_cell, "i_reference_unit_a": i_ref,
            "connection": {"net": "vss", "label_level_x_y_dbu": lay.labels["vss"]},
        },
        "network": {n: {"nodes_coarse": nets_c[n].n, "nodes_fine": nets_f[n].n} for n in nets_f},
        "checks": {"conservation_relative": abs(fine.returned_a - fine.injected_a) / fine.injected_a,
                   "coarse_vs_fine": convergence(coarse, fine),
                   "coarse_vs_fine_tolerance": CONVERGENCE_TOL},
        "bound": summary(lay, fine),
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
        "## Bound (max sheet and via resistance at 125 C, largest gm/Id)", "",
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
            "INL best-fit |\n|---|---|---|---|---|---|")
    row = lambda k, r: (f"| {k} | {mv(r['cell_to_cell_v'])} | {mv(r['cell_to_ref_mean_max_v'])} | "
                        f"{pc(r['ratio_error'])} | {r['inl_endpoint_lsb']:.3f} | "
                        f"{r['inl_bestfit_lsb']:.3f} |")
    sens = rec["sensitivity"]
    for title, key in (("Resistance condition", "conditions"),
                       ("Connection point (bound resistances, coarse mesh, `vss` only)",
                        "connection"),
                       ("One layer made ideal (shows which rail carries the drop)",
                        "without_layer"),
                       ("Wider wires: sheet resistance divided by k, vias unchanged "
                        "(bound resistances, coarse mesh)", "wider")):
        lines += ["", f"## {title}", "", head] + [row(k, r) for k, r in sens[key].items()]
    lines += ["", "## Layer mix", "",
              "Each of M1 to M4 at its techlef min or max, and the vias at max or ideal",
              "(32 mixes, hot, coarse mesh). Largest magnitude of each column:", "", head,
              row("worst over 32 mixes", sens["layer_mix_worst"]), ""]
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
        errs += check_record(s)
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
