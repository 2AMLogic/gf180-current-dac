# sim/unit-gmid

Operating-point gm/Id of one diode-connected unit current source over process
and temperature. `spec/sizing/size.py` section 4a reads one named record here
to set the unit-cell area floor (decision record 0011). Records are
append-only. This is not a mismatch Monte Carlo and makes no linearity claim.

Run from the repo root (see `sim/README.md` for the PDK pin):

    klt sim sim/unit-gmid/request.json --format json \
        --report-out sim/unit-gmid/records/<stamp>-corners.json \
        --wait-for-capacity 600
