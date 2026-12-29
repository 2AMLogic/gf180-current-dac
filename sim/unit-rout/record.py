#!/usr/bin/env python3
"""Write the markdown record of one unit-rout run from its two klt reports.

    python3 sim/unit-rout/record.py <stamp>

reads records/<stamp>-corners.json.gz and records/<stamp>-tight.json.gz and
writes records/<stamp>-corners.md. Records are append-only: an existing
record is not overwritten.
"""
import gzip
import json
import pathlib
import sys

from gen import DEVICES, IREFS, POINTS, Z_MIN

RECORDS = pathlib.Path(__file__).resolve().parent / "records"
NAMES = {"src": "source M1", "cas": "cascode M2", "sw": "on switch Msp"}
VARIANT_TEXT = {
    "dut": "committed cell",
    "leak": "negative control: 10 Mohm from output to ground",
    "nocas": "cascode M2 shorted",
    "m1only": "cascode and on switch shorted (M1 alone)",
}


def load(stamp, kind):
    with gzip.open(RECORDS / f"{stamp}-{kind}.json.gz", "rt") as handle:
        report = json.load(handle)
    values = {}
    for corner in report["corners"]:
        for item in corner["measurements"]:
            if item["value"] is None:
                raise SystemExit(f"no value: {corner['corner_id']} {item['name']}")
            values[corner["corner_id"], item["name"]] = item["value"]
    return report, [c["corner_id"] for c in report["corners"]], values


def ohm(x):
    for scale, unit in ((1e12, "T"), (1e9, "G"), (1e6, "M")):
        if x >= scale:
            return f"{x / scale:.3g} {unit}ohm"
    return f"{x:.3g} ohm"


def corner_text(corner):
    process, supply, temp = corner.split("/")
    return f"{process}, {float(supply[:-1]):.2f} V, {temp[:-1]} C"


def verdict(x):
    return "pass" if x >= Z_MIN else "**fail**"


