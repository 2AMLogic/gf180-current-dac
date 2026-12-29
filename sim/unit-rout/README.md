# Unit-cell output resistance and headroom

Checks the spec row "Unit output impedance (DC)" (>= 12.8 Mohm per unit cell,
output from 0.15 V below the supply up to the supply) on the generated
`unit_cell` and `bias` subcircuits, and records `Vds`/`Vdsat` of the stack.
Schematic level: no mismatch, no extraction.

`gen.py` writes `rout.spice` and the two requests; it holds no device size.
The sizes come from `design/analog/dac_analog.spice` by `.include`; the two
shorted variants are copies of that file's `unit_cell`, so **rerun `gen.py`
after a resize**.

    python3 sim/unit-rout/gen.py            # or --check
    export PDK_ROOT=~/.ciel
    klt sim sim/unit-rout/request.json --backend batch --format json \
      --report-out sim/unit-rout/records/<stamp>-corners.json --wait-for-capacity 600
    klt sim sim/unit-rout/request-tight.json --backend batch --format json \
      --report-out sim/unit-rout/records/<stamp>-tight.json --wait-for-capacity 600
    gzip -n sim/unit-rout/records/<stamp>-*.json
    python3 sim/unit-rout/record.py <stamp>

`klt sim` exits 3 and the report status is `fail` even when the committed cell
passes: the limit also grades the controls, which are expected to miss it. The
cell's verdict is in the record. Any future signoff use of these reports
requires explicit expected-control grading or separate control reports.

The record writer verifies the complete, unique PVT and measurement grid in
each report, the requested solver options, and matching archived circuit,
PDK and simulator identities. Invalid or incomplete inputs exit with an
error before writing a record. A written record can have a PASS, FAIL or
INCONCLUSIVE verdict. PASS requires every DUT resistance check to meet the
floor and every 10 Mohm shunt check to miss it, at both settings. The
tolerance comparison gives the observed minima across both runs, and
identifies any changes in the threshold decisions. Records are append-only.

Regression tests using the archived reports (no simulator required):

    python3 sim/unit-rout/test_record.py

Record `records/20261229-165811-corners.md`: the committed cell passes at all 45 corners
and 19/20/21 uA, worst 9.49 Gohm (ff, 3.63 V, 125 C, 19 uA).
