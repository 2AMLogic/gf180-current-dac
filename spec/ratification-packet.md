# Ratification packet

A pointer index for the EE key, the market key and the operator. It lists what
to read and what ratification would edit. **Nothing in this file ratifies
anything**: every record stays `proposed`, every spec row stays a proposal, and
the PROPOSED markers stay. It restates no numbers; read them at the source.

Tracker: issue #2 (the operator keeps it open). Ratification is the operator's
act, after the key reviews.

## Decision records

All are `proposed` as of this packet.

| Record | Path | Status |
|---|---|---|
| DR-0001 | [`decision-records/0001-target-spec-ratification.md`](decision-records/0001-target-spec-ratification.md) | proposed |
| DR-0002 | [`decision-records/0002-device-flavor-and-supply.md`](decision-records/0002-device-flavor-and-supply.md) | proposed |
| DR-0003 | [`decision-records/0003-gradient-amplitude-assumption.md`](decision-records/0003-gradient-amplitude-assumption.md) | proposed |
| DR-0004 | [`decision-records/0004-reference-source-gf180-bandgap.md`](decision-records/0004-reference-source-gf180-bandgap.md) | proposed |
| DR-0005 | [`decision-records/0005-bias-loop-amplifier-gf180-opamp.md`](decision-records/0005-bias-loop-amplifier-gf180-opamp.md) | proposed |
| DR-0006 | [`decision-records/0006-analog-schematic-sizing-assumptions.md`](decision-records/0006-analog-schematic-sizing-assumptions.md) | proposed |
| DR-0007 | [`decision-records/0007-analog-layout-assumptions.md`](decision-records/0007-analog-layout-assumptions.md) | proposed |
| DR-0008 | [`decision-records/0008-digital-io-timing-budget.md`](decision-records/0008-digital-io-timing-budget.md) | proposed |
| DR-0009 | [`decision-records/0009-layout-pin-and-primitive-reproducibility.md`](decision-records/0009-layout-pin-and-primitive-reproducibility.md) | proposed |
| DR-0010 | [`decision-records/0010-signoff-tiers-doc-from-pinned-klt.md`](decision-records/0010-signoff-tiers-doc-from-pinned-klt.md) | proposed |
| DR-0011 | [`decision-records/0011-reference-budget-and-worst-corner-mismatch.md`](decision-records/0011-reference-budget-and-worst-corner-mismatch.md) | proposed |

DR-0006 to DR-0010 cover implementation choices (schematic sizing, layout,
digital timing budget, tool pins, signoff checklist). DR-0011 carries spec
content: the reference and full-scale budget and the mismatch bound.

## Open for the operator

- **Output polarity.** The spec leaves the cell polarity, and so the load
  return rail, to the cell schematic ([`target-spec.md`](target-spec.md) rows
  "Output load" and "Output compliance", section 7). DR-0006, still proposed,
  assumes an n-type sink with the loads to the positive rail. Ratifying the
  spec without DR-0006 leaves this open.

## Known gaps at this head

- Rows that are targets without demonstration: see the disposition table in
  DR-0001.
- The drawn unit cell is below the area floor of DR-0011.
- Reference current is a conditional budget. The opamp offset is unbounded
  at the low end of the bandgap window (I10), and pad leakage is unverified.
- Full scale is a conditional budget. Gradient is unbounded. The computed rail
  voltage drop of the drawn layout is 7.5 % of the mirror ratio in the worst modelled case and
  exceeds the +/-2 % mirror budget; alone it gives 0.67 LSB INL and 0.99 LSB
  DNL (DR-0011, `verification/rail-ir/`). The mirror PVT grid
  (`sim/mirror/request.json`) has run, with a worst systematic error of 0.017 %,
  and covers neither.
- INL, DNL, SFDR and unit-cell mismatch are design targets, not demonstrated
  (DR-0001). The smoke Monte Carlo uses a placeholder device.

## Spec rows under review

The 18 rows of the parameter table in [`target-spec.md`](target-spec.md)
section 1, by name:

1. Resolution
2. Update rate
3. Segmentation
4. INL, endpoint-corrected
5. DNL
6. SFDR
7. Full-scale current
8. Output load
9. Output compliance
10. Unit output impedance (DC)
11. Code-dependent output capacitance
12. Unit-cell source mismatch
13. Unit-cell gate area (Leff x Weff)
14. Supply and devices
15. Power
16. Reference current input
17. Switching sequence
18. Signoff

## Evidence to read

| Document | What it gives the keys |
|---|---|
| [`requirements.md`](requirements.md) | sources and the class of each requirement |
| [`sensitivity-plan.md`](sensitivity-plan.md) | review of the gradient assumption (DR-0003); proposed, unrun |
| [`interface-evidence.md`](interface-evidence.md) | what the pinned `gf180-bandgap` and `gf180-opamp` expose (DR-0004, DR-0005) |
| [`validation-plan.md`](validation-plan.md) | bounded, unrun validation items; each needs separate authorization |
| [`sizing/`](sizing/) | sizing model, its generated output, and the instance-independence probe |
| [`../sim/unit-gmid/`](../sim/unit-gmid/) | simulated unit-device gm/Id over process and temperature (DR-0011) |
| [`../sim/mirror/`](../sim/mirror/) | simulated systematic mirror ratio over 45 corners, worst absolute error 0.017 %; systematic term only (DR-0011) |
| [`../verification/sta/`](../verification/sta/) | provisional digital static timing |

## Review record

[`reviews/0001-engineering-and-market.md`](reviews/0001-engineering-and-market.md)
is a template with outcome `pending`. Its outcomes belong to the keys, not to
this packet or to a Builder. The key verdicts are posted on the PR that carries
this packet, by `ratify-key.sh` from the `2AMLogic/2am` checkout.

## What the operator's ratification edits

Not done by this packet; listed so the edit set is explicit.

- The `- **Status**:` line (`proposed` to `ratified`) of DR-0001..DR-0005 and
  DR-0011, and of whichever of DR-0006..DR-0010 the operator ratifies in the
  same act.
- The PROPOSED marker in [`README.md`](README.md) (line 4) and in the
  repository `README.md` target specification heading.
- The outcome fields of [`reviews/0001-engineering-and-market.md`](reviews/0001-engineering-and-market.md).
- `spec/check_spec.py` currently requires the records to stay `proposed` and the
  PROPOSED marker to remain once `requirements.md` exists; ratification must
  update that check in the same change.
