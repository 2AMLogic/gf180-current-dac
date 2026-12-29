#!/usr/bin/env python3
"""Exercise record.py with the archived reports and invalid rerun inputs.

Run with python3 sim/unit-rout/test_record.py; no simulator or fleet required.
"""
import copy
import gzip
import json
import pathlib
import tempfile
import unittest
from unittest import mock

import record

STAMP = "20261229-165811"
WORST = "ff/3.630V/125C"


def corner(report, cid=WORST):
    return next(c for c in report["corners"] if c["corner_id"] == cid)


def measurement(report, name, cid=WORST):
    return next(m for m in corner(report, cid)["measurements"] if m["name"] == name)


class RecordTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archives = {}
        for kind in ("corners", "tight"):
            with gzip.open(record.RECORDS / f"{STAMP}-{kind}.json.gz", "rt") as handle:
                cls.archives[kind] = json.load(handle)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name)
        self.out = self.path / f"{STAMP}-corners.md"
        self.reports = copy.deepcopy(self.archives)
        patch = mock.patch.object(record, "RECORDS", self.path)
        patch.start()
        self.addCleanup(patch.stop)

    def write_inputs(self):
        for kind, report in self.reports.items():
            with gzip.open(self.path / f"{STAMP}-{kind}.json.gz", "wt", compresslevel=1) as handle:
                json.dump(report, handle)

    def render(self):
        self.write_inputs()
        record.main(STAMP)
        return self.out.read_text()

    def assert_invalid(self, message):
        self.write_inputs()
        with self.assertRaisesRegex(SystemExit, message):
            record.main(STAMP)
        self.assertFalse(self.out.exists(), "invalid report produced a record")

    def test_original_archives(self):
        text = self.render()
        self.assertIn("**PASS** for the committed cell in both runs at all 45 corners", text)
        self.assertIn("Worst (a) across both runs: **9.49 Gohm**", text)
        self.assertIn("Worst (b) across both runs: **9.65 Gohm**", text)
        self.assertIn("**on switch Msp**, 0.445 V", text)
        self.assertIn("**Valid negative control** in both runs.", text)
        self.assertIn("0.19 %", text)
        self.assertIn("7.4 %", text)
        self.assertEqual(text.count("| pass | pass |"), 135)
        with self.assertRaisesRegex(SystemExit, "append-only"):
            record.main(STAMP)
        self.assertEqual(self.out.read_text(), text)

    def test_missing_corner_in_either_report(self):
        for kind in self.reports:
            with self.subTest(kind=kind):
                report = self.reports[kind]
                report["corners"].remove(corner(report))
                report["corner_count"] -= 1
                self.assert_invalid(r"corner grid: missing .*ff/3.630V/125C")
                self.reports[kind] = copy.deepcopy(self.archives[kind])

    def test_duplicate_corner_with_correct_total(self):
        report = self.reports["corners"]
        report["corners"].remove(corner(report))
        report["corners"].append(copy.deepcopy(report["corners"][0]))
        self.assert_invalid("corners: duplicate")

    def test_unrequested_corner(self):
        corner(self.reports["tight"])["corner_id"] = "ff/3.300V/85C"
        self.assert_invalid(r"corner grid: missing .*ff/3.630V/125C.*unexpected .*85C")

    def test_wrong_corner_coordinates(self):
        corner(self.reports["tight"])["temperature_c"] = 85
        self.assert_invalid("corner coordinates do not match")

    def test_invalid_measurements(self):
        for problem in ("missing", "duplicate", "null", "nonfinite", "wrong unit"):
            with self.subTest(problem=problem):
                self.reports["tight"] = copy.deepcopy(self.archives["tight"])
                report = self.reports["tight"]
                m = measurement(report, "ac_hi.r_dut19")
                items = corner(report)["measurements"]
                if problem == "missing":
                    items.remove(m)
                elif problem == "duplicate":
                    items.append(copy.deepcopy(m))
                elif problem == "null":
                    m["value"] = None
                elif problem == "nonfinite":
                    m["value"] = float("nan")
                else:
                    m["unit"] = "A"
                self.assert_invalid(r"ff/3.630V/125C.*ac_hi.r_dut19")

    def test_failed_analysis_step(self):
        corner(self.reports["tight"])["steps"][0]["status"] = "error"
        self.assert_invalid("incomplete or wrong analysis step dc_lo")

    def test_same_baseline_for_both_inputs(self):
        self.reports["tight"] = copy.deepcopy(self.reports["corners"])
        self.assert_invalid(r"-tight.json.gz: wrong ngspice options")

    def test_wrong_baseline_options(self):
        self.reports["corners"]["environment"]["ngspice_options"]["reltol"] = 1e-7
        self.assert_invalid(r"-corners.json.gz: wrong ngspice options")

    def test_mismatched_circuits(self):
        env = self.reports["tight"]["environment"]
        analog = next(e for e in env["netlist_closure"] if e.get("path") == record.SCHEMATIC)
        analog["sha256"] = "1" * 64
        self.assert_invalid("report pair has different netlist closure")

    def test_mismatched_runner_circuits(self):
        remote = self.reports["tight"]["environment"]["remote"]
        remote["runner_netlist_closure"][0]["sha256"] = "1" * 64
        self.assert_invalid("report pair has different runner netlist closure")

    def test_mismatched_pdk(self):
        pdk = self.reports["tight"]["environment"]["remote"]["worker_environment"]["pdk"]
        pdk["stamp_sha256"] = "1" * 64
        self.assert_invalid("report pair has different runner PDK")

    def test_reordered_corner_and_measurement_rows(self):
        self.reports["tight"]["corners"].reverse()
        for c in self.reports["tight"]["corners"]:
            c["measurements"].reverse()
        self.assertIn("**PASS**", self.render())

    def test_tight_only_ac_miss(self):
        measurement(self.reports["tight"], "ac_hi.r_dut19")["value"] = 1e7
        text = self.render()
        self.assertIn("**FAIL**: at least one DUT resistance check", text)
        self.assertIn("Worst (a) across both runs: **10 Mohm**", text)
        self.assertIn("Tight run: 1 of 135 DUT cases fail (1 resistance checks)", text)
        self.assertIn("1 newly fail and 0 newly pass", text)
        self.assertIn("A cascode resize sweep is needed", text)
        self.assertIn("| pass | **fail** |", text)
        self.assertNotIn("**PASS**", text)
        self.assertNotIn("Not material", text)
        self.assertNotIn("the requirement as the supported lower bound", text)

    def test_tight_only_equivalent_resistance_miss(self):
        measurement(self.reports["tight"], "req_dut19")["value"] = 1e7
        text = self.render()
        self.assertIn("**FAIL**", text)
        self.assertIn("Worst (b) across both runs: **10 Mohm**", text)
        self.assertIn("1 newly fail and 0 newly pass", text)

    def test_dut_misses_in_both_runs(self):
        for report in self.reports.values():
            measurement(report, "ac_hi.r_dut19")["value"] = 1e7
        text = self.render()
        self.assertIn("**FAIL**", text)
        self.assertIn("both runs miss the requirement", text)
        self.assertIn("A cascode resize sweep is needed", text)
        self.assertIn("| **fail** | **fail** |", text)
        self.assertNotIn("no cascode resize sweep", text)

    def test_shunt_with_dut_measurements(self):
        # Simulate an ineffective shunt in one run; aggregate status metadata
        # is deliberately untouched. The verdict must follow actual values.
        report = self.reports["tight"]
        for c in report["corners"]:
            readings = {m["name"]: m for m in c["measurements"]}
            for m in readings.values():
                if "leak" in m["name"] and m["unit"] == "ohm":
                    m["value"] = readings[m["name"].replace("leak", "dut")]["value"]
        text = self.render()
        self.assertIn("**INCONCLUSIVE**", text)
        self.assertIn("The tight run fails 0 of 405 small-signal checks and 0 of 135", text)
        self.assertIn("**Invalid negative control**", text)
        self.assertNotIn("**PASS**", text)
        self.assertNotIn("the requirement as the supported lower bound", text)

    def test_partial_control_failure(self):
        # All 135 shunt cases still have a failing check, but one AC reading
        # meets the DUT floor. This does not validate the negative control.
        measurement(self.reports["corners"], "ac_lo.r_leak19")["value"] = record.Z_MIN
        text = self.render()
        self.assertIn("**INCONCLUSIVE**", text)
        self.assertIn("The recorded run fails 404 of 405 small-signal checks", text)
        self.assertIn("**Invalid negative control**", text)

    def test_zero_resistance_is_a_miss(self):
        measurement(self.reports["tight"], "ac_hi.r_dut19")["value"] = 0.0
        text = self.render()
        self.assertIn("**FAIL**", text)
        self.assertIn("Worst (a) across both runs: **0 ohm**", text)


if __name__ == "__main__":
    unittest.main()
