# 0001: Target spec ratification

- **Status**: proposed
- **Date**: 2026-10-17
- **Decided by**: pending. Ratification is the operator's act, not the authoring agent's; the EE key and market key review first, as input (see Amendment 2026-10-24).

## Context

The README target table was a DRAFT; every row was a proposal (issue #2).
`spec/target-spec.md` now carries a min/typ/max, a grading condition and a
corner set for each row, the segmentation trade, the mismatch method and the
sizing, reproducible with `python3 spec/sizing/size.py`.

## Decision

Ratify `spec/target-spec.md` as the specification for the 10 bit / 100 MS/s
target, with 8 bit / 50 MS/s as the fallback and 12 bit / 200 MS/s as a
stretch that is not sized. After ratification agents may not relax a row; a
change goes through a superseding record.

**This record is Proposed.** It flips to `ratified` only when the operator
approves or merges the pull request and edits the Status line (or approves the
change that does). The README keeps a PROPOSED marker until that same change.

## Alternatives considered

- **Ratify before the sizing is reproducible**: rejected; the criteria would
  be unfalsifiable.
- **Size the 12 bit stretch first**: rejected; 10 bits closes before 12 bits
  drives array size (CLAUDE.md).
- **Agent ratifies**: rejected; the spec rows are the standard agents are
  held to.

## Consequences

- Layout, schematic and array-generator issues can cite the rows.
- Rows that are budgets, not derivations (power, reference current), are
  ratified as budgets; the spec says so.
- The gradient amplitude is an assumption (DR-0003); a ratified spec with an
  assumed gradient means INL yield is a model result until extraction.

## Proposed revision note (2026-10-20, increment C of issue #2)

Not a status change; this record stays `proposed`. Coupled assumptions
reassessed against [`../interface-evidence.md`](../interface-evidence.md): the
power row (R12) and reference-current row (R13) remain budgets with no
schematic, and the reference chain has an unresolved common-mode conflict (I10)
and an unaccounted 10 uA opamp bias (I9). Ratifying this record would ratify
those rows as budgets only; it would not ratify sibling compatibility.
Unresolved loading, common-mode and output drive, noise and PSRR requirements
stay explicit open items, not requirements.

## Proposed evidence disposition (2026-12-24, EE-key finding F4 on PR #29)

Not a status change; this record stays `proposed`. Ratifying a row below would
ratify it as a **design target, not demonstrated**. It sets the requirement and
claims nothing about meeting it.

| Row | Evidence today | Missing |
|---|---|---|
| Update rate | partial: digital static timing closes at the 3.3 V library corners under the assumed DR-0008 I/O budget (`verification/sta/`, provisional) | cell switches and drivers; the spec's full `PVT` set |
| INL, endpoint-corrected | sizing model only, with an assumed gradient (DR-0003) | unit-cell mismatch Monte Carlo; [PDK-resolved extraction](../../verification/pex/README.md) with mismatch-capable device subcircuits and distributed R on the critical rails; post-layout Monte Carlo |
| DNL | sizing model only | same as INL |
| SFDR | none; section 5 is a requirement derivation | transient simulation of the block |
| Power | none; a budget | derivation and simulation |
| Full-scale current | conditional budget (DR-0011); systematic mirror ratio simulated over the 45-corner `PVT` grid (`sim/mirror/`) | bias loop simulation; a bound on mirror gradient; `vss` routing that brings the computed IR drop (`verification/rail-ir/`, over budget as drawn) inside the budget |
| Reference current input | conditional budget (DR-0011); offset unbounded at the low end of the reference window (I10) | bias loop simulation across the bandgap window with the external resistor; pad leakage of the chosen pad cell |
| Unit-cell source mismatch and gate area | analytic, from PDK coefficients and a simulated gm/Id | unit-cell mismatch Monte Carlo |

### Divergence from current-domain siblings

`gf180-current-adc` holds statistical rows that have no Monte Carlo as DRAFT
(its `spec/target-spec.md`, citing the same practice in `sky130-sar-adc`). This
record instead proposes ratifying INL, DNL and unit-cell mismatch as **design
targets, not demonstrated**, so that layout and array work have a fixed
requirement to be graded against and agents cannot relax it. The cost is that
a ratified row here carries less evidence than a ratified row in those
siblings. The operator may instead hold rows 4, 5 and 12 DRAFT until the Monte
Carlo exists; this record does not decide that for the operator. SFDR (row 6)
is also a design target pending block-level transient simulation.

## Amendment 2026-10-24: review route (process text only)

Per the 2026-10-22 ruling (2am#5864), the EE key and the market key
(non-author agent reviewers, installed under `ratification/`) both review the
proposal first, as input; the operator then ratifies. Earlier wording in this
record and in `spec/` that called the review a "human act" is superseded. No
numeric row, target or decision in this record changed.
