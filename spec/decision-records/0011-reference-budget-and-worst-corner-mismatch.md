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

**Reference input row: 20 uA +/-5 %** (was +/-10 %). Linear worst case:

| Term | Size | Source |
|---|---|---|
| bandgap voltage, untrimmed 3 sigma | 2.0 % | `gf180-bandgap` pinned target (DR-0004); not measured |
| opamp offset, worst mean + 3 sigma, 15.458 mV on 1.2 V | 1.3 % | `gf180-opamp` pinned record (DR-0005); simulated |
| external resistor | 1.0 % | this record; a part requirement |
| sum | 4.3 % | row limit is 5 % |

**Mirror error budget: +/-2 %** of the ratio (random mismatch, Vds mismatch
and IR drop together). This is an **assumed budget with no simulation**.

**Full-scale check**: 19 uA x 102.3 x 0.98 = 1.905 mA and
21 uA x 102.3 x 1.02 = 2.191 mA, both inside the unchanged 1.8 to 2.2 mA row.

**Mismatch bound: 0.50 % at the worst corner and minimum full scale.** The
total 0.75 % unit budget is not re-split; the area floor moves instead, from
26.5 to 53.6 um^2 for `nfet_03v3` at W/L <= 0.252, using the simulated gm/Id
of `sim/unit-gmid/` (worst 7.17 per volt, ff, -40 C, 1.76 uA).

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
