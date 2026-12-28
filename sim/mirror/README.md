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
supplies). Records are append-only. **The grid has not run yet.** The first
two submissions were refused for capacity. On 2026-12-28 the batch client
stopped before uploading the netlist because the worker lacked the AWS CLI.
The only record is one corner, from `request-single.json` with `--backend local`.
