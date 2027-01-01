# 0011: Reference and full-scale budget, and the worst-corner mismatch bound

- **Status**: proposed
- **Date**: 2026-12-24
- **Decided by**: pending operator ratification (with DR-0001). Raised by the
  EE-key review of the ratification packet (PR #29, findings F1 to F3).
  Revised 2026-12-28 for the EE review at `ccc2990`, and again on 2026-12-28
  for the 45-corner mirror grid (#273). Revised 2026-12-29 for the computed
  rail voltage drop (#279).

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

**Bias resistor: external, 60 kohm (1.2 V / 20 uA).** Require +/-0.5 %
initial tolerance at 27 C and a maximum absolute temperature coefficient
(TCR) of 25 ppm/K over -40 to +125 C. These are part requirements.
The largest excursion from 27 C is 98 K, so drift relative to the initial
resistance is at most 0.245 %. Combining the two factors gives
`R/Rnom = (1 +/- 0.005) x (1 +/- 0.00245)`, or 0.99256225 to 1.00746225.
This fits the +/-1 % total resistance envelope. Current varies as 1/R, so
the largest absolute current error from the resistor alone is
`1/0.99256225 - 1`, rounded up to 0.75 %.

**One reference condition: untrimmed and uncalibrated.**

**Mirror ratio: 1023:10 = 102.3** (10 unit devices in the diode stack), as
DR-0006 already draws. Nominal full scale is 2.046 mA.

**Reference input row: 20 uA +/-5 %** (was +/-10 %). The following linear
sum allocates the budget against nominal current. It assumes the offset
allowance holds across the reference window.

| Term | Size | Source |
|---|---|---|
| bandgap voltage, untrimmed 3 sigma | 2.0 % | `gf180-bandgap` pinned target (DR-0004); not measured |
| opamp offset, worst absolute mean + 3 sigma, 15.458 mV on 1.2 V | 1.3 % | `gf180-opamp` pinned simulation (I11); **unbounded over the reference window** (I10) |
| external resistor, initial tolerance and drift | 0.75 % | current error from the part requirements above |
| pad and board leakage at the resistor node, at most 100 nA in magnitude | 0.5 % | requirement over PVT, **not shown**: no pad cell is chosen or simulated |
| conditional sum | 4.55 % | 2.0 + 1.3 + 0.75 + 0.5, against the 5 % limit |

The bandgap window is 1.176 to 1.224 V. The pinned follower test gives
a common-mode intersection of 1.185 to 2.705 V (I10, systematic only).
The low end is 9 mV below that floor. The offset Monte Carlo result in
I11 gives no bound there. The two extrema come from different corners.
The bias loop must establish operation and offset across the whole window
before row 16 can be called met.

As a check on the arithmetic, if the 15.458 mV offset allowance holds,
the simultaneous extremes including leakage give
`(1176 - 15.458)/60.447735 - 0.1 = 19.099 uA` and
`(1224 + 15.458)/59.553735 + 0.1 = 20.912 uA` (mV, kohm and uA).
These are conditional estimates. **Row 16 is not shown.**

Moving the resistor off-chip puts the node on a pad, so its ESD-diode reverse
leakage adds directly to the 20 uA. The pad cell must be checked against
100 nA over the `PVT` set before the row can be called met.

**Mirror error budget: +/-2 % of the ratio, not shown.** The total includes
random mismatch, Vds mismatch, gradient and IR drop.

| Contribution | Size | Basis |
|---|---|---|
| systematic (operating-point) ratio error | at most 0.017 % | simulated over the 45-corner grid (5 process x 3 temperatures x 3 supplies, 3 reference currents), batch job `klt-sim-224f581c0b2a`, `sim/mirror/records/20261228-182505-corners.md`; worst at ff, 3.63 V, 125 C, 19 uA |
| random mismatch, 3 sigma, 10 reference units against 1023 array units | 0.48 % at the area floor (0.67 % on the drawn cell) | analytic: 3 x sigma_u x sqrt(1/10 + 1/1023), sigma_u = 0.50 % (0.70 %), source devices only |
| ground and bias-rail IR drop, drawn layout | **7.5 % in the worst modelled case**; 3.0 % at nominal resistance, gm/Id and load. Exceeds the whole budget | computed, not measured: distributed network of the drawn `vss`, `vbn`, `iref` metal, [record](../../verification/rail-ir/records/20261229-211420.md) |
| gradient across reference and array | unbounded | reference devices are placed, but no gradient bound is available |

The simulated systematic term is near zero by construction: reference and
output legs have the same current density in both stacked devices, and the
devices are ideal copies. The 45-corner grid in `sim/mirror/request.json`
ran as batch job `klt-sim-224f581c0b2a` (45 of 45 units passed,
`sim/mirror/records/20261228-182505-corners.md`). Its worst absolute error is
0.017 % of the ratio, both with the 50 ohm load (102.3174 at ff, 3.63 V,
125 C, 19 uA) and with the compliance load (102.3171 at the same corner and
current). Every ratio is above 102.3 except at ss and sf at 2.97 V, where it
is at most 0.0003 below; the one-corner record
`sim/mirror/records/20261224-090024-single.md` is that best corner. The grid
covers only the systematic term. It gives no bound on gradient or IR drop. A
cell or cascode resize that changes the density match requires a rerun.

**Rail voltage drop** (computed, not measured;
[method](../../verification/rail-ir/README.md)). The
[layout generator](../../layout/gen_array.py) places the reference pairs in the
bias block above the array, and the `vss` mesh is drawn in 0.28 um wire. With
all 1023 array units and 10 reference units conducting, `vss` sits 18.0 to
29.6 mV above the connection point across the array and 11.6 to 22.5 mV across
the reference units. Two array units differ by up to 11.6 mV. The array
sources sit above the reference sources on average, so the mirror ratio falls.

| Condition | Ratio change | Static INL, endpoint | DNL |
|---|---|---|---|
| worst covered resistance mix (Via3 at 0 ohm, all else max) at 125 C, gm/Id 7.173 per volt (ff, -40 C) | -7.5 % | 0.67 LSB (best-fit 0.76) | 0.99 LSB |
| all resistances max at 125 C, same gm/Id | -7.4 % | 0.63 LSB (best-fit 0.72) | 0.94 LSB |
| all resistances max and ff gm/Id, both at 125 C | -4.4 % | 0.36 LSB | 0.54 LSB |
| all resistances max and ff gm/Id, both at -40 C | -4.1 % | 0.34 LSB | 0.50 LSB |
| nominal resistance at 25 C, tt gm/Id at 27 C, high load (21 uA, ratio 1.02) | -3.2 % | 0.28 LSB | 0.42 LSB |
| the same at nominal load (20 uA, ratio 1.00) | -3.0 % | 0.26 LSB | 0.39 LSB |

Unless stated, loads are the high end of the budget (21 uA, ratio 1.02). The
worst case is taken over 271 min / max / ideal mixes of the four metal and four
via levels, each metric separately. Setting every resistance to maximum is not
the worst: a smaller Via3 resistance enlarges all the errors. Intermediate
values are not searched. The hot resistance and cold gm/Id cannot occur
together, but the error is proportional to their product, so the product of the
two maxima covers every single temperature.

**These are results of a fixed-load, first-order model, not a bound on the
physical circuit.** The model omits, and does not bound, the current source's
drain voltage following the cascode (including the 0.47 mV spread of cascode
gate voltage) and body-to-source voltage differences between the source and
substrate taps. INL is over all 1024 codes through
[`switching_sequence.json`](../../layout/switching_sequence.json), with the
four binary groups at their own unit positions; endpoint means the line through
codes 0 and 1023. These are deterministic errors alone: no random mismatch and
no gradient (mismatch model: none; Monte Carlo samples: 0).

The layout has no pads. The result assumes an ideal external connection at the
`vss` pin label on the top M4 rail. The result depends strongly on that: over
the other points tried (far end of the top rail, two points on the bottom rail,
both rails together) the ratio term runs from -3.9 % to +1.5 % and endpoint INL
from 0.59 to 0.81 LSB. A bottom-rail connection under the pin brings the ratio
term to -0.5 %, but no point tried brings INL within 0.5 LSB. Contact,
substrate and diffusion resistance are not in the network.

The bias lines do not contribute at this level. No array gate draws current:
`vbn` differs by 14 uV across the array gates. `iref` drops 0.64 mV from the
pin to the reference cascodes.

**The drop is too large on `vss`; the layout is not changed here.** The
horizontal paths (M4 rails, M2 row buses) and the vertical M3 tracks all
matter: making any one layer ideal still leaves at least 1.9 % of ratio error.
Dividing the sheet resistance of all of M1 to M4 by k, vias unchanged, gives:

| k | Ratio change | INL, endpoint |
|---|---|---|
| 2 | -4.0 % | 0.31 LSB |
| 4 | -2.1 % | 0.17 LSB |
| 8 | -1.2 % | 0.10 LSB |

So, with the assumed connection, the target is an effective `vss` metal
resistance about 8 times lower than drawn, for the drop to leave room in the
2 % budget for random mismatch and gradient. This is not a wire width: the top
M4 `vss` and `iref` centerlines are 0.60 um apart, so widening `vss` eightfold
(to about 2.2 um) in place would overlap `iref`. A rail and via arrangement
that fits has not been drawn or extracted. The sweep scales the all-max case,
not the worst mix. Placing the reference units' ground return where
it sees the array's mean potential could reduce the ratio term instead; that
has not been analysed. Either change, and any unit-cell resize, requires
`verification/rail-ir/` to be rerun. A spatial-gradient bound is also open.

**Full-scale check, conditional on the mirror budget.** The extremes are
19 uA x 102.3 x 0.98 = 1.905 mA and 21 uA x 102.3 x 1.02 = 2.191 mA,
both inside the 1.8 to 2.2 mA row. The drawn rails do not meet that condition.
At the low end the loads are 1.862 uA per array unit (19 uA, ratio 0.98) and
1.900 uA per reference unit. A solve at those loads and the worst-ratio mix
gives -6.52 %
([record](../../verification/rail-ir/records/20261229-211420.md)). Then
19 uA x 102.3 x (1 - 0.0652) = 1.817 mA, and about 1.80 mA with the random and
systematic terms, leaving nothing for gradient. **Row 7 is not shown.**

**Passives.** The off-chip loads are exactly 50 ohm each for grading. This
test condition specifies no tolerance for a physical load. The bias resistor
is also off-chip and the analog netlists hold MOS devices only, so the `PVT`
process list stays MOS-only (spec section 1).

**Mismatch bound: 0.50 % at the worst corner and minimum full scale.** The
total 0.75 % unit budget is not re-split; the area floor moves instead, from
26.5 to 53.6 um^2 for `nfet_03v3` at W/L <= 0.252, using the simulated gm/Id
of `sim/unit-gmid/` (worst 7.17 per volt, ff, -40 C, 1.76 uA). The sizing
report checks the archived netlist hash and its source geometry against the
drawn device. A resize needs matching gm/Id evidence before it gets a
mismatch estimate.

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
  the cascode and switch terms that would give up room are not modelled, and
  the computed IR-drop term of the drawn layout takes room rather than giving
  it up.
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
  and gradient exposure grow with it. The IR drop is computed for the drawn
  cell only; gradient is not modelled.
- **The drawn `vss` routing does not support the mirror budget.** It needs
  wider or added metal, or a different reference ground return.
- The opamp common-mode conflict of DR-0005 (I10) is not resolved here.
