#!/usr/bin/env python3
"""Unit and regression tests for scripts/check_decoder_sta_coverage.py.

The fixtures are scratch copies of the committed inputs (the DR-0008
record, the STA and P&R requests and reports, the STA README, the routed DEF, the
as-built netlist, the SPEF and SDF, and the functional request), copied into a
tmp root and mutated per case. They cover the four things the check exists
to catch: a missing required result (a hold result removed from one corner;
the nominal SPEF/SDF row must not fill a standalone gap), a duplicate row,
inconsistent assumptions (corner list against DR-0008, budget, clock,
interconnect treatment, engine) and a different implementation identity
(the DEF digest, and an as-built netlist substituted with one that declares
the same top-level module). The regression test runs the check against the
committed tree, which is how `scripts/check_ci.py` TESTS gates the real
records on every offline run.

The end-to-end cases run the script as a real subprocess with the tmp root
as its argument, so the exit-code and stderr paths are exercised. No klt
install, PDK and no network involved.

Verify with `python3 -m unittest scripts.tests.test_check_decoder_sta_coverage`
from the repo root (or let `python3 scripts/check_ci.py` run it as part of
TESTS).
"""

import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts import check_decoder_sta_coverage as cov

SCRIPT = ROOT / "scripts" / "check_decoder_sta_coverage.py"

DR = "spec/decision-records/0008-digital-io-timing-budget.md"
STA_README = "verification/sta/README.md"
DEF = "layout/pnr/dac_digital.def"
PNR_REPORT = "layout/pnr/dac_digital.report.json"
ASBUILT_V = "layout/pnr/dac_digital.asbuilt.v"
ASBUILT_REQUEST = "verification/functional/dac_digital.asbuilt.request.json"
REQUEST = "verification/sta/request.json"
SDF_REQUEST = "verification/sta/sdf.request.json"
REPORT = "verification/sta/dac_digital.report.json"
SDF_REPORT = "verification/sta/dac_digital.sdf.report.json"
RETAINED_SDF = "verification/functional/dac_digital.tt_025C_3v30.sdf"
CORNERS = [
    "tt_025C_3v30",
    "ss_n40C_3v00",
    "ss_125C_3v00",
    "ff_125C_3v60",
    "ff_n40C_3v60",
]
SUBSTITUTED_NETLIST = """module dac_digital (clk, din, t_q, b_q);
  input clk;
  input [9:0] din;
  output [62:0] t_q;
  output [3:0] b_q;
  assign b_q = din[3:0];
  assign t_q = {63{1'b0}};
endmodule
"""


def run_check(root):
    errors = []
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rows = cov.check_sta_coverage(errors, root=root)
    return errors, rows, out.getvalue()


def edit_json(root, rel, mutate):
    path = root / rel
    doc = json.loads(path.read_text())
    mutate(doc)
    path.write_text(json.dumps(doc, indent=2) + "\n")


def corner_of(doc, corner):
    return next(c for c in doc["corners"] if c["corner"] == corner)


def replace_spef(root, text):
    path = root / cov.SPEF
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_text(text)
    readme = root / STA_README
    readme.write_text(readme.read_text().replace(
        before, hashlib.sha256(path.read_bytes()).hexdigest()))


