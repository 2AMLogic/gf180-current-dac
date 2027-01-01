# verification/rail-ir

DC voltage drop on the `vss`, `vbn` and `iref` rails of the drawn analog array,
and what that deterministic pattern does to the mirror ratio and to static
linearity (issue #279). **Computed, not measured**: no silicon, and no circuit
simulation of the DAC.

```
python3 verification/rail-ir/rail_ir.py            # solve, print the summary
python3 verification/rail-ir/rail_ir.py --record   # also write records/<stamp>.{json,md}
python3 verification/rail-ir/rail_ir.py --check    # CI
python3 verification/rail-ir/test_rail_ir.py       # analytic tests of the mesher
```

All need the pip `klayout` pinned in `layout/toolchain.json`, nothing else.
`--record` also needs the PDK of `sim/pdk.json`, to check `resistances.json`
against it. A solve takes a few minutes; `--record` takes tens of minutes for
the sensitivity runs.

**Rerun `--record` after any layout change** (for example a unit-cell resize).
`--check` fails if the newest record's stream, switching sequence, PDK
revision, resistances, gm/Id, all-max results (including DNL), per-cell
voltages or worst cases differ from a fresh solve. Records are append-only.

gm/Id comes from the record `spec/sizing/size.py` pins, with its netlist-hash
and drawn-geometry checks, and the full process x temperature sweep is
required. A resize therefore needs a new sweep and a new pin there first.

## Method

1. **Network.** `network.py` meshes the merged metal of each net of the
   committed GDS into a 2-D sheet-resistance grid; each via cut is a resistance
   between the cells it overlaps. Cell and terminal positions come from
   `layout/gen_array.py`, so nothing is restated by hand.
2. **Loads.** `vss`: every array unit sinks 2.142 uA (21 uA reference, ratio
   2 % high) and each of the 10 reference units 2.1 uA, injected uniformly over
   the source strip of the current-source device. Dummies carry nothing. The
   pattern does not depend on the code, since the current is steered between
   `outp` and `outn` and never turned off. `iref`: 21 uA enters at the pin and
   leaves at the reference cascode drains. `vbn`: only the difference between
   each reference unit's sink and its cascode's supply flows. Array gates draw
   no current on either bias net.
3. **Conversion.** A unit's relative current error is `-gm/Id x (u - u_ref)`,
   where `u` is its source voltage minus its gate (`vbn`) voltage and `u_ref`
   the mean over the reference units. The mirror ratio changes by the mean of
   this over the array. INL uses the per-unit errors, grouped by element and by
   binary bit, through `layout/switching_sequence.json`.

## Which resistance goes with which gm/Id

| | value | source in the PDK |
|---|---|---|
| sheet resistance, M1 to M4 | 0.104 ohm/sq max (0.090 nom, 0.076 min) | `libs.ref/gf180mcu_fd_sc_mcu7t5v0/techlef/*__{max,nom,min}.tlef` |
| via resistance | 15 ohm per cut max (4.5 nom, 0 min) | same files |
| temperature coefficient | +3.33e-3 /K from 25 C | `libs.tech/ngspice/sm141064.ngspice`, subcircuits `rm1` to `rm4` |

The ngspice model's sheet resistance (0.09 +/- 0.012) is no higher than the
techlef maximum. The techlef states no temperature; its values are taken at
25 C. No file gives a via temperature coefficient; the metal one is applied.

The worst case multiplies the **largest-error resistance mix (hot, 125 C:
x1.333)** by the **largest gm/Id on record (ff, -40 C: 7.173 per volt, at the
smallest unit current)** and the largest current. The two temperatures cannot
occur together. The error is a product of the two positive factors, so the
product of their separate maxima is at least as large as the product at any
one temperature. Records also give the same-temperature pairings.

**Which resistance cases are covered.** Differences between cells are not
monotonic in each level's resistance, so setting everything to maximum is not
the worst case: a smaller Via3 resistance makes all the errors larger. No
correlation between levels is assumed. Records solve every mix of M1 to M4 at
techlef min or max with each of Via1 to Via4 at max or ideal (the techlef
minimum, 0 ohm), and every other via level at nominal with the metal at max.
Each metric reports its own worst case over these mixes. Resistances between
the covered values are not searched, so this is a worst case **over the covered
cases**, not a proven bound over the continuous ranges.

## Assumptions and limits

- **External `vss` connection**: an ideal connection at the `vss` pin label, on
  the top M4 rail. The layout has no pads. Records show other connection points.
- **Metal only.** Substrate and diffusion conduction in parallel with `vss` are
  left out, as is contact resistance, which is the same for every source.
- **Fixed loads, first order.** `gm/Id x dv` ignores the second-order term and
  the fall in current (hence in drop) that the error itself causes; both reduce
  the error. Not included, and **not bounded**: the current source's drain
  voltage moving with the cascode (channel-length modulation), including the
  0.47 mV spread of cascode gate voltage on `iref`, and body-to-source voltage
  differences between the source and substrate taps. Every figure here is a
  result of this model, not a bound on the physical circuit.
- **Layer mix.** Differences between cells are not monotonic in each layer's
  resistance, so records also solve all 32 min / max mixes.
- **DC only.** No switching transient, no driver return current, no
  electromigration check.
- No random mismatch and no gradient: this term adds to both.

## Checks

- Current leaving the `vss` connection, summed from the edges, equals the
  injected current.
- A coarse mesh (lines at metal vertices, and at via edges only where no metal
  edge is within 50 nm) agrees with the fine mesh (all via and port edges) to
  within 2 % of the largest drop.
- One-off cross-check, not in CI: an `ngspice` operating point of the fine `vss`
  netlist (411k nodes) agreed with this solver at five probed cells to within
  the printed precision (about 8 digits).

## Tool note

`klt extract --resistance-graph` (klt 0.10.16.dev370) did not finish `vss`: the
net has about 7000 device terminals and hit a 900 s per-net budget, leaving
`status: unsupported`. Filed as
[klayout-tools#12099](https://github.com/2AMLogic/klayout-tools/issues/12099).
`--distributed-rc` was not run: it is a terminal-ordered approximation, not
the drawn route.
