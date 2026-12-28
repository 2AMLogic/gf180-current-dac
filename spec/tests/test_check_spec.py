"""Run: python3 -m unittest discover -s spec/tests"""

import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_spec  # noqa: E402

GOOD_SPEC = """# s
## 1. Parameter table
| Parameter | Min | Typ | Max | Condition | Corners |
|---|---|---|---|---|---|
| A | 1 | 2 | 3 | c | PVT |
## 2. Tiers
[r](decision-records/0001-x.md)
"""
REC = "# 0001\n\n- **Status**: proposed\n- **Date**: d\n"


class Check(unittest.TestCase):
    def _build(self, spec=GOOD_SPEC, rec=REC, readme="0001-x.md", name="0001-x.md"):
        repo = tempfile.TemporaryDirectory()
        self.addCleanup(repo.cleanup)
        spec_dir = Path(repo.name) / "spec"
        (spec_dir / "decision-records").mkdir(parents=True)
        (spec_dir / "target-spec.md").write_text(spec)
        (spec_dir / "README.md").write_text(readme)
        if rec is not None:
            (spec_dir / "decision-records" / name).write_text(rec)
        return spec_dir

    def test_pass(self):
        self.assertEqual(check_spec.check(self._build()), [])

    def test_empty_cell(self):
        bad = GOOD_SPEC.replace("| A | 1 | 2 | 3 | c | PVT |", "| A | 1 | 2 | 3 | c |  |")
        self.assertTrue(any("six non-empty" in e for e in check_spec.check(self._build(spec=bad))))

    def test_missing_record(self):
        errs = check_spec.check(self._build(rec=None))
        self.assertTrue(any("missing record" in e for e in errs))

    def test_bad_status(self):
        errs = check_spec.check(self._build(rec="# x\n- **Status**: maybe\n"))
        self.assertTrue(any("Status" in e for e in errs))

    def test_gap_in_numbering(self):
        errs = check_spec.check(self._build(name="0002-x.md", readme="0002-x.md"))
        self.assertTrue(any("contiguous" in e for e in errs))

    def test_missing_index_row(self):
        errs = check_spec.check(self._build(readme="empty"))
        self.assertTrue(any("index row" in e for e in errs))

    def _req(self, row):
        d = self._build(readme="0001-x.md requirements.md PROPOSED")
        (d / "requirements.md").write_text(
            "## 2. Sources\n| ID | S | C | A | L |\n|---|---|---|---|---|\n| S1 | a | b | c | d |\n"
            "## 3. Requirements\n| ID | Item | Value | Class | Source |\n|---|---|---|---|---|\n"
            + row + "\n## 4. x\n")
        return check_spec.check(d)

    def test_req_ok(self):
        self.assertEqual(self._req("| R1 | i | v | design choice | S1 |"), [])
        self.assertEqual(self._req("| R1 | i | v | model output | none, provisional |"), [])

    def test_req_bad_class(self):
        self.assertTrue(any("class" in e for e in self._req("| R1 | i | v | measured | S1 |")))

    def test_req_unsourced(self):
        self.assertTrue(any("cites no source" in e for e in self._req("| R1 | i | v | requirement | n/a |")))

    def test_req_unknown_source(self):
        self.assertTrue(any("unknown source" in e for e in self._req("| R1 | i | v | requirement | S9 |")))

    def _sens(self, row, extra="identified test scenarios, not measured, assumed-model yield"):
        d = self._build(readme="0001-x.md sensitivity-plan.md PROPOSED")
        (d / "sensitivity-plan.md").write_text(
            extra + "\n## 3. Sensitivity matrix\n| ID | A | V | Q | E | U |\n|---|---|---|---|---|---|\n"
            + row + "\n## 4. x\n")
        return check_spec.check(d)

    def test_sens_ok(self):
        self.assertEqual(self._sens("| G1 | a | v | q | e | u |"), [])

    def test_sens_empty_cell(self):
        self.assertTrue(any("six" in e for e in self._sens("| G1 | a | v | q | e |  |")))

    def test_sens_missing_qualification(self):
        errs = self._sens("| G1 | a | v | q | e | u |", extra="nothing")
        self.assertTrue(any("qualification" in e for e in errs))

    def _iface(self, row, text_extra=""):
        d = self._build(readme="0001-x.md interface-evidence.md PROPOSED")
        (d / "interface-evidence.md").write_text(
            text_extra + "\n## 2. Interface table\n| ID | I | N | P | S | St |\n|---|---|---|---|---|---|\n"
            + row + "\n## 3. x\n")
        return check_spec.check(d)

    def test_iface_ok(self):
        self.assertEqual(self._iface("| I1 | i | n | p | `a.md` @abcdef0 | shown |"), [])
        self.assertEqual(self._iface("| I1 | i | n | p | not documented in pin | open |"), [])

    def test_iface_bad_status(self):
        self.assertTrue(any("status" in e for e in self._iface("| I1 | i | n | p | @abcdef0 | fine |")))

    def test_iface_no_pin(self):
        self.assertTrue(any("@<pin>" in e for e in self._iface("| I1 | i | n | p | README | shown |")))

    def test_iface_empty_cell(self):
        self.assertTrue(any("six" in e for e in self._iface("| I1 | i | n | p | @abcdef0 |  |")))

    def test_iface_lock_pin_named(self):
        d = self._build(readme="0001-x.md interface-evidence.md PROPOSED")
        (d / "interface-evidence.md").write_text(
            "## 2. Interface table\n| ID | I | N | P | S | St |\n|---|---|---|---|---|---|\n"
            "| I1 | i | n | p | @abcdef0 | shown |\n## 3. x\n")
        (d.parent / "reuse.lock.json").write_text(
            '{"edges": [{"name": "x", "commit": "0123456789abcdef"}]}')
        self.assertTrue(any("not named" in e for e in check_spec.check(d)))

    def _val(self, row, outcome="pending", review=True, readme="validation-plan.md reviews/0001-engineering-and-market.md"):
        d = self._build(readme="0001-x.md PROPOSED " + readme)
        (d / "validation-plan.md").write_text(
            "99.92 % assumed-model yield\n## 2. Validation items\n| ID | Q | E | R | Caps | Stop | Status |\n"
            "|---|---|---|---|---|---|---|\n" + row + "\n## 3. x\n")
        if review:
            (d / "reviews").mkdir()
            (d / "reviews" / "0001-engineering-and-market.md").write_text(f"- **Outcome**: {outcome}\n")
        return check_spec.check(d)

    GOOD_VAL = "| V1 | q | e | r | 500 samples / 1 request / 1 retry | stop | unrun, needs separate authorization |"

    def test_val_ok(self):
        self.assertEqual(self._val(self.GOOD_VAL), [])

    def test_val_missing_cap(self):
        row = self.GOOD_VAL.replace("500 samples / 1 request / 1 retry", "500 samples")
        self.assertTrue(any("caps" in e for e in self._val(row)))

    def test_val_empty_stop(self):
        row = self.GOOD_VAL.replace("| stop |", "|  |")
        self.assertTrue(any("seven" in e for e in self._val(row)))

    def test_val_not_unrun(self):
        row = self.GOOD_VAL.replace("unrun, needs separate authorization", "done")
        self.assertTrue(any("status" in e for e in self._val(row)))

    def test_val_bad_outcome(self):
        self.assertTrue(any("Outcome" in e for e in self._val(self.GOOD_VAL, outcome="approved")))

    def test_val_review_missing(self):
        self.assertTrue(any("missing" in e for e in self._val(self.GOOD_VAL, review=False)))

    def test_val_unindexed(self):
        self.assertTrue(any("index row" in e for e in self._val(self.GOOD_VAL, readme="")))

    def test_real_spec(self):
        self.assertEqual(check_spec.check(), [])