class ScratchTree(unittest.TestCase):
    """A scratch copy of every input the check reads."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="check-decoder-sta-coverage-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        for rel in cov.INPUTS:
            dst = self.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, dst)


class CommittedTree(unittest.TestCase):
    """The committed records pass; the table shows what each row rests on."""

    def test_committed_tree_passes(self):
        errors, rows, out = run_check(ROOT)
        self.assertEqual(errors, [])
        self.assertIn("ok     standalone run: 5/5 corners", out)
        self.assertIn("ok     spef/sdf run: 1/1 corners", out)
        self.assertEqual([r["corner"] for r in rows],
                         CORNERS + ["tt_025C_3v30"])
        self.assertEqual([r["run"] for r in rows],
                         ["standalone"] * 5 + ["spef/sdf"])
        for row in rows:
            self.assertEqual((row["setup"], row["hold"]), ("ok", "ok"), row)
            self.assertEqual(row["io in/out"], "3.0/3.0 ns", row)
        self.assertEqual(
            {r["clock"] for r in rows[:5]},
            {"clk 10.0 ns (request), ideal clock"},
        )
        self.assertEqual(rows[5]["clock"], "clk 10.0 ns, ideal clock")

    def test_standalone_rows_show_voltage_and_zero_wire_rc(self):
        _, rows, _ = run_check(ROOT)
        voltages = {r["corner"]: r["voltage"] for r in rows[:5]}
        self.assertEqual(
            voltages,
            {
                "tt_025C_3v30": "3.30 V",
                "ss_n40C_3v00": "3.00 V",
                "ss_125C_3v00": "3.00 V",
                "ff_n40C_3v60": "3.60 V",
                "ff_125C_3v60": "3.60 V",
            },
        )
        self.assertEqual({r["interconnect"] for r in rows[:5]},
                         {"zero wire RC"})

    def test_spef_sdf_row_is_shown_as_its_own_run(self):
        errors, rows, out = run_check(ROOT)
        row = rows[5]
        self.assertEqual(row["run"], "spef/sdf")
        self.assertIn("SPEF dac_digital.spef", row["interconnect"])
        self.assertIn("182/182", row["interconnect"])
        self.assertIn(SDF_REPORT, out)
        self.assertIn("supplemental", out)
        self.assertEqual(errors, [])


class MissingResults(ScratchTree):
    def test_missing_hold_result_fails_naming_the_corner(self):
        def drop_hold(doc):
            entry = corner_of(doc, "ss_125C_3v00")
            del entry["worst_hold_slack_ns"]
            del entry["worst_hold_path"]

        edit_json(self.tmp, REPORT, drop_hold)
        errors, rows, _ = run_check(self.tmp)
        self.assertTrue(errors)
        self.assertTrue(
            all("'ss_125C_3v00'" in e and "hold" in e for e in errors), errors
        )
        self.assertIn(REPORT, errors[0])
        row = next(r for r in rows if r["corner"] == "ss_125C_3v00")
        self.assertEqual((row["setup"], row["hold"]), ("ok", "MISSING"))
        self.assertEqual(
            [(r["corner"], r["hold"]) for r in rows if r["hold"] != "ok"],
            [("ss_125C_3v00", "MISSING")],
        )

    def test_missing_setup_result_fails_naming_the_corner(self):
        def drop_setup(doc):
            entry = corner_of(doc, "ff_n40C_3v60")
            entry["worst_slack_ns"] = None
            entry["worst_setup_path"] = None

        edit_json(self.tmp, REPORT, drop_setup)
        errors, rows, _ = run_check(self.tmp)
        self.assertTrue(errors)
        self.assertTrue(
            all("'ff_n40C_3v60'" in e and "setup" in e for e in errors), errors
        )
        row = next(r for r in rows if r["corner"] == "ff_n40C_3v60")
        self.assertEqual((row["setup"], row["hold"]), ("MISSING", "ok"))

    def test_spef_sdf_row_cannot_fill_a_standalone_gap(self):
        def drop_corner(doc):
            doc["corners"] = [
                c for c in doc["corners"] if c["corner"] != "tt_025C_3v30"
            ]

        edit_json(self.tmp, REPORT, drop_corner)
        errors, rows, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(
            f"{REPORT}: standalone run corner 'tt_025C_3v30'", errors[0])
        self.assertIn("missing", errors[0])
        standalone = [r for r in rows if r["run"] == "standalone"]
        spef = [r for r in rows if r["run"] == "spef/sdf"]
        first = standalone[0]
        self.assertEqual(
            (first["corner"], first["setup"], first["hold"]),
            ("tt_025C_3v30", "MISSING", "MISSING"))
        self.assertEqual([(r["corner"], r["setup"], r["hold"]) for r in spef],
                         [("tt_025C_3v30", "ok", "ok")])

    def test_missing_corner_in_the_request_fails_against_dr0008(self):
        edit_json(self.tmp, REQUEST, lambda d: d["pdk"]["corners"].remove("ff_n40C_3v60"))
        errors, rows, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 2, errors)
        self.assertIn(REQUEST, errors[0])
        self.assertIn(DR, errors[0])
        self.assertIn("missing ['ff_n40C_3v60']", errors[0])
        self.assertIn("undeclared []", errors[0])
        self.assertIn(REPORT, errors[1])
        self.assertIn("'ff_n40C_3v60'", errors[1])
        self.assertIn("not declared", errors[1])
        self.assertEqual([r["corner"] for r in rows if r["run"] == "standalone"],
                         CORNERS)
        self.assertEqual([(r["corner"], r["setup"], r["hold"]) for r in rows
                          if (r["setup"], r["hold"]) != ("ok", "ok")],
                         [("ff_n40C_3v60", "MISSING", "MISSING")])

    def test_undeclared_corner_in_the_request_fails_against_dr0008(self):
        def add_low_supply(doc):
            doc["pdk"]["corners"].append("ss_125C_1v62")

        edit_json(self.tmp, REQUEST, add_low_supply)
        errors, rows, out = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(REQUEST, errors[0])
        self.assertIn("missing []", errors[0])
        self.assertIn("undeclared ['ss_125C_1v62']", errors[0])
        self.assertEqual([r["corner"] for r in rows if r["run"] == "standalone"],
                         CORNERS)
        self.assertTrue(all((r["setup"], r["hold"]) == ("ok", "ok") for r in rows))
        self.assertNotIn("ok     standalone run:", out)

    def test_duplicate_corner_row_fails(self):
        def duplicate(doc):
            doc["corners"].append(dict(corner_of(doc, "ss_n40C_3v00")))

        edit_json(self.tmp, REPORT, duplicate)
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(REPORT, errors[0])
        self.assertIn("'ss_n40C_3v00'", errors[0])
        self.assertIn("2 times", errors[0])
        self.assertIn("duplicate", errors[0])

    def test_duplicate_corner_coverage_is_ambiguous_in_either_order(self):
        for report, run, corner in ((REPORT, "standalone", "ss_125C_3v00"),
                                    (SDF_REPORT, "spef/sdf", CORNERS[0])):
            original = json.loads((ROOT / report).read_text())
            complete = corner_of(original, corner)
            incomplete = dict(complete)
            del incomplete["worst_hold_path"]
            other_rows = [r for r in original["corners"] if r["corner"] != corner]
            for pair in ((complete, incomplete), (incomplete, complete)):
                with self.subTest(run=run, complete_first=pair[0] is complete):
                    original["corners"] = [*other_rows, *pair]
                    (self.tmp / report).write_text(json.dumps(original))
                    errors, rows, out = run_check(self.tmp)
                    self.assertTrue(any(corner in e and "duplicate" in e for e in errors), errors)
                    uncovered = [(r["run"], r["corner"], r["setup"], r["hold"]) for r in rows
                                 if (r["setup"], r["hold"]) != ("ok", "ok")]
                    self.assertEqual(uncovered, [(run, corner, "AMBIGUOUS", "AMBIGUOUS")])
                    self.assertNotIn(f"ok     {run} run:", out)
            shutil.copyfile(ROOT / report, self.tmp / report)


class InconsistentAssumptions(ScratchTree):
    def test_registered_output_paths_earn_setup_and_hold_coverage(self):
        def use_output_paths(doc):
            row = corner_of(doc, CORNERS[0])
            for check in ("setup", "hold"):
                row[f"worst_{check}_path"].update(
                    check_type=f"output_{check}",
                    engine_check_role=f"output {check}",
                    startpoint="_00_/CLK", endpoint="t_q[0]",
                )

        for report in (REPORT, SDF_REPORT):
            edit_json(self.tmp, report, use_output_paths)
        errors, _, out = run_check(self.tmp)
        self.assertEqual(errors, [])
        self.assertIn("ok     standalone run: 5/5 corners", out)
        self.assertIn("ok     spef/sdf run: 1/1 corners", out)

    def test_worst_path_must_connect_the_reported_points_for_its_role(self):
        corner = "ss_125C_3v00"
        # _63_ captures din[0] and drives b_q[0]. _31_ drives t_q[31].
        cases = (
            ("hold", "din[9]", "b_q[0]"),        # no input-to-output path
            ("hold", "_63_/CLK", "_31_/D"),     # no register-to-register path
            ("hold", "din[9]", "_63_/D"),       # real pins, no connecting logic
            ("output_hold", "din[0]", "b_q[0]"),
            ("output_hold", "_31_/CLK", "b_q[0]"),
        )
        for role, start, end in cases:
            with self.subTest(role=role, start=start, end=end):
                edit_json(self.tmp, REPORT, lambda d: corner_of(d, corner)["worst_hold_path"]
                          .update(check_type=role, engine_check_role=role.replace("_", " "),
                                  startpoint=start, endpoint=end))
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(corner in e and start in e and end in e and DEF in e
                                    for e in errors), errors)
                row = next(r for r in rows if r["corner"] == corner)
                self.assertEqual((row["setup"], row["hold"]), ("ok", "MISSING"))
                self.assertNotIn("ok     standalone run:", out)
                self.assertIn("ok     spef/sdf run: 1/1 corners", out)

    def test_worst_paths_require_named_endpoints(self):
        for field, blank in (("startpoint", ""), ("endpoint", "  ")):
            with self.subTest(field=field):
                shutil.copyfile(ROOT / SDF_REPORT, self.tmp / SDF_REPORT)

                def clear_point(doc):
                    path = corner_of(doc, CORNERS[0])["worst_hold_path"]
                    path[field] = blank

                edit_json(self.tmp, SDF_REPORT, clear_point)
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(SDF_REPORT in e and CORNERS[0] in e
                                    and f"worst_hold_path.{field}" in e
                                    for e in errors), errors)
                self.assertEqual(rows[-1]["hold"], "MISSING")
                self.assertNotIn("ok     spef/sdf run:", out)

    def test_worst_paths_must_use_declared_boundary_ports(self):
        cases = (
            ("hold", {"startpoint": "din[10]"}, "startpoint", "din[10]"),
            ("setup", {"startpoint": "t_q[0]"}, "startpoint", "t_q[0]"),
            ("setup", {"check_type": "output_setup", "engine_check_role": "output setup",
                       "endpoint": "t_q[63]"}, "endpoint", "t_q[63]"),
            ("hold", {"check_type": "output_hold", "engine_check_role": "output hold",
                      "endpoint": "_31_/D"}, "endpoint", "_31_/D"),
        )
        corner = CORNERS[2]
        for check, changes, point, pin in cases:
            with self.subTest(check=check, point=point, pin=pin):
                shutil.copyfile(ROOT / REPORT, self.tmp / REPORT)
                path_key = f"worst_{check}_path"
                edit_json(self.tmp, REPORT,
                          lambda d: corner_of(d, corner)[path_key].update(changes))
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(
                    REPORT in e and corner in e and f"{path_key}.{point}" in e
                    and pin in e for e in errors), errors)
                row = next(r for r in rows if r["corner"] == corner)
                self.assertEqual(row[check], "MISSING")
                self.assertNotIn("ok     standalone run:", out)
                self.assertIn("ok     spef/sdf run: 1/1 corners", out)

    def test_worst_path_engine_role_must_match_its_check(self):
        for report, run in ((REPORT, "standalone"), (SDF_REPORT, "spef/sdf")):
            for check, wrong_role in (("setup", "hold"), ("hold", "output hold")):
                with self.subTest(report=report, check=check):
                    shutil.copyfile(ROOT / report, self.tmp / report)
                    path_key = f"worst_{check}_path"
                    edit_json(
                        self.tmp, report,
                        lambda d: corner_of(d, CORNERS[0])[path_key].update(
                            engine_check_role=wrong_role),
                    )
                    errors, rows, out = run_check(self.tmp)
                    self.assertTrue(any(
                        report in e and CORNERS[0] in e
                        and f"{path_key}.engine_check_role" in e
                        for e in errors), errors)
                    row = next(r for r in rows
                               if r["run"] == run and r["corner"] == CORNERS[0])
                    self.assertEqual(row[check], "MISSING")
                    self.assertNotIn(f"ok     {run} run:", out)
            shutil.copyfile(ROOT / report, self.tmp / report)

    def test_worst_path_slack_must_agree_with_the_aggregate(self):
        cases = (
            ("setup", 3.48558, True, "worst_slack_ns"),
            ("hold", 1e39, False, "sentinel"),
            ("hold", 10**400, True, "sentinel"),
            ("hold", float("inf"), True, "finite"),
            ("hold", 2.90574, False, "consistent_with_aggregate"),
        )
        for check, slack, consistent, diagnostic in cases:
            with self.subTest(check=check, slack=slack, consistent=consistent):
                key = f"worst_{check}_path"
                shutil.copyfile(ROOT / REPORT, self.tmp / REPORT)
                edit_json(self.tmp, REPORT, lambda d: corner_of(
                    d, "ss_125C_3v00")[key].update(
                        slack_ns=slack, consistent_with_aggregate=consistent))
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(
                    "ss_125C_3v00" in e and key in e and diagnostic in e
                    for e in errors), errors)
                row = next(r for r in rows if r["corner"] == "ss_125C_3v00")
                self.assertEqual(row[check], "MISSING")
                self.assertNotIn("ok     standalone run:", out)

    def test_finite_negative_slack_still_counts_as_coverage(self):
        def negative_slack(doc):
            entry = corner_of(doc, "ss_125C_3v00")
            entry.update(worst_slack_ns=-0.25001, worst_hold_slack_ns=-0.125)
            entry["worst_setup_path"]["slack_ns"] = -0.25
            entry["worst_hold_path"]["slack_ns"] = -0.125

        edit_json(self.tmp, REPORT, negative_slack)
        errors, rows, out = run_check(self.tmp)
        self.assertEqual(errors, [])
        row = next(r for r in rows if r["corner"] == "ss_125C_3v00")
        self.assertEqual((row["setup"], row["hold"]), ("ok", "ok"))
        self.assertIn("ok     standalone run: 5/5 corners", out)

    def test_unconstrained_sentinel_row_is_not_coverage(self):
        def unconstrain(doc):
            entry = corner_of(doc, "ss_n40C_3v00")
            entry["timing_status"] = "unconstrained"
            entry["worst_hold_slack_ns"] = 1e39
            entry["constraint_completeness"]["unconstrained_endpoints"] = {
                "status": "ok", "count": 67, "sample": [], "truncated": False,
                "reason": None,
            }

        edit_json(self.tmp, REPORT, unconstrain)
        errors, rows, _ = run_check(self.tmp)
        self.assertTrue(errors)
        self.assertTrue(all("'ss_n40C_3v00'" in e for e in errors), errors)
        joined = "\n".join(errors)
        self.assertIn("sentinel", joined)
        self.assertIn("'unconstrained'", joined)
        self.assertIn("67 unconstrained endpoints", joined)
        row = next(r for r in rows if r["corner"] == "ss_n40C_3v00")
        self.assertEqual((row["setup"], row["hold"]), ("MISSING", "MISSING"))

    def test_failed_constraint_check_cannot_earn_coverage(self):
        for report, run, corner in (
            (REPORT, "standalone", "ss_125C_3v00"),
            (SDF_REPORT, "spef/sdf", "tt_025C_3v30"),
        ):
            for check in ("unconstrained_endpoints", "unclocked_registers"):
                with self.subTest(report=report, check=check):
                    edit_json(self.tmp, report, lambda doc: corner_of(
                        doc, corner)["constraint_completeness"][check].update(
                            status="error"))
                    errors, rows, out = run_check(self.tmp)
                    shutil.copyfile(ROOT / report, self.tmp / report)
                    self.assertTrue(any(
                        report in e and corner in e and check in e
                        and "'error'" in e for e in errors), errors)
                    row = next(r for r in rows
                               if r["run"] == run and r["corner"] == corner)
                    self.assertEqual((row["setup"], row["hold"]),
                                     ("MISSING", "MISSING"))
                    self.assertNotIn(f"ok     {run} run:", out)

    def test_zero_violations_require_an_empty_complete_sample(self):
        for rel, run, corner in ((REPORT, "standalone", CORNERS[2]),
                                 (SDF_REPORT, "spef/sdf", CORNERS[0])):
            for check, pin in (("unconstrained_endpoints", "_31_/D"),
                               ("unclocked_registers", "_31_/CLK")):
                for field, value in (("sample", [pin]), ("sample", None),
                                     ("truncated", True), ("reason", "query failed")):
                    with self.subTest(report=rel, check=check, field=field, value=value):
                        shutil.copyfile(ROOT / rel, self.tmp / rel)
                        edit_json(self.tmp, rel, lambda d: corner_of(d, corner)
                                  ["constraint_completeness"][check].update({field: value}))
                        errors, rows, out = run_check(self.tmp)
                        self.assertTrue(any(rel in e and corner in e and check in e
                                            and field in e and repr(value) in e
                                            for e in errors), errors)
                        row = next(r for r in rows if r["run"] == run and r["corner"] == corner)
                        self.assertEqual((row["setup"], row["hold"]), ("MISSING", "MISSING"))
                        self.assertNotIn(f"ok     {run} run:", out)

    def test_unsuccessful_engine_log_cannot_earn_coverage(self):
        corner = "ss_125C_3v00"
        for outcome, returncode in (
            ("timeout", None), ("timeout", 0), ("exited", 1), ("exited", False),
        ):
            with self.subTest(outcome=outcome, returncode=returncode):
                edit_json(self.tmp, REPORT, lambda doc: corner_of(
                    doc, corner)["engine_log"].update(
                        outcome=outcome, returncode=returncode))
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(
                    REPORT in e and corner in e and "engine_log" in e
                    for e in errors), errors)
                row = next(r for r in rows if r["corner"] == corner)
                self.assertEqual((row["setup"], row["hold"]),
                                 ("MISSING", "MISSING"))
                self.assertNotIn("ok     standalone run:", out)
                self.assertIn("ok     spef/sdf run: 1/1 corners", out)

    def test_request_budget_must_match_dr0008(self):
        def retime(doc):
            doc["constraints"]["clock_period_ns"] = 8.0

        edit_json(self.tmp, SDF_REQUEST, retime)
        errors, _, _ = run_check(self.tmp)
        self.assertTrue(any(
            "`constraints.clock_period_ns` is 8.0, but DR-0008 sets it to 10.0"
            in e for e in errors), errors)
        self.assertTrue(any(
            "the standalone request has 10.0" in e for e in errors), errors)

    def test_wrong_input_delay_preserves_the_independent_run(self):
        for request, run, other_summary in (
                (REQUEST, "standalone", "ok     spef/sdf run: 1/1"),
                (SDF_REQUEST, "spef/sdf", "ok     standalone run: 5/5")):
            with self.subTest(request=request):
                edit_json(self.tmp, request, lambda d: d["constraints"].update(
                    input_delay_ns=2.5))
                errors, rows, out = run_check(self.tmp)
                shutil.copyfile(ROOT / request, self.tmp / request)
                self.assertTrue(any(request in e and "input_delay_ns" in e
                                    for e in errors), errors)
                for row in rows:
                    status = "MISSING" if row["run"] == run else "ok"
                    self.assertEqual((row["setup"], row["hold"]), (status, status))
                self.assertNotIn(f"ok     {run} run:", out)
                self.assertIn(other_summary, out)

    def test_per_port_delay_bounds_must_match_dr0008(self):
        cases = (
            ("input_delays", "din[9]", {"max_ns": 7.0}, ("min_ns", "max_ns")),
            ("input_delays", "din[0]", {"min_ns": 3.0}, ("max_ns",)),
            ("output_delays", "t_q[0]", {"min_ns": 2.0, "max_ns": 3.0},
             ("min_ns",)),
            ("output_delays", "b_q[3]", {"min_ns": 3.0, "max_ns": True},
             ("max_ns",)),
        )
        for request, run in ((REQUEST, "standalone"), (SDF_REQUEST, "spef/sdf")):
            for field, port, bounds, mismatches in cases:
                with self.subTest(request=request, port=port):
                    shutil.copyfile(ROOT / request, self.tmp / request)
                    edit_json(self.tmp, request, lambda d: (
                        d["constraints"].update({field: {port: bounds}})
                    ))
                    errors, _, out = run_check(self.tmp)
                    for bound in mismatches:
                        self.assertTrue(any(request in e and field in e
                                            and port in e and bound in e
                                            and "DR-0008" in e
                                            for e in errors), errors)
                    self.assertNotIn(f"ok     {run} run:", out)
                    self.assertIn("invalid I/O delay overrides", out)
            shutil.copyfile(ROOT / request, self.tmp / request)

    def test_equivalent_delay_maps_and_empty_exclusions_preserve_coverage(self):
        for request in (REQUEST, SDF_REQUEST):
            edit_json(self.tmp, request, lambda d: d["constraints"].update(
                input_delays={"din[9]": {"min_ns": 3.0, "max_ns": 3.0}},
                output_delays={"t_q[0]": {"min_ns": 3.0, "max_ns": 3.0}},
                false_path_from=[],
            ))
        for report in (REPORT, SDF_REPORT):
            edit_json(self.tmp, report, lambda d: d.update(false_path_from=[]))
        errors, _, out = run_check(self.tmp)
        self.assertEqual(errors, [])
        self.assertIn("ok     standalone run: 5/5 corners", out)
        self.assertIn("ok     spef/sdf run: 1/1 corners", out)

    def test_fully_mapped_ports_do_not_use_the_scalar_default(self):
        _, _, baseline = run_check(ROOT)
        ports = {"input": [f"din[{i}]" for i in range(10)],
                 "output": [f"b_q[{i}]" for i in range(4)] +
                           [f"t_q[{i}]" for i in range(63)]}
        for side, names in ports.items():
            def remap(doc):
                constraints = doc["constraints"]
                constraints.pop(f"{side}_delay_ns")
                constraints[f"{side}_delays"] = {
                    port: {"min_ns": 3, "max_ns": 3} for port in names}

            with self.subTest(side=side):
                shutil.copyfile(ROOT / SDF_REQUEST, self.tmp / SDF_REQUEST)
                edit_json(self.tmp, SDF_REQUEST, remap)
                errors, _, out = run_check(self.tmp)
                self.assertEqual(errors, [])
                self.assertEqual(out, baseline)
                edit_json(self.tmp, SDF_REQUEST, lambda d:
                          d["constraints"].update({f"{side}_delay_ns": 8}))
                errors, _, out = run_check(self.tmp)
                self.assertEqual(errors, [])
                self.assertEqual(out, baseline)

    def test_incomplete_delay_map_without_default_names_the_unconstrained_bit(self):
        def partial_map(doc):
            constraints = doc["constraints"]
            del constraints["input_delay_ns"]
            constraints["input_delays"] = {
                f"din[{i}]": {"min_ns": 3.0, "max_ns": 3.0} for i in range(9)}
            del constraints["input_delays"]["din[4]"]["min_ns"]

        edit_json(self.tmp, SDF_REQUEST, partial_map)
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any("din[4]" in e and "min_ns" in e and
                            "unconstrained" in e for e in errors), errors)
        self.assertTrue(any("din[9]" in e and "unconstrained" in e
                            for e in errors), errors)
        self.assertTrue(any("standalone" in e and "din[4]" in e
                            and "din[9]" in e for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_request_or_report_cannot_exclude_decoder_inputs(self):
        cases = (
            (REQUEST, "standalone", True),
            (REPORT, "standalone", False),
            (SDF_REQUEST, "spef/sdf", True),
            (SDF_REPORT, "spef/sdf", False),
        )
        for rel, run, is_request in cases:
            with self.subTest(rel=rel):
                edit_json(self.tmp, rel, lambda d: (
                    d["constraints"] if is_request else d
                ).update(false_path_from=["din[9]"]))
                errors, _, out = run_check(self.tmp)
                self.assertTrue(any(rel in e and "false_path_from" in e
                                    and "din[9]" in e for e in errors), errors)
                self.assertNotIn(f"ok     {run} run:", out)
                shutil.copyfile(ROOT / rel, self.tmp / rel)

    def test_malformed_corner_name_is_reported_as_missing_coverage(self):
        for report, run in ((REPORT, "standalone"), (SDF_REPORT, "spef/sdf")):
            with self.subTest(report=report):
                edit_json(self.tmp, report, lambda d: (
                    corner_of(d, CORNERS[0]).update(corner=[CORNERS[0]])
                ))
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(report in e and "nonblank string" in e
                                    for e in errors), errors)
                self.assertTrue(any(report in e and CORNERS[0] in e
                                    and "missing" in e for e in errors), errors)
                row = next(r for r in rows
                           if r["run"] == run and r["corner"] == CORNERS[0])
                self.assertEqual((row["setup"], row["hold"]), ("MISSING", "MISSING"))
                self.assertNotIn(f"ok     {run} run:", out)
                shutil.copyfile(ROOT / report, self.tmp / report)

    def test_report_clock_must_match_its_request(self):
        def retime(doc):
            doc["clock_targets"] = {
                "clocks": [{"port": "clk", "period_ns": 8.0}],
                "clock_groups": [],
            }

        edit_json(self.tmp, REPORT, retime)
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(REPORT, errors[0])
        self.assertIn("8.0", errors[0])
        self.assertIn("10.0", errors[0])

    def test_supplemental_single_clock_list_matches_scalar_shorthand(self):
        def use_list(doc):
            c = doc["constraints"]
            c["clocks"] = [{"port": c.pop("clock_port"),
                            "period_ns": c.pop("clock_period_ns")}]

        edit_json(self.tmp, SDF_REQUEST, use_list)
        self.assertEqual(run_check(self.tmp), run_check(ROOT))
        edit_json(self.tmp, SDF_REQUEST, lambda d: d["constraints"]["clocks"][0]
                  .update(period_ns=20))
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(SDF_REQUEST in e and "DR-0008" in e
                            and "20" in e for e in errors), errors)
        self.assertTrue(any(SDF_REPORT in e and "10" in e and "20" in e
                            for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_scalar_clock_cannot_be_combined_with_a_clock_list(self):
        for period in (10, 20):
            with self.subTest(period=period):
                edit_json(self.tmp, SDF_REQUEST, lambda d: d["constraints"].update(
                    clocks=[{"port": "clk", "period_ns": period}]))
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(SDF_REQUEST in e and "constraints.clocks" in e
                                    and "clock_port" in e for e in errors), errors)
                self.assertEqual((rows[-1]["setup"], rows[-1]["hold"]),
                                 ("MISSING", "MISSING"))
                self.assertNotIn("ok     spef/sdf run:", out)
                self.assertIn("ok     standalone run: 5/5 corners", out)

    def test_clock_list_must_be_supported_by_the_pin_and_name_one_clock(self):
        clock = {"port": "clk", "period_ns": 10}
        for request, clocks in ((REQUEST, [clock]), (SDF_REQUEST, []),
                                (SDF_REQUEST, [clock, clock]),
                                (SDF_REQUEST, [dict(clock, edge="fall")]),
                                (SDF_REQUEST, [False])):
            with self.subTest(request=request, clocks=clocks):
                shutil.copyfile(ROOT / request, self.tmp / request)

                def replace(doc):
                    c = doc["constraints"]
                    del c["clock_port"], c["clock_period_ns"]
                    c["clocks"] = clocks

                edit_json(self.tmp, request, replace)
                errors, _, _ = run_check(self.tmp)
                self.assertTrue(any(request in e and "constraints.clocks" in e
                                    for e in errors), errors)

    def test_clock_groups_cannot_add_domains_to_the_single_clock(self):
        groups = [["clk"], ["other_clk"]]
        edit_json(self.tmp, SDF_REQUEST, lambda d: d["constraints"].update(clock_groups=groups))
        edit_json(self.tmp, SDF_REPORT, lambda d: d["clock_targets"].update(clock_groups=groups))
        errors, _, out = run_check(self.tmp)
        for rel in (SDF_REQUEST, SDF_REPORT):
            self.assertTrue(any(rel in e and "clock_groups" in e for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_malformed_report_clock_target_cannot_use_the_request_fallback(self):
        edit_json(self.tmp, SDF_REPORT, lambda d: d.update(clock_targets={}))
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(SDF_REPORT in e and "clock target" in e for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_agreeing_records_must_use_the_dr0008_clock_port(self):
        def change_target(doc):
            doc["clock_targets"]["clocks"][0]["port"] = "din[0]"

        for request in (REQUEST, SDF_REQUEST):
            edit_json(self.tmp, request, lambda d: d["constraints"].update(
                clock_port="din[0]"))
        edit_json(self.tmp, SDF_REPORT, change_target)
        errors, _, out = run_check(self.tmp)
        for request in (REQUEST, SDF_REQUEST):
            self.assertTrue(any(
                e.startswith(f"{request}:") and "constraints.clock_port" in e
                and "din[0]" in e and "DR-0008" in e and "'clk'" in e
                for e in errors), errors)
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_clock_omitted_by_a_report_comes_from_its_request(self):
        # The layout-pin standalone report records no `clock_targets`; the
        # request is the source of the clock assumption, shown as such.
        errors, rows, _ = run_check(self.tmp)
        self.assertEqual(errors, [])
        self.assertNotIn("clock_targets", json.loads(
            (self.tmp / REPORT).read_text()))
        self.assertEqual(rows[0]["clock"],
                         "clk 10.0 ns (request), ideal clock")
        self.assertNotIn("(request)", rows[5]["clock"])

    def test_each_report_must_record_ideal_clock_mode(self):
        for mode in (None, "propagated", "unknown"):
            with self.subTest(mode=mode):
                def change_mode(doc):
                    if mode is None:
                        doc.pop("clock_mode")
                    else:
                        doc["clock_mode"] = mode

                for rel in (REPORT, SDF_REPORT):
                    edit_json(self.tmp, rel, change_mode)
                errors, _, out = run_check(self.tmp)
                for rel in (REPORT, SDF_REPORT):
                    self.assertTrue(any(rel in e and "clock_mode" in e
                                        for e in errors), errors)
                self.assertNotIn("None clock", out)
                self.assertNotIn("ok     standalone run:", out)
                self.assertNotIn("ok     spef/sdf run:", out)

    def test_null_request_flags_match_the_pinned_defaults(self):
        for request in (REQUEST, SDF_REQUEST):
            edit_json(self.tmp, request, lambda d: d["constraints"].update(
                propagated_clock=None))
        edit_json(self.tmp, REQUEST, lambda d: d.update(sdf=None))
        self.assertEqual(run_check(self.tmp), run_check(ROOT))

    def test_null_supplemental_sdf_withholds_export_credit(self):
        edit_json(self.tmp, SDF_REQUEST, lambda d: d.update(sdf=None))
        errors, rows, out = run_check(self.tmp)
        self.assertTrue(any(SDF_REQUEST in e and "sdf: true" in e for e in errors))
        self.assertEqual((rows[-1]["setup"], rows[-1]["hold"]), ("MISSING", "MISSING"))
        self.assertIn("ok     standalone run: 5/5", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_numeric_zero_is_invalid_for_optional_booleans(self):
        edit_json(self.tmp, REQUEST, lambda d: d.update(sdf=0))
        edit_json(self.tmp, SDF_REQUEST, lambda d: d["constraints"].update(
            propagated_clock=0))
        errors, rows, _ = run_check(self.tmp)
        self.assertTrue(any(REQUEST in e and "SDF export" in e for e in errors), errors)
        self.assertTrue(any(SDF_REQUEST in e and "propagated_clock" in e for e in errors),
                        errors)
        self.assertTrue(all(r["setup"] == r["hold"] == "MISSING" for r in rows))

    def test_ideal_report_cannot_hide_propagated_clock_requests(self):
        for rel in (REQUEST, SDF_REQUEST):
            edit_json(self.tmp, rel, lambda d: d["constraints"].update(
                propagated_clock=True))
        errors, _, out = run_check(self.tmp)
        for rel in (REQUEST, SDF_REQUEST):
            self.assertTrue(any(rel in e and "propagated_clock" in e
                                for e in errors), errors)
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_corner_propagation_evidence_invalidates_only_that_corner(self):
        for report, run in ((REPORT, "standalone"), (SDF_REPORT, "spef/sdf")):
            for sinks in (["_46_/CLK"], []):
                with self.subTest(report=report, sinks=sinks):
                    evidence = {"clock_sinks": len(sinks), "clock_sinks_sample": sinks,
                                "max_network_latency_ns": 0.34 if sinks else None}
                    edit_json(self.tmp, report, lambda d: corner_of(d, CORNERS[0])
                              .update(clock_propagation=evidence))
                    errors, rows, out = run_check(self.tmp)
                    self.assertTrue(any(report in e and CORNERS[0] in e
                                        and "clock_propagation" in e for e in errors), errors)
                    self.assertEqual([(r["run"], r["corner"]) for r in rows
                                      if (r["setup"], r["hold"]) == ("MISSING", "MISSING")],
                                     [(run, CORNERS[0])])
                    self.assertNotIn("ideal", next(r["clock"] for r in rows
                                     if r["run"] == run and r["corner"] == CORNERS[0]))
                    self.assertNotIn(f"ok     {run} run:", out)
                shutil.copyfile(ROOT / report, self.tmp / report)

    def test_reports_cannot_agree_on_applied_clock_uncertainty(self):
        for report in (REPORT, SDF_REPORT):
            edit_json(self.tmp, report, lambda doc: doc.update(
                clock_uncertainty={"applied": True}))
        errors, _, out = run_check(self.tmp)
        for report in (REPORT, SDF_REPORT):
            self.assertTrue(any(report in e and "clock_uncertainty.applied" in e
                                for e in errors), errors)
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_requests_cannot_add_clock_uncertainty(self):
        for request, uncertainty in (
            (REQUEST, 0.1), (SDF_REQUEST, {"hold_ns": 0.2}),
        ):
            edit_json(self.tmp, request, lambda doc: doc["constraints"].update(
                clock_uncertainty_ns=uncertainty))
        errors, _, out = run_check(self.tmp)
        for request in (REQUEST, SDF_REQUEST):
            self.assertTrue(any(request in e and "constraints.clock_uncertainty_ns"
                                in e for e in errors), errors)
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_run_level_finding_suppresses_the_run_ok_line(self):
        def retime(doc):
            doc["clock_targets"] = {"clocks": [
                {"port": "clk", "period_ns": 8.0}]}

        edit_json(self.tmp, REPORT, retime)
        _, _, out = run_check(self.tmp)
        self.assertNotIn("ok     standalone run", out)
        self.assertIn("ok     spef/sdf run: 1/1 corners", out)

    def test_standalone_interconnect_must_be_zero_wire_rc(self):
        def estimate(doc):
            for entry in doc["corners"]:
                entry["electrical_checks"]["parasitics_source"] = "estimate"
            doc["wire_load_mode"] = "top"

        edit_json(self.tmp, REPORT, estimate)
        errors, rows, _ = run_check(self.tmp)
        self.assertTrue(errors)
        self.assertTrue(all(REPORT in e for e in errors), errors)
        self.assertTrue(any("wire_load_mode" in e for e in errors), errors)
        self.assertTrue(any("'estimate'" in e and "expected 'none'" in e
                            for e in errors), errors)
        self.assertEqual({r["interconnect"] for r in rows[:5]},
                         {"conflicting parasitics evidence"})

    def test_standalone_request_and_report_cannot_both_use_spef(self):
        annotated = json.loads((self.tmp / SDF_REPORT).read_text())
        nominal = annotated["corners"][0]

        def use_spef(doc):
            doc["spef_path"] = annotated["spef_path"]
            for entry in doc["corners"]:
                entry["electrical_checks"]["parasitics_source"] = "spef"
                entry["spef_annotation"] = nominal["spef_annotation"]

        edit_json(self.tmp, REQUEST, lambda d: d.update(spef="dac_digital.spef"))
        edit_json(self.tmp, REPORT, use_spef)
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(REQUEST in e and "zero wire RC" in e
                            for e in errors), errors)
        self.assertNotIn("ok     standalone run:", out)

    def test_nominal_standalone_record_cannot_replace_the_spef_sdf_run(self):
        shutil.copyfile(self.tmp / REQUEST, self.tmp / SDF_REQUEST)
        shutil.copyfile(self.tmp / REPORT, self.tmp / SDF_REPORT)
        edit_json(self.tmp, SDF_REQUEST, lambda d: d["pdk"].update(
            corners=[CORNERS[0]]))
        edit_json(self.tmp, SDF_REPORT, lambda d: d.update(
            corners=[corner_of(d, CORNERS[0])]))
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(SDF_REQUEST in e and "SPEF" in e
                            for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_spef_sdf_run_must_use_the_nominal_corner(self):
        non_nominal = "ss_125C_3v00"

        def change_corner(doc):
            entry = doc["corners"][0]
            entry["corner"] = non_nominal
            entry["deck"]["name"] = f"gf180mcu_fd_sc_mcu7t5v0__{non_nominal}"

        edit_json(self.tmp, SDF_REQUEST, lambda d: d["pdk"].update(
            corners=[non_nominal]))
        edit_json(self.tmp, SDF_REPORT, change_corner)
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(
            SDF_REQUEST in e and non_nominal in e and CORNERS[0] in e
            for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_spef_sdf_run_must_request_and_record_sdf_export(self):
        edit_json(self.tmp, SDF_REQUEST, lambda d: d.update(sdf=False))
        edit_json(self.tmp, SDF_REPORT, lambda d: d["corners"][0].update(
            sdf=None))
        errors, _, out = run_check(self.tmp)
        for rel in (SDF_REQUEST, SDF_REPORT):
            self.assertTrue(any(rel in e and "SDF export" in e
                                for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_supplemental_artifacts_require_the_reported_repo_identity(self):
        directory = "verification/sta/.klt/sta/"
        for artifact, key, value in (
            ("spef_path", "scope", "external"), ("sdf", "scope", "external"),
            ("sdf", "path", directory + "unrelated.tt_025C_3v30.sdf"),
            ("sdf", "path", directory + "dac_digital.ss_125C_3v00.sdf"),
            ("sdf", "path", RETAINED_SDF),
        ):
            with self.subTest(artifact=artifact, key=key, value=value):
                def change_identity(doc):
                    owner = doc if artifact == "spef_path" else corner_of(doc, CORNERS[0])
                    owner[artifact][key] = value

                shutil.copyfile(ROOT / SDF_REPORT, self.tmp / SDF_REPORT)
                edit_json(self.tmp, SDF_REPORT, change_identity)
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(SDF_REPORT in e and f"{artifact}.{key}" in e
                                    and value in e for e in errors), errors)
                row = next(r for r in rows if r["run"] == "spef/sdf")
                self.assertEqual((row["setup"], row["hold"]), ("MISSING", "MISSING"))
                self.assertNotIn("ok     spef/sdf run:", out)
                self.assertIn("ok     standalone run:", out)

    def test_corner_interconnect_sweep_conflicts_with_fixed_requests(self):
        other = "verification/sta/other.spef"
        path = {"path": other, "scope": "repo"}
        for report, run, corner in ((SDF_REPORT, "spef/sdf", CORNERS[0]),
                                    (REPORT, "standalone", "ss_125C_3v00")):
            for fields in ({"spef_path": path, "interconnect_corner": "max"},
                           {"spef_path": path}, {"interconnect_corner": "min"}):
                with self.subTest(run=run, fields=fields):
                    shutil.copyfile(ROOT / report, self.tmp / report)
                    edit_json(self.tmp, report, lambda d: corner_of(d, corner).update(fields))
                    errors, rows, out = run_check(self.tmp)
                    self.assertEqual(len(errors), 1, errors)
                    self.assertIn(corner, errors[0])
                    self.assertIn(cov.SPEF if run == "spef/sdf" else "no SPEF", errors[0])
                    if "spef_path" in fields:
                        self.assertIn(other, errors[0])
                    row = next(r for r in rows if r["run"] == run and r["corner"] == corner)
                    self.assertEqual((row["setup"], row["hold"]), ("MISSING", "MISSING"))
                    self.assertNotIn("182/182", row["interconnect"])
                    self.assertNotIn(f"ok     {run} run:", out)
            shutil.copyfile(ROOT / report, self.tmp / report)

    def test_report_sdf_digest_must_match_retained_export(self):
        def use_def_digest(doc):
            doc["corners"][0]["sdf"]["content_hash"] = (
                doc["provenance"]["input"]["content_hash"])

        edit_json(self.tmp, SDF_REPORT, use_def_digest)
        errors, rows, out = run_check(self.tmp)
        self.assertTrue(any(SDF_REPORT in e and CORNERS[0] in e
                            and "sdf.content_hash" in e and RETAINED_SDF in e
                            for e in errors), errors)
        row = next(r for r in rows if r["run"] == "spef/sdf")
        self.assertEqual((row["setup"], row["hold"]), ("MISSING", "MISSING"))
        self.assertIn("ok     standalone run: 5/5 corners", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_substituted_retained_sdf_fails(self):
        (self.tmp / RETAINED_SDF).write_text("(DELAYFILE)\n")
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(RETAINED_SDF in e and "sdf.content_hash" in e
                            for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_functional_request_must_select_retained_sdf(self):
        edit_json(self.tmp, ASBUILT_REQUEST, lambda doc: doc["options"]["sdf"]
                  .update(file="another.sdf"))
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(ASBUILT_REQUEST in e and "options.sdf.file" in e
                            and RETAINED_SDF in e for e in errors), errors)
        self.assertIn("ok     standalone run: 5/5 corners", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_spef_annotation_must_cover_design_nets(self):
        edit_json(self.tmp, SDF_REPORT, lambda d: d["corners"][0][
            "spef_annotation"].update(design_nets_annotated=0,
                                      design_nets_total=0))
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(SDF_REPORT in e and "SPEF annotation" in e
                            for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_spef_annotation_must_agree_on_matched_net_names(self):
        for matched, total in ((0, 182), (183, 183), (182, 181),
                               (True, 182), (182, "182"), (182, None)):
            with self.subTest(matched=matched, total=total):
                edit_json(self.tmp, SDF_REPORT, lambda d: d["corners"][0][
                    "spef_annotation"].update(nets_annotated=matched, nets_total=total))
                errors, rows, out = run_check(self.tmp)
                field = "nets_annotated" if matched != 182 else "nets_total"
                self.assertTrue(any(SDF_REPORT in e and CORNERS[0] in e
                                    and field in e and "expected 182" in e for e in errors), errors)
                self.assertEqual((rows[-1]["setup"], rows[-1]["hold"]),
                                 ("MISSING", "MISSING"))
                self.assertNotIn("182/182 nets", out)
                self.assertNotIn("ok     spef/sdf run:", out)
                self.assertIn("ok     standalone run: 5/5 corners", out)

    def test_spef_report_cannot_shrink_the_measured_net_counts(self):
        edit_json(self.tmp, SDF_REPORT, lambda d: d["corners"][0]["spef_annotation"]
                  .update(nets_total=1, nets_annotated=1, design_nets_total=1,
                          design_nets_annotated=1))
        errors, rows, out = run_check(self.tmp)
        self.assertTrue(any(CORNERS[0] in e and "spef_annotation.nets_total" in e
                            and "expected 182" in e and "*D_NET" in e for e in errors), errors)
        self.assertEqual((rows[-1]["setup"], rows[-1]["hold"]), ("MISSING", "MISSING"))
        self.assertNotIn("1/1 nets", out)
        self.assertNotIn("ok     spef/sdf run:", out)
        self.assertIn("ok     standalone run: 5/5 corners", out)

    def test_spef_can_have_more_net_names_than_the_design(self):
        spef = (self.tmp / cov.SPEF).read_text()
        spef += "\n*D_NET extra 0.001\n*CAP\n1 extra:1 0.001\n*END\n"
        replace_spef(self.tmp, spef)
        edit_json(self.tmp, SDF_REPORT, lambda d: d["corners"][0][
            "spef_annotation"].update(nets_total=183))
        errors, _, out = run_check(self.tmp)
        self.assertEqual(errors, [])
        self.assertIn("ok     spef/sdf run: 1/1 corners", out)
        self.assertIn("182/182 nets", out)

    def test_spef_counts_distinguish_mapped_names_from_missing_design_nets(self):
        # The number of *D_NET records stays the same in both cases.
        original = (self.tmp / cov.SPEF).read_text()
        mapped = original.replace("*PORTS", "*NAME_MAP\n*1 VDD\n\n*PORTS")
        mapped = mapped.replace("*D_NET VDD ", "*D_NET *1 ")
        replace_spef(self.tmp, mapped)
        self.assertEqual(run_check(self.tmp)[0], [])

        replace_spef(self.tmp, mapped.replace("*1 VDD\n", "*1 extra\n"))
        errors, rows, out = run_check(self.tmp)
        self.assertTrue(any("spef_annotation.nets_annotated" in e and "expected 181" in e
                            for e in errors), errors)
        self.assertEqual((rows[-1]["setup"], rows[-1]["hold"]), ("MISSING", "MISSING"))
        self.assertNotIn("182/182 nets", out)

    def test_spef_completeness_requires_consistent_annotation_evidence(self):
        for field, value in (("reader_warning_count", 1), ("delay_changed", False),
                             ("reader_warning_count", False), ("delay_changed", 1),
                             ("unannotated_driver_count", 8),
                             ("floating_driver_count", None),
                             ("reader_warning_sample", ["net not found"]),
                             ("annotation_warning", "read_spef discarded annotation")):
            with self.subTest(field=field):
                shutil.copyfile(ROOT / SDF_REPORT, self.tmp / SDF_REPORT)
                edit_json(self.tmp, SDF_REPORT, lambda d: d["corners"][0]
                          ["spef_annotation"].update({field: value}))
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(SDF_REPORT in e and CORNERS[0] in e
                                    and field in e for e in errors), errors)
                self.assertEqual((rows[-1]["setup"], rows[-1]["hold"]),
                                 ("MISSING", "MISSING"))
                self.assertIn("incomplete annotation", rows[-1]["interconnect"])
                self.assertNotIn("ok     spef/sdf run:", out)
                self.assertIn("ok     standalone run: 5/5 corners", out)

    def test_unknown_delay_fingerprint_and_partial_drivers_allow_coverage(self):
        edit_json(self.tmp, SDF_REPORT, lambda d: d["corners"][0]["spef_annotation"]
                  .update(delay_changed=None, partially_unannotated_driver_count=1))
        errors, _, out = run_check(self.tmp)
        self.assertEqual(errors, [])
        self.assertIn("ok     spef/sdf run: 1/1 corners", out)

    def test_spef_sdf_interconnect_must_match_its_request(self):
        def drop_spef(doc):
            doc["spef_path"] = None
            corner = doc["corners"][0]
            corner["electrical_checks"]["parasitics_source"] = "none"

        edit_json(self.tmp, SDF_REPORT, drop_spef)
        errors, _, _ = run_check(self.tmp)
        self.assertTrue(errors)
        self.assertTrue(all(SDF_REPORT in e for e in errors), errors)
        self.assertTrue(any("dac_digital.spef" in e for e in errors), errors)

    def test_missing_spef_file_fails(self):
        (self.tmp / "verification/sta/dac_digital.spef").unlink()
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("verification/sta/dac_digital.spef", errors[0])
        self.assertIn("missing", errors[0])

    def test_substituted_spef_fails_against_the_documented_digest(self):
        (self.tmp / cov.SPEF).write_bytes(b"")
        errors, _, out = run_check(self.tmp)
        empty_digest = hashlib.sha256(b"").hexdigest()
        self.assertTrue(any(
            e.startswith(f"{cov.SPEF}:") and empty_digest in e and STA_README in e
            for e in errors), errors)
        self.assertIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_missing_documented_spef_digest_fails(self):
        path = self.tmp / STA_README
        spef_digest = hashlib.sha256((self.tmp / cov.SPEF).read_bytes()).hexdigest()
        path.write_text(path.read_text().replace(spef_digest, "unrecorded"))
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(
            e.startswith(f"{STA_README}:") and "dac_digital.spef" in e
            and "sha256" in e for e in errors), errors)
        self.assertIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_spef_path_must_be_relative_to_the_request(self):
        absolute = str(ROOT / "verification/sta/dac_digital.spef")
        edit_json(self.tmp, SDF_REQUEST, lambda d: d.update(spef=absolute))
        edit_json(self.tmp, SDF_REPORT, lambda d: d["spef_path"].update(
            path=absolute))
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(SDF_REQUEST in e and "inside the tree" in e
                            for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_runs_must_share_the_engine_and_the_budget(self):
        def reversion(doc):
            doc["engine_version"] = "25Q1-0000-g000000000"

        def retime(doc):
            doc["constraints"]["input_delay_ns"] = 2.5

        edit_json(self.tmp, SDF_REPORT, reversion)
        edit_json(self.tmp, SDF_REQUEST, retime)
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 3, errors)
        self.assertTrue(any(
            SDF_REPORT in e and "25Q1-0000-g000000000" in e
            and "26Q3-1510-g6cb3f2b704" in e for e in errors), errors)
        self.assertTrue(any(
            SDF_REQUEST in e and "effective input delay bounds differ" in e
            and "standalone request" in e and "din[9]" in e for e in errors), errors)
        self.assertTrue(any(
            SDF_REQUEST in e and "but DR-0008 sets it to 3.0" in e
            for e in errors), errors)

    def test_deck_must_be_the_corner_library(self):
        def swap_deck(doc):
            corner_of(doc, "ss_125C_3v00")["deck"]["name"] = (
                "gf180mcu_fd_sc_mcu7t5v0__ss_n40C_3v00")

        edit_json(self.tmp, REPORT, swap_deck)
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("'ss_125C_3v00'", errors[0])
        self.assertIn("gf180mcu_fd_sc_mcu7t5v0__ss_125C_3v00", errors[0])
        self.assertIn("gf180mcu_fd_sc_mcu7t5v0__ss_n40C_3v00", errors[0])

    def test_nominal_corner_deck_digest_must_agree_across_runs(self):
        standalone = json.loads((self.tmp / REPORT).read_text())
        slow_digest = corner_of(standalone, "ss_125C_3v00")["deck"]["content_hash"]
        nominal_digest = corner_of(standalone, CORNERS[0])["deck"]["content_hash"]
        edit_json(self.tmp, SDF_REPORT, lambda d: corner_of(
            d, CORNERS[0])["deck"].update(content_hash=slow_digest))
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(
            REPORT in e and SDF_REPORT in e and CORNERS[0] in e
            and "deck.content_hash" in e and slow_digest in e and nominal_digest in e
            for e in errors), errors)
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_nominal_corner_decks_must_record_a_digest(self):
        for report in (REPORT, SDF_REPORT):
            edit_json(self.tmp, report, lambda d: corner_of(
                d, CORNERS[0])["deck"].pop("content_hash"))
        errors, _, out = run_check(self.tmp)
        for report in (REPORT, SDF_REPORT):
            self.assertTrue(any(
                e.startswith(f"{report}:") and CORNERS[0] in e
                and "deck.content_hash" in e for e in errors), errors)
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_spef_sdf_request_must_stay_single_corner(self):
        edit_json(self.tmp, SDF_REQUEST, lambda d: d["pdk"].__setitem__(
            "corners", list(CORNERS)))
        errors, _, _ = run_check(self.tmp)
        self.assertTrue(any(
            SDF_REQUEST in e and "single-corner" in e for e in errors), errors)

    def test_dr_without_a_corner_table_fails_loudly(self):
        path = self.tmp / DR
        path.write_text("\n".join(
            line for line in path.read_text().splitlines()
            if not line.startswith("| corner |")))
        errors, rows, out = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(DR, errors[0])
        self.assertIn("no `| corner | ...` table", errors[0])
        self.assertEqual([(r["setup"], r["hold"]) for r in rows],
                         [("UNVERIFIED", "UNVERIFIED")] * 6)
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_dr_without_budget_rows_fails_loudly(self):
        path = self.tmp / DR
        lines = path.read_text().splitlines(keepends=True)
        for label, field in (("clock period", "clock_period_ns"),
                             ("input arrival window", "input_delay_ns"),
                             ("required output time", "output_delay_ns")):
            with self.subTest(field=field):
                path.write_text("".join(line for line in lines
                                        if not line.startswith(f"| {label}")))
                errors, rows, out = run_check(self.tmp)
                self.assertEqual(errors, [
                    f"{DR}: cannot read the decision table rows for `{field}`"])
                self.assertEqual([(r["setup"], r["hold"]) for r in rows],
                                 [("UNVERIFIED", "UNVERIFIED")] * 6)
                self.assertNotIn("ok     standalone run:", out)
                self.assertNotIn("ok     spef/sdf run:", out)

    def test_dr_table_corner_outside_the_3v3_family_fails(self):
        path = self.tmp / DR
        path.write_text(path.read_text().replace(
            "| `ff_125C_3v60` |", "| `ss_125C_1v62` |"))
        errors, _, _ = run_check(self.tmp)
        self.assertTrue(any(
            DR in e and "'ss_125C_1v62'" in e and "3.3 V" in e
            for e in errors), errors)

    def test_requests_are_checked_against_the_active_clock_row(self):
        path = self.tmp / DR
        original = path.read_text()
        clock = next(line for line in original.splitlines() if line.startswith("| clock period"))
        updated = original.replace(clock, clock.replace("10.0 ns", "12.0 ns"))
        for example in (f"<!--\n{clock}\n-->", clock, f"```markdown\n{clock}\n```"):
            with self.subTest(example=example):
                path.write_text(updated.replace("| Field |", f"{example}\n\n| Field |", 1))
                errors, rows, out = run_check(self.tmp)
                for request in (REQUEST, SDF_REQUEST):
                    self.assertTrue(any(request + ":" in e and "clock_period_ns" in e
                                        and "12.0" in e for e in errors), errors)
                self.assertEqual([(r["setup"], r["hold"]) for r in rows],
                                 [("MISSING", "MISSING")] * 6)
                self.assertNotIn("corners with setup and hold coverage", out)

    def test_duplicate_budget_declarations_withhold_coverage(self):
        path = self.tmp / DR
        original = path.read_text()
        for label, field in (("clock period", "clock_period_ns"),
                             ("input arrival window", "input_delay_ns"),
                             ("required output time", "output_delay_ns")):
            with self.subTest(field=field):
                row = next(line for line in original.splitlines() if line.startswith(f"| {label}"))
                old_value = "10.0 ns" if label == "clock period" else "3.0 ns"
                path.write_text(original.replace(row, row + "\n" + row.replace(old_value, "12.0 ns")))
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(DR in e and "duplicate" in e and field in e for e in errors),
                                errors)
                self.assertEqual([(r["setup"], r["hold"]) for r in rows],
                                 [("UNVERIFIED", "UNVERIFIED")] * 6)
                self.assertNotIn("corners with setup and hold coverage", out)

    def test_only_one_visible_corner_table_in_the_decision_can_declare_coverage(self):
        path = self.tmp / DR
        original = path.read_text()
        table = "| corner |" + original.split("| corner |", 1)[1].split("\n\n", 1)[0]
        for replacement, elsewhere, diagnostic in (
            (f"<!--\n{table}\n-->", "", "no"),
            (f"~~~markdown\n{table}\n~~~", "", "no"),
            ("", table, "no"),
            (f"{table}\n\n{table}", "", "multiple"),
        ):
            with self.subTest(replacement=replacement, elsewhere=elsewhere):
                path.write_text(original.replace(table, replacement) + "\n" + elsewhere)
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(DR in e and f"{diagnostic} `| corner |" in e
                                    for e in errors), errors)
                self.assertEqual([(r["setup"], r["hold"]) for r in rows],
                                 [("UNVERIFIED", "UNVERIFIED")] * 6)
                self.assertNotIn("corners with setup and hold coverage", out)


ASBUILT_HEX = (
    "bb51f8880448be28aebd37eece82494295dcaf61ea231ba3012f6db8bb1ffa4b")


class EvidenceIdentity(ScratchTree):
    def test_reused_engine_invocation_invalidates_both_corners(self):
        def copy_measurement(doc):
            nominal = corner_of(doc, CORNERS[0])
            slow = corner_of(doc, CORNERS[2])
            slow.update(nominal, corner=slow["corner"], deck=slow["deck"])

        edit_json(self.tmp, REPORT, copy_measurement)
        errors, rows, out = run_check(self.tmp)
        self.assertTrue(any("invocation_id" in e and CORNERS[0] in e
                            and CORNERS[2] in e for e in errors), errors)
        for row in rows:
            reused = (row["run"] == "standalone" and
                      row["corner"] in (CORNERS[0], CORNERS[2]))
            wanted = "MISSING" if reused else "ok"
            self.assertEqual((row["setup"], row["hold"]), (wanted, wanted))
        self.assertNotIn("ok     standalone run:", out)
        self.assertIn("ok     spef/sdf run: 1/1", out)

    def test_supplemental_nominal_needs_a_separate_invocation(self):
        nominal = corner_of(json.loads((self.tmp / REPORT).read_text()), CORNERS[0])
        invocation = nominal["engine_log"]["invocation_id"]
        edit_json(self.tmp, SDF_REPORT, lambda d: d["corners"][0]["engine_log"]
                  .update(invocation_id=invocation))
        errors, _, out = run_check(self.tmp)
        self.assertTrue(any(invocation in e and REPORT in e and SDF_REPORT in e
                            for e in errors), errors)
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_engine_log_requires_an_invocation_and_the_corner_script(self):
        for field, value in (("invocation_id", None), ("invocation_id", " "),
                             ("script_name", "sta_dac_digital__tt_025C_3v30.tcl"),
                             ("metadata_path", {"path": "other/invocation.json"}),
                             ("script_path", {"path": "nominal.tcl"})):
            with self.subTest(field=field, value=value):
                shutil.copyfile(ROOT / REPORT, self.tmp / REPORT)
                edit_json(self.tmp, REPORT, lambda d: corner_of(d, CORNERS[2])
                          ["engine_log"].update({field: value}))
                errors, rows, _ = run_check(self.tmp)
                self.assertTrue(any(field in e and CORNERS[2] in e for e in errors), errors)
                row = next(r for r in rows if r["corner"] == CORNERS[2])
                self.assertEqual((row["setup"], row["hold"]), ("MISSING", "MISSING"))

    def test_one_deck_digest_under_two_corners_fails(self):
        nominal = json.loads((self.tmp / REPORT).read_text())
        digest = corner_of(nominal, "tt_025C_3v30")["deck"]["content_hash"]
        edit_json(self.tmp, REPORT, lambda d: corner_of(
            d, "ss_125C_3v00")["deck"].update(content_hash=digest))
        errors, rows, out = run_check(self.tmp)
        self.assertEqual(errors, [
            f"{REPORT}: standalone run corner 'ss_125C_3v00': "
            f"`deck.content_hash` {digest} identifies the 'tt_025C_3v30' deck "
            f"in {PNR_REPORT}",
            f"`deck.content_hash` {digest} is attributed to distinct corners "
            f"'tt_025C_3v30' ({REPORT}), 'ss_125C_3v00' ({REPORT}); "
            "each corner needs its own library deck",
        ])
        # The standalone run recorded the shared nominal corner first, so
        # only its rows carry the conflict.
        expected = [("standalone", "tt_025C_3v30", "CONFLICT", "CONFLICT"),
                    ("standalone", "ss_n40C_3v00", "ok", "ok"),
                    ("standalone", "ss_125C_3v00", "CONFLICT", "CONFLICT"),
                    ("standalone", "ff_125C_3v60", "ok", "ok"),
                    ("standalone", "ff_n40C_3v60", "ok", "ok"),
                    ("spef/sdf", "tt_025C_3v30", "ok", "ok")]
        self.assertEqual([(r["run"], r["corner"], r["setup"], r["hold"])
                          for r in rows], expected)
        self.assertNotIn("ok     standalone run:", out)
        self.assertIn("ok     spef/sdf run: 1/1", out)

    def test_engine_log_withheld_paths_and_repo_scope(self):
        corner = CORNERS[2]
        log = corner_of(json.loads((self.tmp / REPORT).read_text()), corner)["engine_log"]
        path = log["script_path"]["path"]
        for scope, location, valid in (("external", None, True), ("absent", None, True),
                                       ("external", path, False), ("repo", None, False),
                                       ("repo", "../" + path, False)):
            with self.subTest(scope=scope, path=location):
                edit_json(self.tmp, REPORT, lambda d: corner_of(d, corner)["engine_log"]
                          .update(script_path={"scope": scope, "path": location}))
                errors, rows, _ = run_check(self.tmp)
                row = next(r for r in rows if r["corner"] == corner)
                if valid:
                    self.assertEqual(errors, [])
                    self.assertEqual((row["setup"], row["hold"]), ("ok", "ok"))
                else:
                    self.assertTrue(any("script_path" in e and corner in e for e in errors), errors)
                    self.assertEqual((row["setup"], row["hold"]), ("MISSING", "MISSING"))

    def test_agreeing_sta_decks_must_match_the_routed_nominal_digest(self):
        standalone = json.loads((self.tmp / REPORT).read_text())
        nominal, slow = CORNERS[0], CORNERS[2]
        nominal_hash, slow_hash = (corner_of(standalone, c)["deck"]["content_hash"]
                                   for c in (nominal, slow))
        for report in (REPORT, SDF_REPORT):
            edit_json(self.tmp, report, lambda d: corner_of(d, nominal)["deck"]
                      .update(content_hash=slow_hash))
        edit_json(self.tmp, REPORT, lambda d: corner_of(d, slow)["deck"]
                  .update(content_hash=nominal_hash))
        errors, rows, out = run_check(self.tmp)
        for report in (REPORT, SDF_REPORT):
            self.assertTrue(any(report in e and cov.PNR_REPORT in e and nominal in e
                                and nominal_hash in e and slow_hash in e for e in errors), errors)
        for row in rows:
            expected = "MISSING" if row["corner"] in (nominal, slow) else "ok"
            self.assertEqual((row["setup"], row["hold"]), (expected, expected))
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_routed_nominal_deck_name_is_required_in_both_runs(self):
        edit_json(self.tmp, cov.PNR_REPORT, lambda d: d["provenance"]["deck"]
                  .update(name="another_lib__tt_025C_3v30"))
        errors, rows, _ = run_check(self.tmp)
        for report in (REPORT, SDF_REPORT):
            self.assertTrue(any(report in e and cov.PNR_REPORT in e and "deck.name" in e
                                and "another_lib" in e for e in errors), errors)
        for row in rows:
            if row["corner"] == CORNERS[0]:
                self.assertEqual((row["setup"], row["hold"]), ("MISSING", "MISSING"))

    def test_nominal_digest_shared_across_runs_is_allowed(self):
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(errors, [])

    def test_recorded_skew_is_not_an_ideal_clock(self):
        for rel, corner, ok_line in (
                (REPORT, "ss_125C_3v00", "ok     standalone run:"),
                (SDF_REPORT, "tt_025C_3v30", "ok     spef/sdf run:")):
            with self.subTest(report=rel):
                scratch = Path(tempfile.mkdtemp(prefix="skew-"))
                self.addCleanup(shutil.rmtree, scratch)
                shutil.copytree(self.tmp, scratch, dirs_exist_ok=True)
                edit_json(scratch, rel, lambda d: corner_of(
                    d, corner).update(clock_skew_ns=1.5))
                errors, _, out = run_check(scratch)
                self.assertTrue(any(
                    rel in e and corner in e and "clock_skew_ns" in e
                    and "1.5" in e for e in errors), errors)
                self.assertNotIn(ok_line, out)

    def test_absent_engine_versions_fail(self):
        for rel in (REPORT, SDF_REPORT):
            edit_json(self.tmp, rel, lambda d: d.pop("engine_version"))
        errors, _, out = run_check(self.tmp)
        for rel in (REPORT, SDF_REPORT):
            self.assertTrue(any(
                rel in e and "engine_version" in e for e in errors), errors)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_agreeing_sta_engines_must_match_the_routed_report(self):
        for field, value in (("engine", "other"),
                             ("engine_version", "26Q3-771-g7cfb2105c9")):
            with self.subTest(field=field):
                for rel in (REPORT, SDF_REPORT):
                    shutil.copyfile(ROOT / rel, self.tmp / rel)
                    edit_json(self.tmp, rel, lambda d: d.update({field: value}))
                errors, rows, out = run_check(self.tmp)
                for rel in (REPORT, SDF_REPORT):
                    self.assertTrue(any(
                        rel in e and PNR_REPORT in e and field in e and value in e
                        for e in errors), errors)
                self.assertTrue(all(r["setup"] == r["hold"] == "MISSING" for r in rows))
                self.assertNotIn("ok     standalone run:", out)
                self.assertNotIn("ok     spef/sdf run:", out)


class RenderedEvidence(ScratchTree):
    """A failed binding or unreadable input is visible in the table rows."""

    def test_deck_conflict_marks_the_affected_rows_only(self):
        digest = corner_of(json.loads((self.tmp / REPORT).read_text()),
                           "ss_125C_3v00")["deck"]["content_hash"]
        edit_json(self.tmp, REPORT, lambda d: corner_of(
            d, "ff_125C_3v60")["deck"].update(content_hash=digest))
        errors, rows, out = run_check(self.tmp)
        self.assertTrue(errors)
        bad = {r["corner"] for r in rows
               if r["run"] == "standalone" and r["setup"] == "CONFLICT"}
        self.assertEqual(bad, {"ss_125C_3v00", "ff_125C_3v60"})
        others = [r for r in rows if r["corner"] not in bad]
        self.assertTrue(all((r["setup"], r["hold"]) == ("ok", "ok")
                            for r in others))
        self.assertIn("ok     spef/sdf run: 1/1", out)

    def test_failed_netlist_binding_is_visible_in_every_row(self):
        (self.tmp / cov.ASBUILT_V).write_text(SUBSTITUTED_NETLIST)
        errors, rows, _ = run_check(self.tmp)
        self.assertTrue(errors)
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(r["setup"] == r["hold"] == "UNBOUND" for r in rows),
                        rows)

    def test_unreadable_inputs_keep_the_expected_rows(self):
        for rel, run, count in ((REQUEST, "standalone", 5),
                                (REPORT, "standalone", 5),
                                (SDF_REQUEST, "spef/sdf", 1),
                                (SDF_REPORT, "spef/sdf", 1)):
            with self.subTest(missing=rel):
                (self.tmp / rel).rename(self.tmp / (rel + ".gone"))
                errors, rows, _ = run_check(self.tmp)
                (self.tmp / (rel + ".gone")).rename(self.tmp / rel)
                self.assertTrue(any(rel in e for e in errors), errors)
                mine = [r for r in rows if r["run"] == run]
                self.assertEqual(len(mine), count)
                self.assertTrue(all(r["setup"] == r["hold"] == "MISSING"
                                    for r in mine))

    def test_supplemental_toplevel_mismatch_withholds_only_that_run(self):
        for rel in (SDF_REQUEST, SDF_REPORT):
            edit_json(self.tmp, rel, lambda d: d.update(hdl_toplevel="other_decoder"))
        errors, rows, out = run_check(self.tmp)
        self.assertTrue(any("other_decoder" in e for e in errors), errors)
        self.assertTrue(all(r["setup"] == r["hold"] == "UNBOUND"
                            for r in rows if r["run"] == "spef/sdf"))
        self.assertTrue(all(r["setup"] == r["hold"] == "ok"
                            for r in rows if r["run"] == "standalone"))
        self.assertIn("ok     standalone run: 5/5", out)
        self.assertNotIn("ok     spef/sdf run", out)

    def test_standalone_toplevel_mismatch_preserves_supplemental_row(self):
        for rel in (REQUEST, REPORT):
            edit_json(self.tmp, rel, lambda d: d.update(hdl_toplevel="other_decoder"))
        errors, rows, out = run_check(self.tmp)
        self.assertTrue(errors)
        self.assertTrue(all(r["setup"] == r["hold"] == "UNBOUND"
                            for r in rows if r["run"] == "standalone"))
        self.assertTrue(all(r["setup"] == r["hold"] == "ok"
                            for r in rows if r["run"] == "spef/sdf"))
        self.assertIn("ok     spef/sdf run: 1/1", out)

    def test_missing_run_input_preserves_the_other_run(self):
        for rel, other, summary in (
                (REQUEST, "spef/sdf", "ok     spef/sdf run: 1/1"),
                (REPORT, "spef/sdf", "ok     spef/sdf run: 1/1"),
                (SDF_REQUEST, "standalone", "ok     standalone run: 5/5"),
                (SDF_REPORT, "standalone", "ok     standalone run: 5/5")):
            with self.subTest(missing=rel):
                (self.tmp / rel).rename(self.tmp / (rel + ".gone"))
                errors, rows, out = run_check(self.tmp)
                (self.tmp / (rel + ".gone")).rename(self.tmp / rel)
                self.assertTrue(errors)
                mine = [r for r in rows if r["run"] == other]
                self.assertTrue(mine)
                self.assertTrue(all(r["setup"] == r["hold"] == "ok"
                                    for r in mine), mine)
                self.assertIn(summary, out)

    def test_emptied_supplemental_corner_list_keeps_the_nominal_row(self):
        edit_json(self.tmp, SDF_REPORT, lambda d: d.update(corners=[]))
        errors, rows, _ = run_check(self.tmp)
        self.assertTrue(errors)
        row = next(r for r in rows if r["run"] == "spef/sdf")
        self.assertEqual((row["corner"], row["setup"], row["hold"]),
                         ("tt_025C_3v30", "MISSING", "MISSING"))


class ReadmeDigests(ScratchTree):
    def test_history_cannot_bind_a_substituted_netlist(self):
        (self.tmp / ASBUILT_V).write_text(SUBSTITUTED_NETLIST)
        digest = hashlib.sha256(SUBSTITUTED_NETLIST.encode()).hexdigest()
        declaration = f"`dac_digital.asbuilt.v` (sha256 `{digest}`)"
        path = self.tmp / STA_README
        original = path.read_text()
        for history in (f"## Previous route\n\n{declaration}\n\n## Geometry",
                        f"## Geometry\n\n<!--\n{declaration}\n-->",
                        f"## Geometry\n\n```markdown\n{declaration}\n```"):
            with self.subTest(history=history):
                path.write_text(original.replace("## Geometry", history))
                errors, rows, out = run_check(self.tmp)
                self.assertTrue(any(ASBUILT_V in e and digest in e and ASBUILT_HEX in e
                                    for e in errors), errors)
                self.assertEqual([(r["setup"], r["hold"]) for r in rows],
                                 [("UNBOUND", "UNBOUND")] * 6)
                self.assertNotIn("corners with setup and hold coverage", out)

    def test_history_cannot_bind_a_substituted_spef(self):
        spef = self.tmp / cov.SPEF
        original = spef.read_bytes()
        changed = original.replace(b"502.928900", b"503.928900", 1)
        self.assertNotEqual(original, changed)
        spef.write_bytes(changed)
        digest = hashlib.sha256(changed).hexdigest()
        declaration = f"[`dac_digital.spef`](dac_digital.spef), sha256 `{digest}`"
        path = self.tmp / STA_README
        path.write_text(f"<!-- {declaration} -->\n" + path.read_text())
        errors, rows, out = run_check(self.tmp)
        expected = hashlib.sha256(original).hexdigest()
        self.assertTrue(any(cov.SPEF in e and digest in e and expected in e for e in errors),
                        errors)
        self.assertEqual([(r["setup"], r["hold"]) for r in rows],
                         [("ok", "ok")] * 5 + [("MISSING", "MISSING")])
        self.assertIn("ok     standalone run: 5/5", out)
        self.assertNotIn("ok     spef/sdf run:", out)

    def test_each_artifact_requires_one_section_and_one_digest(self):
        path = self.tmp / STA_README
        original = path.read_text()
        for artifact, section, prefix in (
                (DEF, "Geometry", f"`{DEF}` (sha256"),
                (ASBUILT_V, "Geometry", "`dac_digital.asbuilt.v` (sha256"),
                (cov.SPEF, "Post-route SDF export",
                 "[`dac_digital.spef`](dac_digital.spef), sha256")):
            heading = next(line for line in original.splitlines()
                           if line.startswith("## " + section))
            digest = hashlib.sha256((self.tmp / artifact).read_bytes()).hexdigest()
            declaration = f"{prefix}\n`{digest}`"
            self.assertIn(declaration, original)
            for fault, changed in (
                    ("missing section", original.replace(heading, "## Previous route")),
                    ("duplicate section", original + f"\n{section}\n--------------\n"),
                    ("missing digest", original.replace(declaration, "")
                     + f"\n## Previous route\n\n{declaration}\n"),
                    ("previous route", original.replace(declaration,
                     f"\n\nPrevious route\n--------------\n\n{declaration}")),
                    ("duplicate digest", original.replace(
                        declaration, f"{declaration} and {prefix} `{'0' * 64}`"))):
                with self.subTest(artifact=artifact, fault=fault):
                    path.write_text(changed)
                    errors, rows, _ = run_check(self.tmp)
                    self.assertTrue(any(STA_README in e and section in e for e in errors), errors)
                    expected = ([("ok", "ok")] * 5 + [("MISSING", "MISSING")]
                                if artifact == cov.SPEF else [("UNBOUND", "UNBOUND")] * 6)
                    self.assertEqual([(r["setup"], r["hold"]) for r in rows], expected)


class ImplementationIdentity(ScratchTree):
    def test_corner_selectors_are_mutually_exclusive(self):
        for rel, scalar in ((REQUEST, CORNERS[0]), (SDF_REQUEST, CORNERS[2])):
            edit_json(self.tmp, rel, lambda d: d["pdk"].update(corner=scalar))
        errors, rows, _ = run_check(self.tmp)
        for rel in (REQUEST, SDF_REQUEST):
            self.assertTrue(any(rel in e and "`pdk.corner`" in e and
                                "`pdk.corners`" in e for e in errors), errors)
        self.assertTrue(all(r["setup"] == r["hold"] == "MISSING" for r in rows))

    def test_def_requests_default_to_routed_geometry(self):
        edit_json(self.tmp, REQUEST, lambda d: d.pop("geometry_source"))
        edit_json(self.tmp, SDF_REQUEST, lambda d: d.update(geometry_source=None))
        edit_json(self.tmp, SDF_REQUEST, lambda d: d["pdk"].update(corner=None))
        errors, _, out = run_check(self.tmp)
        self.assertEqual(errors, [])
        self.assertIn("ok     standalone run: 5/5", out)
        self.assertIn("ok     spef/sdf run: 1/1", out)

    def test_def_and_verilog_cannot_both_be_sta_inputs(self):
        edit_json(self.tmp, REQUEST, lambda d: d.update(
            verilog="../../layout/pnr/dac_digital.asbuilt.v"))
        edit_json(self.tmp, SDF_REQUEST, lambda d: d.update(verilog=None))
        edit_json(self.tmp, SDF_REPORT, lambda d: d.update(
            verilog_path={"path": ASBUILT_V, "scope": "repo"}))
        errors, rows, out = run_check(self.tmp)
        for rel in (REQUEST, SDF_REQUEST):
            self.assertTrue(any(rel in e and "`verilog`" in e and "`def`" in e
                                for e in errors), errors)
        self.assertTrue(any(SDF_REPORT in e and "verilog_path" in e
                            for e in errors), errors)
        self.assertTrue(all(r["setup"] == r["hold"] == "MISSING" for r in rows))
        self.assertNotIn("both reports analysed", out)

    def test_digest_must_identify_repo_scoped_layout(self):
        edit_json(self.tmp, REPORT, lambda d: d["def_path"].update(scope="external"))
        edit_json(self.tmp, SDF_REPORT, lambda d: d["provenance"]["input"].update(
            role="netlist"))
        errors, rows, out = run_check(self.tmp)
        self.assertTrue(any(REPORT in e and "def_path.scope" in e for e in errors), errors)
        self.assertTrue(any(SDF_REPORT in e and "provenance.input.role" in e
                            for e in errors), errors)
        self.assertTrue(all(r["setup"] == r["hold"] == "MISSING" for r in rows))
        self.assertNotIn("both reports analysed", out)

    def test_matching_requests_and_decks_must_use_the_routed_library(self):
        other = "gf180mcu_fd_sc_mcu9t5v0"

        def rename_decks(doc):
            for entry in doc["corners"]:
                entry["deck"]["name"] = f"{other}__{entry['corner']}"

        for _, request, report in cov.RUNS:
            edit_json(self.tmp, request, lambda d: d["pdk"].update(cell_library=other))
            edit_json(self.tmp, report, rename_decks)
        errors, rows, out = run_check(self.tmp)
        for rel in (REQUEST, SDF_REQUEST):
            self.assertTrue(any(rel in e and "pdk.cell_library" in e and other in e
                                and "gf180mcu_fd_sc_mcu7t5v0" in e for e in errors), errors)
        self.assertTrue(all(r["setup"] == r["hold"] == "MISSING" for r in rows))
        self.assertNotIn("both reports analysed", out)

    def test_report_pdk_must_identify_the_routed_variant_and_build(self):
        edit_json(self.tmp, REPORT, lambda d: d["provenance"]["pdk"].update(version=None))
        edit_json(self.tmp, SDF_REPORT, lambda d: d["provenance"]["pdk"].update(name="sky130A"))
        errors, rows, _ = run_check(self.tmp)
        for rel, field in ((REPORT, "version"), (SDF_REPORT, "name")):
            self.assertTrue(any(rel in e and f"provenance.pdk.{field}" in e
                                for e in errors), errors)
        self.assertTrue(all(r["setup"] == r["hold"] == "MISSING" for r in rows))

    def test_substituted_asbuilt_netlist_with_same_toplevel_fails(self):
        (self.tmp / ASBUILT_V).write_text(SUBSTITUTED_NETLIST)
        errors, _, out = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)
        self.assertIn(ASBUILT_V, errors[0])
        self.assertIn(STA_README, errors[0])
        got = hashlib.sha256(SUBSTITUTED_NETLIST.encode()).hexdigest()
        self.assertIn(f"sha256:{got}", errors[0])
        self.assertIn(f"sha256:{ASBUILT_HEX}", errors[0])

    def test_functional_request_selecting_another_netlist_fails(self):
        other = self.tmp / "layout/pnr/dac_digital.other.v"
        other.write_text(SUBSTITUTED_NETLIST)

        def swap(doc):
            doc["sources"][2] = "../../layout/pnr/dac_digital.other.v"

        edit_json(self.tmp, ASBUILT_REQUEST, swap)
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(ASBUILT_REQUEST, errors[0])
        self.assertIn(ASBUILT_V, errors[0])
        self.assertIn("0 times", errors[0])

    def test_functional_request_toplevel_must_match_sta(self):
        edit_json(self.tmp, ASBUILT_REQUEST, lambda d: d.__setitem__(
            "hdl_toplevel", "thermo_decoder"))
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(ASBUILT_REQUEST, errors[0])
        self.assertIn("'thermo_decoder'", errors[0])
        self.assertIn("'dac_digital'", errors[0])

    def test_report_digest_must_identify_the_committed_def(self):
        def zero(doc):
            doc["provenance"]["input"]["content_hash"] = "sha256:" + "0" * 64

        for rel in (REPORT, SDF_REPORT):
            edit_json(self.tmp, rel, zero)
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 2, errors)
        for rel, err in zip((REPORT, SDF_REPORT), errors):
            self.assertIn(rel, err)
            self.assertIn(DEF, err)
            self.assertIn("sha256:36ea425f", err)
            self.assertIn("sha256:" + "0" * 64, err)

    def test_report_def_path_must_be_the_committed_def(self):
        def move(doc):
            doc["def_path"]["path"] = "layout/pnr/other.def"

        edit_json(self.tmp, SDF_REPORT, move)
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(SDF_REPORT, errors[0])
        self.assertIn("'layout/pnr/other.def'", errors[0])
        self.assertIn(DEF, errors[0])

    def test_drifted_def_fails_against_the_readme_pairing(self):
        with (self.tmp / DEF).open("ab") as fh:
            fh.write(b"# end\n")
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 3, errors)
        self.assertIn(DEF, errors[0])
        self.assertIn(STA_README, errors[0])
        self.assertTrue(all(REPORT in e or SDF_REPORT in e
                            for e in errors[1:]), errors)

    def test_readme_pairing_that_cannot_be_read_fails_loudly(self):
        path = self.tmp / STA_README
        path.write_text(path.read_text().replace(
            f"`{ASBUILT_HEX}`", "`undigested`"))
        errors, _, out = run_check(self.tmp)
        self.assertEqual(len(errors), 1, errors)
        self.assertNotIn("ok     standalone run:", out)
        self.assertNotIn("ok     spef/sdf run:", out)
        self.assertIn(STA_README, errors[0])
        self.assertIn("`dac_digital.asbuilt.v`", errors[0])

    def test_asbuilt_module_name_must_match_sta_toplevel(self):
        (self.tmp / ASBUILT_V).write_text(SUBSTITUTED_NETLIST.replace(
            "module dac_digital", "module dac_digital_x"))
        errors, _, _ = run_check(self.tmp)
        self.assertEqual(len(errors), 2, errors)
        self.assertIn(ASBUILT_V, errors[0])
        self.assertIn("'dac_digital_x'", errors[1])


class ScriptEndToEnd(unittest.TestCase):
    """The script as a real subprocess: exit codes and output wording."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="check-decoder-sta-coverage-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        for rel in cov.INPUTS:
            dst = self.tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, dst)

    def run_script(self, root):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(root)],
            capture_output=True,
            text=True,
        )

    def test_committed_tree_exits_zero_printing_the_table(self):
        r = subprocess.run(
            [sys.executable, str(SCRIPT)], cwd=ROOT, capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")
        flat = " ".join(r.stdout.split())
        for needle in (
            ("standalone tt_025C_3v30 3.30 V ok ok clk 10.0 ns (request), "
             "ideal clock 3.0/3.0 ns zero wire RC"),
            ("spef/sdf tt_025C_3v30 3.30 V ok ok clk 10.0 ns, ideal clock "
             "3.0/3.0 ns SPEF dac_digital.spef 182/182 nets"),
        ):
            self.assertIn(needle, flat)
        self.assertIn("ok     standalone run: 5/5 corners", r.stdout)
        self.assertIn("ok     spef/sdf run: 1/1 corners", r.stdout)

    def test_scratch_copy_exits_zero(self):
        r = self.run_script(self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")

    def test_historical_dr_section_cannot_supply_decision_tables(self):
        path = self.tmp / DR
        original = path.read_text()
        budget_header = "| Field | Value | Where it lands | Source |"
        for heading in ("## Historical timing assumptions",
                        "Historical timing assumptions\n-----------------------------"):
            with self.subTest(heading=heading):
                path.write_text(original.replace(
                    budget_header, f"{heading}\n\n{budget_header}", 1))
                r = self.run_script(self.tmp)
                self.assertEqual(r.returncode, 1, r.stderr)
                for table in ("| corner | ...", "| Field | Value | ..."):
                    self.assertIn(
                        f"{DR}: no `{table}` table with data in the Decision section",
                        r.stderr,
                    )
                self.assertEqual(r.stdout.count("UNVERIFIED"), 12)
                self.assertNotIn("corners with setup and hold coverage", r.stdout)

    def test_invalid_input_drive_withholds_only_supplemental_coverage(self):
        cell = "gf180mcu_fd_sc_mcu7t5v0__buf_1"
        for settings, field in (
            ({"input_transition_ns": -0.25}, "input_transition_ns"),
            ({"driving_cell": {"cell": cell}}, "driving_cell.pin"),
            ({"input_transition_ns": True}, "input_transition_ns"),
            ({"input_transition_ns": 10**400}, "input_transition_ns"),
            ({"input_transitions": []}, "input_transitions"),
            ({"input_transitions": {"din[2]": None}}, "input_transitions['din[2]']"),
            ({"input_transitions": {"clk": 0}}, "input_transitions['clk']"),
            ({"input_transitions": {"t_q[1]": 0.25}}, "input_transitions['t_q[1]']"),
            ({"driving_cells": []}, "driving_cells"),
            ({"driving_cells": {"din[2]": {"pin": "Z"}}}, "driving_cells['din[2]'].cell"),
        ):
            with self.subTest(settings=settings):
                shutil.copyfile(ROOT / SDF_REQUEST, self.tmp / SDF_REQUEST)
                edit_json(self.tmp, SDF_REQUEST, lambda d: d["constraints"].update(settings))
                r = self.run_script(self.tmp)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn(f"{SDF_REQUEST}: `constraints.{field}`", r.stderr)
                self.assertIn("ok     standalone run: 5/5 corners", r.stdout)
                self.assertIn("spef/sdf tt_025C_3v30 3.30 V MISSING MISSING",
                              " ".join(r.stdout.split()))
                self.assertNotIn("ok     spef/sdf run:", r.stdout)

    def test_table_shows_input_slew_for_each_run(self):
        edit_json(self.tmp, REQUEST, lambda d: d["constraints"].update(
            input_transition_ns=0.25))
        edit_json(self.tmp, SDF_REQUEST, lambda d: d["constraints"].update(
            input_transition_ns=0, input_transitions={"din[1]": 0.5}, driving_cells={}))
        r = self.run_script(self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        standalone, supplemental = r.stdout.split("\nspef/sdf run:", 1)
        self.assertIn("input slew 0.25 ns (request)", standalone)
        self.assertIn("input slew default 0 ns, din[1]=0.5 ns (request)", supplemental)

    def test_unverified_driving_cells_withhold_only_requesting_run(self):
        cell = {"cell": "gf180mcu_fd_sc_mcu7t5v0__buf_1", "pin": "Z", "input_pin": "I"}
        for settings, field in (({"driving_cell": cell}, "driving_cell"),
                                ({"driving_cells": {"din[2]": cell}}, "driving_cells['din[2]']")):
            with self.subTest(field=field):
                shutil.copyfile(ROOT / REQUEST, self.tmp / REQUEST)
                edit_json(self.tmp, REQUEST, lambda d: d["constraints"].update(settings))
                r = self.run_script(self.tmp)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn(f"{REQUEST}: `constraints.{field}`", r.stderr)
                self.assertIn(cell["cell"], r.stderr)
                self.assertNotIn("ok     standalone run:", r.stdout)
                rows = [line.split() for line in r.stdout.splitlines()
                        if line.startswith("standalone  ")]
                self.assertEqual([row[4:6] for row in rows], [["MISSING", "MISSING"]] * 5)
                self.assertIn("ok     spef/sdf run: 1/1 corners", r.stdout)

    def test_invalid_supplemental_output_load_withholds_only_that_run(self):
        for value in (-0.25, True, "0.25", float("inf"), 10**400):
            with self.subTest(value=value):
                edit_json(self.tmp, SDF_REQUEST,
                          lambda d: d["constraints"].update(output_load_pf=value))
                r = self.run_script(self.tmp)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn(f"{SDF_REQUEST}: `constraints.output_load_pf`", r.stderr)
                self.assertIn("must be a finite non-negative number", r.stderr)
                self.assertIn("ok     standalone run: 5/5 corners", r.stdout)
                self.assertNotIn("ok     spef/sdf run:", r.stdout)
                self.assertIn("spef/sdf tt_025C_3v30 3.30 V MISSING MISSING",
                              " ".join(r.stdout.split()))

    def test_table_shows_requested_output_loads_for_each_run(self):
        edit_json(self.tmp, REQUEST, lambda d: d["constraints"].update(
            output_loads={"b_q[1]": 0}))
        edit_json(self.tmp, SDF_REQUEST, lambda d: d["constraints"].update(
            output_load_pf=0.25, output_loads={"t_q[0]": 0.5}))
        r = self.run_script(self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        standalone, supplemental = r.stdout.split("\nspef/sdf run:", 1)
        self.assertIn("output load b_q[1]=0 pF (request)", standalone)
        self.assertIn("output load default 0.25 pF, t_q[0]=0.5 pF (request)",
                      supplemental)
        self.assertIn("ok     standalone run: 5/5 corners", standalone)
        self.assertIn("ok     spef/sdf run: 1/1 corners", supplemental)

    def test_output_load_overrides_require_valid_decoder_outputs_and_values(self):
        for loads, field in (
            ([], "output_loads"),
            ({"din[0]": 0.25}, "output_loads['din[0]']"),
            ({"b_q[0]": None}, "output_loads['b_q[0]']"),
        ):
            with self.subTest(loads=loads):
                edit_json(self.tmp, SDF_REQUEST,
                          lambda d: d["constraints"].update(output_loads=loads))
                r = self.run_script(self.tmp)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn(f"{SDF_REQUEST}: `constraints.{field}`", r.stderr)
                self.assertIn("ok     standalone run: 5/5 corners", r.stdout)
                self.assertNotIn("ok     spef/sdf run:", r.stdout)

    def test_missing_hold_result_exits_one_naming_the_corner(self):
        def drop(doc):
            corner_of(doc, "ff_125C_3v60")["worst_hold_slack_ns"] = None

        edit_json(self.tmp, REPORT, drop)
        r = self.run_script(self.tmp)
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAIL", r.stderr)
        self.assertIn(
            f"{REPORT}: standalone run corner 'ff_125C_3v60'", r.stderr)
        self.assertIn("no hold result", r.stderr)
        self.assertNotIn("ok     standalone run", r.stdout)
        self.assertIn("ok     spef/sdf run: 1/1 corners", r.stdout)

    def test_corner_missing_from_both_files_stays_in_dr0008_table(self):
        missing = "ff_n40C_3v60"
        edit_json(self.tmp, REQUEST, lambda d: d["pdk"]["corners"].remove(missing))
        edit_json(self.tmp, REPORT, lambda d: d["corners"].remove(corner_of(d, missing)))

        r = self.run_script(self.tmp)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn(f"missing ['{missing}']", r.stderr)
        rows = [line.split() for line in r.stdout.splitlines()
                if line.startswith("standalone  ")]
        self.assertEqual([(row[1], row[4], row[5]) for row in rows],
                         [(corner, "MISSING", "MISSING") if corner == missing
                          else (corner, "ok", "ok") for corner in CORNERS])
        self.assertNotIn("ok     standalone run:", r.stdout)
        self.assertIn("ok     spef/sdf run: 1/1 corners", r.stdout)

    def test_conflicting_power_parasitics_withhold_only_the_affected_corner(self):
        for report, run, corner, actual, expected in (
            (REPORT, "standalone", "ss_125C_3v00", "spef_annotated", "estimate_only"),
            (SDF_REPORT, "spef/sdf", CORNERS[0], "estimate_only", "spef_annotated"),
        ):
            with self.subTest(run=run):
                edit_json(self.tmp, report, lambda d: corner_of(d, corner)["power_basis"]
                          .update(parasitics=actual))
                r = self.run_script(self.tmp)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn(f"{report}: {run} run corner '{corner}'", r.stderr)
                self.assertIn("power_basis.parasitics", r.stderr)
                self.assertIn(actual, r.stderr)
                self.assertIn(expected, r.stderr)
                rows = [line.split() for line in r.stdout.splitlines()
                        if line.startswith(("standalone  ", "spef/sdf  "))]
                uncovered = [(row[0], row[1], row[4], row[5]) for row in rows
                             if row[4:6] != ["ok", "ok"]]
                self.assertEqual(uncovered, [(run, corner, "MISSING", "MISSING")])
                self.assertNotIn(f"ok     {run} run:", r.stdout)
                if run == "spef/sdf":
                    self.assertNotIn("182/182 nets", r.stdout)
            shutil.copyfile(ROOT / report, self.tmp / report)

    def test_substituted_netlist_exits_one_naming_the_artifact(self):
        (self.tmp / ASBUILT_V).write_text(SUBSTITUTED_NETLIST)
        r = self.run_script(self.tmp)
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAIL", r.stderr)
        self.assertIn(ASBUILT_V, r.stderr)
        self.assertIn("dac_digital.asbuilt.v", r.stderr)

    def test_usage_error_exits_two(self):
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "a", "b"], capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("usage:", r.stderr)


if __name__ == "__main__":
    unittest.main()
