# 0005: Bias-loop amplifier: adopt gf180-opamp

- **Status**: proposed
- **Date**: 2026-10-17
- **Decided by**: pending operator ratification (with DR-0001)

## Context

The 20 uA reference current is made from the bandgap voltage by a V-to-I
bias loop (DR-0004), which needs an amplifier. `gf180-opamp` is the same-PDK
amplifier. Facts read from `2AMLogic/gf180-opamp` at
`687c03b3aca2c41f2aa591595574f702c3e1ec2e` (origin/main, 2026-10-17): schematic
level, 45-point PVT grid, DC gain worst 93.79 dB, GBW worst 11.9 MHz, phase
margin worst 71.99 degrees, quiescent power worst 311 uW, input offset mismatch
worst |mean| + 3 sigma 15.458 mV; its target spec is partially ratified, no
layout evidence, area open.

## Decision

**Adopt** `gf180-opamp` for the bias loop; pinned in `reuse.lock.json` as a
`consumes` edge at the commit above.

Why this fits: the bias loop is a DC loop on a quiet node. A 15.5 mV worst
offset on a 1.2 V reference is about 1.3 % of the reference current, a gain
error allocated in DR-0011. The offset is unbounded over the full bandgap
window (I10), so this estimate alone cannot establish full scale. The loop
bandwidth is not a requirement here, and 93.8 dB of DC gain is more than a
static bias needs.

## Alternatives considered

- **Keep (own amplifier in this repo)**: rejected; it would duplicate a block
  with a worse evidence trail, for a function that has no tight requirement.
- **Skip the amplifier (resistor + mirror reference)**: not rejected on the
  merits; a simple mirror-based reference is a legitimate cell topology. It is
  left to the bias schematic. If the schematic drops the loop, this record is
  superseded and the `reuse.lock.json` edge removed.

## Consequences

- **Not verified**: input common-mode range at 1.2 V and whether its output
  drives the mirror gate; both are bias-schematic results that do not exist
  yet. If either fails, supersede.
- The bias loop is a supply-ripple path into the 1023 cells; its PSRR is the
  adopted amplifier's, which that repo lists as systematic-only and ungraded.

## Proposed revision note (2026-10-20, increment C of issue #2)

Not a status change; this record stays `proposed`. Reassessed against the
pinned figures in [`../interface-evidence.md`](../interface-evidence.md)
(`gf180-opamp` @687c03b):

- **Common-mode range is not merely unverified; the pinned figures conflict**
  (I10). The opamp's measured intersection is 1.185 to 2.705 V (proposed bound
  1.20 V, +11.1 mV margin at 1.20 V) and the bandgap's untrimmed window reaches
  1.176 V. Whether they fail jointly is not shown. If a bias schematic cannot
  resolve it, supersede this record.
- The opamp takes an external 10 uA `ibias` that this record does not account
  for (I9).
- Noise, PSRR and loop stability into a gate load are open (I13 to I15); the
  opamp's CMRR and PSRR bounds are themselves proposed, not ratified.
- Adoption stays proposed and limited to what the table shows.