class ReferenceBudget(unittest.TestCase):
    def test_resistor_current_and_conditional_sum(self):
        spec = check_spec.SPEC_DIR
        rows = check_spec.table_rows(
            (spec / "target-spec.md").read_text(), "## 1. Parameter table", "## 2.")
        reference = next(row for row in rows if row[0] == "Reference current input")
        low, nominal, high = (float(cell.split()[0]) for cell in reference[1:4])
        initial, tcr = map(float, re.search(
            r"\+/-([\d.]+) % initial tolerance at 27 C and max absolute TCR (\d+) ppm/K",
            reference[4]).groups())
        record = (spec / "decision-records/0011-reference-budget-and-worst-corner-mismatch.md")
        budget = check_spec.table_rows(record.read_text(), "| Term | Size", "The bandgap window")
        bandgap, offset, resistor, leakage, total = (
            float(row[1].split()[0]) for row in budget)

        for temperature in (-40, 125):
            drift = abs(temperature - 27) * tcr * 1e-6
            for sign in (-1, 1):
                ratio = (1 + sign * initial / 100) * (1 + sign * drift)
                self.assertLessEqual(abs(ratio - 1), 0.01)
                self.assertLessEqual(100 * abs(1 / ratio - 1), resistor)
                current = nominal * ((1 - sign * (bandgap + offset) / 100) / ratio
                                     - sign * leakage / 100)
                self.assertLessEqual(low, current)
                self.assertLessEqual(current, high)
        self.assertAlmostEqual(bandgap + offset + resistor + leakage, total)
        self.assertLessEqual(total, 5)


class Geometry(unittest.TestCase):
    ROW = "| Unit-cell gate area (Leff x Weff) | 53.6 um^2 (nfet_03v3) | n/a |\n"
    GEN = 'CS = {{"W": "2.6u", "L": "{L}u"}}\nCS_BELOW_SPEC_FLOOR = {flag}\n'

    def _errs(self, flag="True", length="10.3", deck_length="10.3", row=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name)
        for d in ("spec", "design", "sim/unit-gmid", "sim/mirror"):
            (repo / d).mkdir(parents=True)
        (repo / "spec" / "target-spec.md").write_text(row or self.ROW)
        (repo / "design" / "gen_analog.py").write_text(
            self.GEN.format(L=length, flag=flag))
        for deck, names in (("sim/unit-gmid/gmid.spice", ("XMnamin", "XMnatyp")),
                            ("sim/mirror/mirror.spice", ("XMbr20", "XM1r20"))):
            (repo / deck).write_text("".join(
                f"{n} d g 0 0 nfet_03v3 W=2.6u L={deck_length}u\n" for n in names))
        return check_spec.check_geometry(repo / "spec")

    def test_consistent(self):
        self.assertEqual(self._errs(), [])

    def test_stale_flag(self):
        self.assertTrue(self._errs(flag="False"))
        self.assertTrue(self._errs(length="21", deck_length="21"))

    def test_floor_is_the_nfet_one(self):
        row = ("| Unit-cell gate area (Leff x Weff) | 9.0 um^2 (pfet_03v3); "
               "53.6 um^2 (nfet_03v3) | n/a |\n")
        self.assertEqual(self._errs(row=row), [])

    def test_deck_drift(self):
        self.assertEqual(len(self._errs(deck_length="11.2")), 4)


if __name__ == "__main__":
    unittest.main()
