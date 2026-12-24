# 0011: Reference and full-scale budget, and the worst-corner mismatch bound

- **Status**: proposed
- **Date**: 2026-12-24
- **Decided by**: pending operator ratification (with DR-0001). Raised by the
  EE-key review of the ratification packet (PR #29, findings F1 to F3).

## Context

Three rows of the draft spec did not close:

- The V-to-I resistor had no tolerance. The pinned PDK's poly resistor corners
  are about +/-20 % (`ppolyf_u` 280/350/420 ohm/sq), so an untrimmed on-chip
  resistor gives about 16.7 to 25 uA from 1.2 V.
- 22 uA x 100 used the whole 2.2 mA full-scale limit and left nothing for the
  mirror. 100:1 is not a whole-unit ratio of 1023 cells. The full-scale row
  called the reference "calibrated" while its corner note said "untrimmed".
- The mismatch sigma was stated at 27 C as if corner-independent. The PDK's
  threshold draw is; the current sigma is not, because gm/Id is not.

## Decision

**Bias resistor: external, 60 kohm (1.2 V / 20 uA), +/-1 % total** including
initial tolerance and temperature drift over -40 to +125 C.

**One reference condition: untrimmed and uncalibrated.**

**Mirror ratio: 1023:10 = 102.3** (10 unit devices in the diode stack), as
DR-0006 already draws. Nominal full scale is 2.046 mA.

**Reference input row: 20 uA +/-5 %** (was +/-10 %). Linear worst case (a straight sum, not RSS):

| Term | Size | Source |
|---|---|---|
| bandgap voltage, untrimmed 3 sigma | 2.0 % | `gf180-bandgap` pinned target (DR-0004); not measured |
| opamp offset, worst mean + 3 sigma, 15.458 mV on 1.2 V | 1.3 % | `gf180-opamp` pinned record (DR-0005); simulated |
| external resistor | 1.0 % | this record; a part requirement |
| pad and board leakage into the resistor node, at most 100 nA at 125 C | 0.5 % | this record; a **requirement on the pad cell and board, not shown**: no pad cell is chosen or simulated |
| sum | 4.8 % | row limit is 5 % |

Moving the resistor off-chip puts the node on a pad, so its ESD-diode reverse
leakage adds directly to the 20 uA. The pad cell must be checked against
100 nA over the `PVT` set before the row can be called met.

**Mirror error budget: +/-2 %** of the ratio (random mismatch, Vds mismatch
and IR drop together). Parts of it now have a basis and parts do not:

| Contribution | Size | Basis |
|---|---|---|
| systematic (operating-point) ratio error | about 0.0003 % | simulated at **one corner only** (ss, -40 C, 2.97 V), `sim/mirror/records/20261224-090024-single.md`; the 45-corner grid has **not run** |
| random mismatch, 3 sigma, 10 reference units against 1023 array units | 0.48 % at the area floor (0.67 % on the drawn cell) | analytic: 3 x sigma_u x sqrt(1/10 + 1/1023), sigma_u = 0.50 % (0.70 %), source devices only |
| gradient across reference and array, ground and bias-line IR drop | remainder, about 1.3 to 1.5 % | **not shown**: no placement of the reference devices and no extraction |

The simulated systematic term is near zero by construction: reference and
output legs have the same current density in both stacked devices, and the
devices are ideal copies. That argument expects it to hold at other corners,
but only one is recorded: `sim/mirror/request.json` (5 process x 3 temperature
x 3 supply) was refused twice by the batch fleet for lack of capacity and must
run before row 7 can be called shown over `PVT`. It says nothing about layout.
A cell or cascode resize that changes the density match must rerun it.

**Full-scale check**: 19 uA x 102.3 x 0.98 = 1.905 mA and
21 uA x 102.3 x 1.02 = 2.191 mA, both inside the unchanged 1.8 to 2.2 mA row.

**Passives.** The load resistors are off-chip, like the bias resistor, and the
block's analog netlists hold MOS devices only, so the `PVT` process list stays
MOS-only (spec section 1).

**Mismatch bound: 0.50 % at the worst corner and minimum full scale.** The
total 0.75 % unit budget is not re-split; the area floor moves instead, from
26.5 to 53.6 um^2 for `nfet_03v3` at W/L <= 0.252, using the simulated gm/Id
of `sim/unit-gmid/` (worst 7.17 per volt, ff, -40 C, 1.76 uA).

The move from 26.5 um^2 has four factors (sizing output section 4a): the drawn
W/L never sits at the assumed Vov of 0.4 V (at tt, 27 C, 2.0 uA it reads 5.24
per volt, not 5.0); grading at the minimum full-scale current; -40 C; and the
ff corner. The first is an error of the earlier estimate, not a corner.

## Alternatives considered

- **On-chip resistor, untrimmed**: rejected; +/-20 % does not fit a +/-10 %
  full-scale row.
- **On-chip resistor with trim**: not chosen; no trim circuit or test-time
  calibration is designed. A superseding record can adopt one.
- **Widen the full-scale row**: rejected; it relaxes a performance row to fit
  an unbuilt part.
- **Re-split the 0.75 % budget** (give the source more than 0.50 %): rejected;
  the cascode, switch and IR-drop terms that would give up room are not
  modelled.
- **Lower gm/Id with a smaller W/L**: possible, and lowers the area floor
  (43.9 um^2 at 2.3/11.2). Left to the cell design, which must check headroom.

## Consequences

- The block needs a pin for the bias resistor. The loop's stability with that
  node off-chip is **not verified**. PDK resistor corners do not cover an
  off-chip part; if the resistor moves on-chip, the `PVT` set must add them.
- **The DR-0006 cell (W 2.6 um, L 10.3 um) no longer meets the area floor**:
  0.70 % sigma at the worst corner. The schematic, layout and LVS records are
  unchanged by this record and must be redone for a resized cell.
- Gate area about doubles (0.027 to 0.055 mm^2). Routing length, array IR drop
  and gradient exposure grow with it; none is modelled.
- The opamp common-mode conflict of DR-0005 (I10) is not resolved here.
