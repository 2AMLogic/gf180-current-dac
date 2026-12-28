"""Run: python3 -m unittest discover -s spec/tests"""

import re
import shutil
import subprocess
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
    ROOT = Path(__file__).resolve().parents[2]
    GMID = Path("sim/unit-gmid/gmid.spice")
    MIRROR = Path("sim/mirror/mirror.spice")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        for relative in (
            "spec/target-spec.md", "spec/segmentation.py", "spec/sizing/size.py",
            "design/gen_analog.py", self.GMID, self.MIRROR,
            "sim/unit-gmid/records/20261224-074209-corners.json",
        ):
            target = self.repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.ROOT / relative, target)

    def _replace(self, file, old, new):
        path = self.repo / file
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1))

    def _errors(self):
        return check_spec.check_geometry(self.repo / "spec")

    def _sizing_output(self):
        return subprocess.check_output(
            [sys.executable, self.repo / "spec/sizing/size.py", "--samples", "10"],
            text=True,
        )

    def test_consistent(self):
        self.assertEqual(self._errors(), [])
        self.assertIn("0.70 % sigma at ff/novdd/-40C", self._sizing_output())

    def test_stale_flag(self):
        self._replace("design/gen_analog.py", "CS_BELOW_SPEC_FLOOR = True",
                      "CS_BELOW_SPEC_FLOOR = False")
        self.assertTrue(any("CS_BELOW_SPEC_FLOOR" in e for e in self._errors()))

    def test_floor_is_the_nfet_one(self):
        self._replace("spec/target-spec.md", "53.6 um^2 (nfet_03v3)",
                      "9.0 um^2 (pfet_03v3); 53.6 um^2 (nfet_03v3)")
        self.assertEqual(self._errors(), [])

    def test_resize_requires_matching_archived_simulation(self):
        self._replace("design/gen_analog.py", 'CS = {"W": "2.6u"', 'CS = {"W": "5.3u"')
        self._replace("design/gen_analog.py", "CS_BELOW_SPEC_FLOOR = True",
                      "CS_BELOW_SPEC_FLOOR = False")
        self.assertTrue(any("does not match the drawn current source" in e
                            for e in self._errors()))

        for relative, prefixes in ((self.GMID, ("XMnamin ", "XMnatyp ")),
                                   (self.MIRROR, ("XMb", "XM1"))):
            path = self.repo / relative
            lines = path.read_text().splitlines(keepends=True)
            path.write_text("".join(line.replace("W=2.6u", "W=5.3u")
                                    if line.startswith(prefixes) else line for line in lines))
        errors = self._errors()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("archived netlist hash does not match", errors[0])
        report = self._sizing_output()
        self.assertIn("Mismatch estimate: **unverified**", report)
        self.assertNotIn("0.49 % sigma", report)

    def test_every_mirror_source_uses_drawn_geometry(self):
        path = self.repo / self.MIRROR
        deck = path.read_text()
        names = ("XMbr19", "XM1r19", "XMbc19", "XM1c19", "XMbr20", "XM1r20",
                 "XMbc20", "XM1c20", "XMbr21", "XM1r21", "XMbc21", "XM1c21")
        for name in names:
            with self.subTest(name=name):
                line = next(line for line in deck.splitlines() if line.startswith(name + " "))
                path.write_text(deck.replace(line, line.replace("L=10.3u", "L=1.03u"), 1))
                self.assertEqual(self._errors(), [
                    f"{self.MIRROR}: {name} does not use the drawn geometry"])

    def test_every_mirror_device_uses_design_multiplicity(self):
        path = self.repo / self.MIRROR
        deck = path.read_text()
        cards = [line for line in deck.splitlines() if line.startswith("XM")]
        self.assertEqual(len(cards), 30)
        for line in cards:
            name = line.split()[0]
            with self.subTest(name=name):
                original = line.rsplit("m=", 1)[1]
                path.write_text(deck.replace(line, line.rsplit("m=", 1)[0] + "m=1", 1))
                self.assertEqual(self._errors(), [
                    f"{self.MIRROR}: {name} must use m={original} to match the design"])

    def test_sizing_and_mirror_check_follow_segmentation_owner(self):
        self._replace("spec/segmentation.py", "IREF_MIRROR_UNITS = 10", "IREF_MIRROR_UNITS = 12")
        self.assertIn("20 uA / 12 = 1.667 uA; Ifs = 1023 x Iu = 1.705 mA", self._sizing_output())
        errors = self._errors()
        self.assertEqual(len(errors), 12, errors)
        self.assertTrue(all("must use m=12" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
