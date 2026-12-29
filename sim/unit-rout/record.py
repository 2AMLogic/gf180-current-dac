#!/usr/bin/env python3
"""Write the markdown record of one unit-rout run from its two klt reports.

    python3 sim/unit-rout/record.py <stamp>

reads records/<stamp>-corners.json.gz and records/<stamp>-tight.json.gz and
writes records/<stamp>-corners.md. Records are append-only: an existing
record is not overwritten.
"""
import gzip
import json
import math
import pathlib
import re
import sys

from gen import DEVICES, IREFS, POINTS, SETTINGS, Z_MIN, request

RECORDS = pathlib.Path(__file__).resolve().parent / "records"
BENCH = "sim/unit-rout/rout.spice"
SCHEMATIC = "design/analog/dac_analog.spice"
NAMES = {"src": "source M1", "cas": "cascode M2", "sw": "on switch Msp"}
VARIANT_TEXT = {
    "dut": "committed cell",
    "leak": "negative control: 10 Mohm from output to ground",
    "nocas": "cascode M2 shorted",
    "m1only": "cascode and on switch shorted (M1 alone)",
}


def unique_items(items, key, where):
    indexed = {}
    for item in items:
        name = item[key]
        if name in indexed:
            raise ValueError(f"{where}: duplicate {name}")
        indexed[name] = item
    return indexed


def require_members(actual, expected, where):
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    if missing or extra:
        raise ValueError(f"{where}: missing {missing}; unexpected {extra}")


def validate_report(report, expected):
    """Validate the full requested PVT grid and measurements before using it."""
    env = report["environment"]
    options = expected["options"]["ngspice_options"]
    if env["ngspice_options"] != options:
        raise ValueError(f"wrong ngspice options: expected {options}, "
                         f"got {env['ngspice_options']}")
    if report["status"] not in ("pass", "fail") or report["errored"] or report["inconclusive"]:
        raise ValueError("report has errored or inconclusive results")

    axes = expected["corners"]
    grid = {
        f"{p['name']}/{supply:.3f}V/{temp}C": (p["name"], {"vvdd": supply}, temp)
        for p in axes["process"]
        for supply in axes["supply_v"]["vvdd"]
        for temp in axes["temperature_c"]
    }
    corners = unique_items(report["corners"], "corner_id", "corners")
    require_members(corners, grid, "corner grid")
    if report["corner_count"] != len(grid):
        raise ValueError(f"expected corner_count={len(grid)}, got {report['corner_count']}")

    steps = {s["name"]: s["analysis"]["kind"] for s in expected["analysis_steps"]}
    units = {
        f"{s['name']}.{m['name']}": m["unit"]
        for s in expected["analysis_steps"] for m in s["measurements"]
    }
    units.update({m["name"]: m["unit"] for m in expected["measurements"]})

    values = {}
    for cid, coordinates in grid.items():
        corner = corners[cid]
        if (corner["process"], corner["supply_v"], corner["temperature_c"]) != coordinates:
            raise ValueError(f"{cid}: corner coordinates do not match its id")
        if (corner["status"] not in ("pass", "fail") or corner["engine_exit_code"] != 0
                or corner["engine_killed_by_signal"] is not None):
            raise ValueError(f"{cid}: unsuccessful simulation")
        completed = unique_items(corner["steps"], "name", f"{cid} steps")
        require_members(completed, steps, f"{cid} steps")
        for name, kind in steps.items():
            if completed[name]["kind"] != kind or completed[name]["status"] != "ok":
                raise ValueError(f"{cid}: incomplete or wrong analysis step {name}")

        measurements = unique_items(corner["measurements"], "name", f"{cid} measurements")
        require_members(measurements, units, f"{cid} measurements")
        for name, unit in units.items():
            item = measurements[name]
            value = item["value"]
            if (type(value) not in (int, float) or not math.isfinite(value)
                    or item["unit"] != unit or item["status"] not in ("pass", "fail")):
                raise ValueError(f"{cid}: invalid measurement {name}")
            values[cid, name] = value
    return list(grid), values