def main(stamp):
    out = RECORDS / f"{stamp}-corners.md"
    if out.exists():
        raise SystemExit(f"{out} exists; records are append-only")
    report, corners, v = load(stamp, "corners")
    tight_report, _, t = load(stamp, "tight")
    cases = [(c, ua) for c in corners for ua in IREFS]

    def r_points(var):
        return [(v[c, f"ac_{p}.r_{var}{ua}"], c, ua, drop)
                for c, ua in cases for p, drop in POINTS]

    def reqs(var):
        return [(v[c, f"req_{var}{ua}"], c, ua) for c, ua in cases]

    def change(name_of, var):
        return max((abs(v[c, n] / t[c, n] - 1), c, ua)
                   for c, ua in cases for n in name_of(var, ua))

    remote = report["environment"]["remote"]
    worker = remote["worker_environment"]
    lines = [
        f"# Unit-cell output resistance record {stamp} (45 corners x 3 references)",
        "",
        "Simulated, not measured. Schematic level: **no mismatch, no gradient, "
        "no IR drop, no extraction, and no SFDR claim**. One LSB unit cell of "
        "`design/analog/dac_analog.spice` in the on state (`sp` = VDD, `sn` = 0, "
        "`outn` tied to VDD), biased by the generated `bias` subcircuit.",
        "",
        f"- Requests: `../request.json` (recorded) and `../request-tight.json` "
        f"(tolerance check); deck `../rout.spice` (`../gen.py`)",
        f"- Full reports: `{stamp}-corners.json.gz`, `{stamp}-tight.json.gz`",
        f"- Netlist under test, sha256: "
        f"`{report['environment']['netlist_closure'][1]['sha256']}`",
        f"- PDK: `{worker['pdk']['stamp_text']}`, gf180mcuD; runner PDK stamp vs "
        f"local: **{worker['pdk_stamp_comparison']['status']}**",
        f"- Simulator: runner ngspice {report['environment']['engine_version']}, "
        f"runner klt {remote['runner_klt_version']}; runner ngspice build vs "
        f"local: **{worker['engine_build_comparison']['status']}** (the local "
        f"`ngspice` is a wrapper script; `2AMLogic/klayout-tools#11664`)",
        f"- Command: `klt sim sim/unit-rout/<request> --backend batch --format "
        f"json --report-out sim/unit-rout/records/{stamp}-<corners|tight>.json "
        f"--wait-for-capacity 600`, with `PDK_ROOT` set (reports gzipped after)",
        f"- Job ids: `{remote['job_id']}` (recorded), "
        f"`{tight_report['environment']['remote']['job_id']}` (tight)",
        f"- Report status is `{report['status']}` in both runs **by design**: the "
        "12.8 Mohm limit is applied to every variant, including the controls. "
        "No unit errored.",
        "",
        "## Method",
        "",
        "- (a) Small-signal DC resistance: AC solve at 1 Hz, "
        "`R = -1/real(i)` of a 1 V source at the output, with the output held "
        "0.15 V below VDD, 0.075 V below VDD, and at VDD.",
        "- (b) Current change: `delta I` = I(output at VDD) - I(output 0.15 V "
        "below VDD), from two operating points; `R_eq = 0.15 V / |delta I|`.",
        "- Check: each of (a) at all three voltages and (b) must be "
        ">= 12.8 Mohm.",
        "",
        "## Verdict",
        "",
    ]
    worst_r = min(r_points("dut"))
    worst_req = min(reqs("dut"))
    worst = min(worst_r[0], worst_req[0])
    lines += [
        f"**{verdict(worst).strip('*').upper()}** for the committed cell at all "
        f"45 corners and 19/20/21 uA.",
        "",
        f"- Worst (a): **{ohm(worst_r[0])}** at {corner_text(worst_r[1])}, "
        f"{worst_r[2]} uA, output {worst_r[3]} V below VDD "
        f"({worst_r[0] / Z_MIN:.0f} x the requirement).",
        f"- Worst (b): **{ohm(worst_req[0])}** at {corner_text(worst_req[1])}, "
        f"{worst_req[2]} uA ({worst_req[0] / Z_MIN:.0f} x).",
    ]
    for p, drop in POINTS:
        x = min((v[c, f"ac_{p}.r_dut{ua}"], c, ua) for c, ua in cases)
        lines.append(f"- Worst (a) with the output {drop} V below VDD: "
                     f"{ohm(x[0])} at {corner_text(x[1])}, {x[2]} uA.")
    lines += [
        "",
        "No cascode resize sweep was run: nothing missed. The committed "
        "schematic is unchanged.",
        "",
        "## Controls, same check and threshold",
        "",
        "| Variant | (a) min | (a) max | (b) min | (b) max | cases failing |",
        "|---|---|---|---|---|---|",
    ]
    for var, text in VARIANT_TEXT.items():
        r = [x[0] for x in r_points(var)]
        q = [x[0] for x in reqs(var)]
        failing = sum(
            min([v[c, f"req_{var}{ua}"]]
                + [v[c, f"ac_{p}.r_{var}{ua}"] for p, _ in POINTS]) < Z_MIN
            for c, ua in cases)
        lines.append(f"| {text} | {ohm(min(r))} | {ohm(max(r))} | {ohm(min(q))} "
                     f"| {ohm(max(q))} | {failing} of {len(cases)} |")
    m1 = min(r_points("m1only"))
    lines += [
        "",
        "- The negative control is the committed cell with a 10 Mohm resistor "
        "added from the output to ground. It **fails** every case, on both (a) "
        "and (b), and reads just under 10 Mohm, as a known leak in parallel "
        "should.",
        "- Shorting the cascode alone **passes**: the on switch also cascodes. "
        "It is not a usable negative control.",
        f"- M1 alone fails at some cases; its worst is {ohm(m1[0])} at "
        f"{corner_text(m1[1])}, {m1[2]} uA, output {m1[3]} V below VDD.",
        "",
        "## Simulator artefacts",
        "",
        "| Option | recorded run | tight run |",
        "|---|---|---|",
    ]
    a, b = (r["environment"]["ngspice_options"] for r in (report, tight_report))
    lines += [f"| `{k}` | {a[k]:g} | {b[k]:g} |" for k in a]
    r_change = change(lambda var, ua: [f"ac_{p}.r_{var}{ua}" for p, _ in POINTS], "dut")
    q_change = change(lambda var, ua: [f"req_{var}{ua}"], "dut")
    low_q = min(min(v[c, f"req_dut{ua}"], t[c, f"req_dut{ua}"]) for c, ua in cases)
    ratio = [v[c, f"req_dut{ua}"] / v[c, f"ac_{p}.r_dut{ua}"]
             for c, ua in cases for p, _ in POINTS]
    lines += [
        "",
        f"- `gmin` = 1e-15 S is 1 Pohm, {1e15 / max(x[0] for x in r_points('dut')):.0f} "
        "x the largest resistance reported here (the ngspice default 1e-12 S "
        "would be 1 Tohm, inside the range of the results).",
        f"- (a), committed cell: largest change between the runs "
        f"**{100 * r_change[0]:.2g} %** ({corner_text(r_change[1])}, "
        f"{r_change[2]} uA). Not material.",
        f"- (b), committed cell: largest change **{100 * q_change[0]:.2g} %** "
        f"({corner_text(q_change[1])}, {q_change[2]} uA; R_eq there "
        f"{ohm(v[q_change[1], f'req_dut{q_change[2]}'])} recorded, "
        f"{ohm(t[q_change[1], f'req_dut{q_change[2]}'])} tight). `delta I` is a "
        "difference of two nearly equal currents (below 1 ppm of the current "
        "at the high-resistance corners), so read the large (b) values as "
        f"approximate. The smallest (b) in either run is {ohm(low_q)}; the "
        "verdict does not depend on this.",
        f"- (b) against (a): R_eq / R over all cases and voltages lies between "
        f"{min(ratio):.2f} and {max(ratio):.2f}. R_eq is an average over the "
        "0.15 V span, so it is not expected to equal R at one voltage.",
        "",
        "## Headroom (output 0.15 V below VDD)",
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
    for d in DEVICES:
        x = min(m for m in margins if m[3] == d)
        count = sum(min(m for m in margins if m[1:3] == (c, ua))[3] == d
                    for c, ua in cases)
        lines.append(f"| {NAMES[d]} | {x[0]:.3f} V | {corner_text(x[1])}, "
                     f"{x[2]} uA | {count} of {len(cases)} |")
    lines += [
        "",
        "## All corners and references",
        "",
        "R15, R7 and R0: (a) with the output 0.15, 0.075 and 0 V below VDD. "
        "`dI` and `Req`: (b). Each `V` pair is `Vds/Vdsat` in volts. `least`: "
        "device with the smallest margin.",
        "",
        "| corner | uA | R15 | R7 | R0 | dI (A) | Req | source V | cascode V "
        "| switch V | least | check |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for c, ua in cases:
        r = [v[c, f"ac_{p}.r_dut{ua}"] for p, _ in POINTS]
        q = v[c, f"req_dut{ua}"]
        pairs = " | ".join(
            f"{v[c, f'dc_lo.vds_{d}_dut{ua}']:.3f}/"
            f"{v[c, f'dc_lo.vdsat_{d}_dut{ua}']:.3f}" for d in DEVICES)
        low = min(m for m in margins if m[1:3] == (c, ua))[3]
        lines.append(
            f"| {corner_text(c)} | {ua} | {' | '.join(ohm(x) for x in r)} | "
            f"{v[c, f'di_dut{ua}']:.3g} | {ohm(q)} | {pairs} | {low} | "
            f"{verdict(min(r + [q]))} |")
    out.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
