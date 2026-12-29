# Systematic mirror ratio

SPICE operating point of the decision record 0006 bias diode stack driving the
1023 unit cells, for the mirror term of decision record 0011. Devices are ideal
copies: no mismatch, no gradient, no IR drop, no extraction. It samples only
the systematic (operating-point) part of the ratio error.

`mirror.spice` holds, for each reference current 19/20/21 uA, one instance with
the output into 50 ohm to VDD (`ratio_r*`) and one with the output held 0.15 V
below VDD (`ratio_c*`). The identical unit cells are lumped with `m=1023`.
The ideal ratio is 1023/10 = 102.3.

    klt sim sim/mirror/request.json --backend batch --format json \
      --report-out sim/mirror/records/<stamp>-corners.json --wait-for-capacity 600

with `PDK_ROOT` set. The grid is 45 units (5 process x 3 temperatures x 3
supplies). Records are append-only.

The grid ran on 2026-12-28 as batch job `klt-sim-224f581c0b2a`: 45 of 45 units
passed. Record `records/20261228-182505-corners.md` (full report
`records/20261228-182505-corners.json`) gives the worst absolute ratio error
against 102.3 as **0.017 %** with the 50 ohm load (ratio 102.3174 at ff,
3.63 V, 125 C, 19 uA) and **0.017 %** with the compliance load (102.3171 at
the same corner and current). Both are simulated, with no mismatch, no
gradient, no IR drop and no extraction, so the +/-2 % mirror budget of
decision record 0011 stays not shown.

`records/20261224-090024-single.{json,md}` is the earlier one-corner local
run (`request-single.json`, ss, -40 C, 2.97 V); the grid reproduces it and
shows it to be the best corner, not the worst.