def circuit_identity(report):
    """Identify the simulated circuit and model inputs from the archived report."""
    env = report["environment"]
    if report["netlist"]["path"] != BENCH or env["engine"] != "ngspice":
        raise ValueError(f"expected ngspice report for {BENCH}")

    closure = {}
    for entry in env["netlist_closure"]:
        path = entry.get("path") or entry["target"]
        if path in closure:
            raise ValueError(f"duplicate netlist closure entry {path}")
        closure[path] = entry["sha256"]
    remote = env["remote"]
    worker = remote["worker_environment"]
    pdk = worker["pdk"]
    if pdk["variant"] != "gf180mcuD" or not pdk["stamp_text"]:
        raise ValueError("missing or wrong runner PDK identity")

    hashes = {
        BENCH: closure.get(BENCH),
        SCHEMATIC: closure.get(SCHEMATIC),
        "model library": env["models_lib_sha256"],
        "runner model library": remote["runner_models_lib_sha256"],
        "runner PDK stamp": pdk["stamp_sha256"],
        "runner ngspice binary": worker["simulator"]["binary_sha256"],
    }
    for name, digest in hashes.items():
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"missing or invalid sha256 for {name}")
    if hashes[BENCH] != env["netlist_sha256"]:
        raise ValueError("netlist hash does not match its closure")

    if not remote["runner_netlist_closure"]:
        raise ValueError("missing runner netlist closure")

    # Compare archived inputs with each other, so an older record can still be
    # regenerated after the schematic is resized.
    return {
        "netlist closure": closure,
        "runner netlist closure": remote["runner_netlist_closure"],
        "model library": hashes["model library"],
        "runner model library": hashes["runner model library"],
        "runner PDK": (pdk["variant"], pdk["stamp_text"], hashes["runner PDK stamp"]),
        "runner ngspice": (env["engine_version"], hashes["runner ngspice binary"]),
    }


def load(stamp, kind, request_name):
    path = RECORDS / f"{stamp}-{kind}.json.gz"
    try:
        with gzip.open(path, "rt") as handle:
            report = json.load(handle)
        corners, values = validate_report(report, request(SETTINGS[request_name]))
        return report, corners, values, circuit_identity(report)
    except (OSError, EOFError, KeyError, TypeError, ValueError, OverflowError, AttributeError) as exc:
        raise SystemExit(f"{path.name}: {exc}") from exc


def ohm(x):
    for scale, unit in ((1e15, "P"), (1e12, "T"), (1e9, "G"), (1e6, "M")):
        if abs(x) >= scale:
            return f"{x / scale:.3g} {unit}ohm"
    return f"{x:.3g} ohm"


def corner_text(corner):
    process, supply, temp = corner.split("/")
    return f"{process}, {float(supply[:-1]):.2f} V, {temp[:-1]} C"


def ac_names(var, ua):
    return [f"ac_{p}.r_{var}{ua}" for p, _ in POINTS]


def resistance_names(var, ua):
    return ac_names(var, ua) + [f"req_{var}{ua}"]


def failed_checks(values, cases, var):
    return {(c, ua, name) for c, ua in cases for name in resistance_names(var, ua)
            if values[c, name] < Z_MIN}


def failed_cases(checks):
    return {(c, ua) for c, ua, _ in checks}


def relative_change(recorded, tight):
    if recorded == tight:
        return 0.0
    return abs(recorded / tight - 1) if tight else math.inf


def change_text(change):
    return f"{100 * change:.2g} %" if math.isfinite(change) else "unbounded"


def main(stamp):
    out = RECORDS / f"{stamp}-corners.md"
    if out.exists():
        raise SystemExit(f"{out} exists; records are append-only")
    report, corners, v, identity = load(stamp, "corners", "request.json")
    tight_report, _, t, tight_identity = load(stamp, "tight", "request-tight.json")
    for name in identity:
        if identity[name] != tight_identity[name]:
            raise SystemExit(f"report pair has different {name}")

    cases = [(c, ua) for c in corners for ua in IREFS]
    runs = {"recorded": v, "tight": t}

    def r_points(values, var):
        return [(values[c, f"ac_{p}.r_{var}{ua}"], c, ua, drop)
                for c, ua in cases for p, drop in POINTS]

    def reqs(values, var):
        return [(values[c, f"req_{var}{ua}"], c, ua) for c, ua in cases]

    def change(names, var):
        return max((relative_change(v[c, n], t[c, n]), c, ua)
                   for c, ua in cases for n in names(var, ua))

    failures = {
        run: {var: failed_checks(values, cases, var) for var in VARIANT_TEXT}
        for run, values in runs.items()
    }
    recorded_failures = failures["recorded"]["dut"]
    tight_failures = failures["tight"]["dut"]
    dut_misses = recorded_failures | tight_failures
    control_ok = all(len(failures[run]["leak"]) == len(cases) * (len(POINTS) + 1)
                     for run in runs)
    if dut_misses:
        verdict = "**FAIL**: at least one DUT resistance check misses the floor."
    elif not control_ok:
        verdict = "**INCONCLUSIVE**: the negative control did not fail every check."
    else:
        verdict = ("**PASS** for the committed cell in both runs at all "
                   f"{len(corners)} corners and {'/'.join(map(str, IREFS))} uA.")

    remote = report["environment"]["remote"]
    worker = remote["worker_environment"]
    lines = [
        f"# Unit-cell output resistance record {stamp} ({len(corners)} corners x "
        f"{len(IREFS)} references)",
        "",
        "Simulated, not measured. Schematic level: **no mismatch, no gradient, "
        "no IR drop, no extraction, and no SFDR claim**. One LSB unit cell of "
        "`design/analog/dac_analog.spice` in the on state (`sp` = VDD, `sn` = 0, "
        "`outn` tied to VDD), biased by the generated `bias` subcircuit.",
        "",
        "- Requests: `../request.json` (recorded) and `../request-tight.json` "
        "(tolerance check); deck `../rout.spice` (`../gen.py`)",
        f"- Full reports: `{stamp}-corners.json.gz`, `{stamp}-tight.json.gz`",
        f"- Netlist under test, sha256: `{identity['netlist closure'][SCHEMATIC]}`",
        f"- Testbench, sha256: `{identity['netlist closure'][BENCH]}`",
        f"- PDK: `{worker['pdk']['stamp_text']}`, gf180mcuD; runner PDK stamp vs "
        f"local: **{worker['pdk_stamp_comparison']['status']}**",
        f"- Simulator: runner ngspice {report['environment']['engine_version']}, "
        f"runner klt {remote['runner_klt_version']}; runner ngspice build vs "
        f"local: **{worker['engine_build_comparison']['status']}** (recorded run)",
        f"- Command: `klt sim sim/unit-rout/<request> --backend batch --format "
        f"json --report-out sim/unit-rout/records/{stamp}-<corners|tight>.json "
        "--wait-for-capacity 600`, with `PDK_ROOT` set (reports gzipped after)",
        f"- Job ids: `{remote['job_id']}` (recorded), "
        f"`{tight_report['environment']['remote']['job_id']}` (tight)",
        f"- Report statuses: `{report['status']}` (recorded), "
        f"`{tight_report['status']}` (tight). The 12.8 Mohm limit applies to "
        "every variant, including the controls. Both reports cover the "
        "complete requested grid and measurements, with no unit errors.",
        "",
        "## Method",
        "",
        "- (a) Small-signal DC resistance: AC solve at 1 Hz, "
        "`R = -1/real(i)` of a 1 V source at the output, with the output held "
        "0.15 V below VDD, 0.075 V below VDD, and at VDD.",
        "- (b) Current change: `delta I` = I(output at VDD) - I(output 0.15 V "
        "below VDD), from two operating points; `R_eq = 0.15 V / |delta I|`.",
        "- Check: each of (a) at all three voltages and (b) must be "
        ">= 12.8 Mohm in both runs. The 10 Mohm shunt must fail each check.",
        "",
        "## Verdict",
        "",
        verdict,
        "",
    ]
    worst_r = min((*point, run) for run, values in runs.items()
                  for point in r_points(values, "dut"))
    worst_req = min((*point, run) for run, values in runs.items()
                    for point in reqs(values, "dut"))
    lines += [
        f"- Worst (a) across both runs: **{ohm(worst_r[0])}** at "
        f"{corner_text(worst_r[1])}, {worst_r[2]} uA, output {worst_r[3]} V "
        f"below VDD ({worst_r[4]} run, {worst_r[0] / Z_MIN:.3g} x the requirement).",
        f"- Worst (b) across both runs: **{ohm(worst_req[0])}** at "
        f"{corner_text(worst_req[1])}, {worst_req[2]} uA "
        f"({worst_req[3]} run, {worst_req[0] / Z_MIN:.3g} x the requirement).",
    ]
    for p, drop in POINTS:
        x = min((values[c, f"ac_{p}.r_dut{ua}"], c, ua, run)
                for run, values in runs.items() for c, ua in cases)
        lines.append(f"- Worst (a) with the output {drop} V below VDD: "
                     f"{ohm(x[0])} at {corner_text(x[1])}, {x[2]} uA ({x[3]} run).")
    for run in runs:
        failed = failures[run]["dut"]
        lines.append(f"- {run.capitalize()} run: {len(failed_cases(failed))} of "
                     f"{len(cases)} DUT cases fail ({len(failed)} resistance checks).")

    lines.append("")
    if not control_ok:
        lines.append("Resolve the negative-control failure before drawing a "
                     "cascode sizing conclusion.")
    elif dut_misses:
        lines.append("A cascode resize sweep is needed at the worst failing "
                     "corner to establish a size that meets the requirement.")
    else:
        lines.append("Every DUT check meets the floor; no cascode resize sweep "
                     "is indicated by these measurements.")
    lines += [
        "",
        "## Controls, same check and threshold",
        "",
        "| Run | Variant | (a) min | (a) max | (b) min | (b) max | cases failing |",
        "|---|---|---|---|---|---|---|",
    ]
    for run, values in runs.items():
        for var, text in VARIANT_TEXT.items():
            r = [x[0] for x in r_points(values, var)]
            q = [x[0] for x in reqs(values, var)]
            count = len(failed_cases(failures[run][var]))
            lines.append(f"| {run} | {text} | {ohm(min(r))} | {ohm(max(r))} | "
                         f"{ohm(min(q))} | {ohm(max(q))} | {count} of {len(cases)} |")

    lines += [
        "",
        "- The negative control adds a 10 Mohm resistor from the output to ground.",
    ]
    for run in runs:
        failed = failures[run]["leak"]
        q_failed = sum(name.startswith("req_") for _, _, name in failed)
        lines.append(f"  The {run} run fails {len(failed) - q_failed} of "
                     f"{len(cases) * len(POINTS)} small-signal checks and "
                     f"{q_failed} of {len(cases)} equivalent-resistance checks.")
    if control_ok:
        lines.append("  **Valid negative control** in both runs.")
    else:
        lines.append("  **Invalid negative control**: every check must fail in both runs.")
    lines.append("- The two shorted variants are compared with the same floor; "
                 "their failure counts are shown for each run above.")
    lines += [
        "",
        "## Simulator artefacts",
        "",
        "| Option | recorded run | tight run |",
        "|---|---|---|",
    ]
    a, b = (r["environment"]["ngspice_options"] for r in (report, tight_report))
    lines += [f"| `{k}` | {a[k]:g} | {b[k]:g} |" for k in a]
    r_change = change(ac_names, "dut")
    q_change = change(lambda var, ua: [f"req_{var}{ua}"], "dut")
    newly_failing = tight_failures - recorded_failures
    newly_passing = recorded_failures - tight_failures
    largest = {
        run: max(abs(values[c, name]) for c, ua in cases
                 for name in resistance_names("dut", ua))
        for run, values in runs.items()
    }
    lines += [
        "",
        f"- Reciprocal conductance floors (1/gmin): {1 / a['gmin']:.3g} ohm "
        f"(recorded), {1 / b['gmin']:.3g} ohm (tight). The largest DUT "
        f"resistance magnitudes are {ohm(largest['recorded'])} and "
        f"{ohm(largest['tight'])}, respectively. The ngspice default "
        "1e-12 S would be 1 Tohm.",
        f"- (a), committed cell: largest relative change (relative to the tight "
        f"value) **{change_text(r_change[0])}** ({corner_text(r_change[1])}, "
        f"{r_change[2]} uA).",
        f"- (b), committed cell: largest relative change **{change_text(q_change[0])}** "
        f"({corner_text(q_change[1])}, {q_change[2]} uA; R_eq there "
        f"{ohm(v[q_change[1], f'req_dut{q_change[2]}'])} recorded, "
        f"{ohm(t[q_change[1], f'req_dut{q_change[2]}'])} tight). `delta I` is "
        "computed from the difference of two operating-point currents.",
    ]
    if newly_failing or newly_passing:
        lines.append(f"- Tightening changes the pass/fail outcome of DUT resistance "
                     f"checks: {len(newly_failing)} newly fail and "
                     f"{len(newly_passing)} newly pass. The resistance verdict is "
                     "sensitive to solver settings.")
    elif dut_misses:
        lines.append("- The resistance checks agree on pass/fail across settings; "
                     "both runs miss the requirement.")
    elif control_ok:
        lines.append("- All DUT resistance checks meet the floor at both settings. "
                     "Treat the grid minima as conservative observed values and "
                     "the requirement as the supported lower bound. Numerical "
                     "convergence of the individual large resistances is uncertain.")
    else:
        lines.append("- All DUT resistance checks meet the floor at both settings. "
                     "The invalid negative control leaves the result inconclusive.")
    if all(v[c, n] > 0 for c, ua in cases for n in resistance_names("dut", ua)):
        ratio = [v[c, f"req_dut{ua}"] / v[c, f"ac_{p}.r_dut{ua}"]
                 for c, ua in cases for p, _ in POINTS]
        lines.append(f"- (b) against (a), recorded run: R_eq / R lies between "
                     f"{min(ratio):.2f} and {max(ratio):.2f}. R_eq is an average over "
                     "the 0.15 V span.")
    lines += [
        "",
        "## Headroom (output 0.15 V below VDD, recorded run)",
        "",
        "`Vds` and `Vdsat` are the model's operating-point values. Margin is "
        "`Vds - Vdsat`.",
        "",
    ]
    margins = [(v[c, f"dc_lo.vds_{d}_dut{ua}"] - v[c, f"dc_lo.vdsat_{d}_dut{ua}"],
                c, ua, d) for c, ua in cases for d in DEVICES]
    least = min(margins)
    lines += [f"Least headroom: the **{NAMES[least[3]]}**, {least[0]:.3f} V at "
              f"{corner_text(least[1])}, {least[2]} uA.", "",
              "| Device | smallest margin | at | cases where it is the least |",
              "|---|---|---|---|"]
    least_by_case = {(c, ua): min(m for m in margins if m[1:3] == (c, ua))[3]
                     for c, ua in cases}
    for d in DEVICES:
        x = min(m for m in margins if m[3] == d)
        count = sum(low == d for low in least_by_case.values())
        lines.append(f"| {NAMES[d]} | {x[0]:.3f} V | {corner_text(x[1])}, "
                     f"{x[2]} uA | {count} of {len(cases)} |")
    lines += [
        "",
        "## All corners and references",
        "",
        "The measurement columns are from the recorded run. R15, R7 and R0: "
        "(a) with the output 0.15, 0.075 and 0 V below VDD. `dI` and `Req`: "
        "(b). Each `V` pair is `Vds/Vdsat` in volts. `least`: device with "
        "the smallest margin. The check columns give each run's resistance "
        "verdict; tight-run measurements are in the full report.",
        "",
        "| corner | uA | R15 | R7 | R0 | dI (A) | Req | source V | cascode V "
        "| switch V | least | recorded check | tight check |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    dut_failures = {run: failed_cases(failures[run]["dut"]) for run in runs}
    for c, ua in cases:
        r = [v[c, f"ac_{p}.r_dut{ua}"] for p, _ in POINTS]
        q = v[c, f"req_dut{ua}"]
        pairs = " | ".join(
            f"{v[c, f'dc_lo.vds_{d}_dut{ua}']:.3f}/"
            f"{v[c, f'dc_lo.vdsat_{d}_dut{ua}']:.3f}" for d in DEVICES)
        checks = " | ".join("**fail**" if (c, ua) in dut_failures[run] else "pass"
                            for run in runs)
        lines.append(
            f"| {corner_text(c)} | {ua} | {' | '.join(ohm(x) for x in r)} | "
            f"{v[c, f'di_dut{ua}']:.3g} | {ohm(q)} | {pairs} | "
            f"{least_by_case[c, ua]} | {checks} |")
    with out.open("x") as handle:
        handle.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
