#!/usr/bin/env python3
"""Tests for gen_array.py layout generation and read-back checks.

The ring geometry and GDS read-back tests require klayout. The other tests must run
on hosts without it (issue #87).
Verify with `python3 -s -m unittest layout.tests.test_gen_array_check`.
"""

import importlib.util
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]

_spec = importlib.util.spec_from_file_location(
    "gen_array_under_test", ROOT / "layout" / "gen_array.py")
gen_array = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen_array)


def envelope(version="0.30.12", content_hash="abc123"):
    return {
        "schema_version": 1,
        "status": "pass",
        "source": "layout/gf180-current-dac-analog.gds",
        "provenance": {
            "klayout_version": version,
            "input": {"content_hash": content_hash},
        },
    }


class TestCheckMode(unittest.TestCase):
    def test_absent_is_skip(self):
        self.assertEqual(gen_array.check_mode(None, "0.30.12"), "skip")

    def test_mismatch_is_relaxed(self):
        self.assertEqual(gen_array.check_mode("0.30.10", "0.30.12"), "relaxed")

    def test_pin_is_strict(self):
        self.assertEqual(gen_array.check_mode("0.30.12", "0.30.12"), "strict")


class TestMaskedComparison(unittest.TestCase):
    def test_version_drift_is_ignored_under_mask(self):
        a = envelope(version="0.30.10")
        b = envelope(version="0.30.12")
        self.assertEqual(
            gen_array.mask_klayout_version(a),
            gen_array.mask_klayout_version(b))

    def test_content_hash_drift_is_caught_under_mask(self):
        a = envelope(version="0.30.10")
        b = envelope(version="0.30.10", content_hash="drifted")
        self.assertNotEqual(
            gen_array.mask_klayout_version(a),
            gen_array.mask_klayout_version(b))

    def test_other_field_drift_is_caught_under_mask(self):
        a = envelope()
        b = envelope()
        b["source"] = "elsewhere.gds"
        self.assertNotEqual(
            gen_array.mask_klayout_version(a),
            gen_array.mask_klayout_version(b))

    def test_mask_does_not_mutate_its_argument(self):
        ev = envelope()
        gen_array.mask_klayout_version(ev)
        self.assertIn("klayout_version", ev["provenance"])

    def test_mask_tolerates_missing_provenance(self):
        self.assertEqual(gen_array.mask_klayout_version({}), {})


class TestReadPin(unittest.TestCase):
    def test_reads_pin(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "toolchain.json"
            path.write_text(json.dumps({"klayout_package_pin": "0.30.12"}))
            self.assertEqual(gen_array.read_pin(path), "0.30.12")

    def test_absent_pin_fails_loudly(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "toolchain.json"
            path.write_text(json.dumps({"klt_install": "x"}))
            with self.assertRaises(SystemExit):
                gen_array.read_pin(path)

    def test_malformed_json_fails_loudly(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "toolchain.json"
            path.write_text("{not json")
            with self.assertRaises(SystemExit):
                gen_array.read_pin(path)


class TestDriveNetsB0Slot(unittest.TestCase):
    def _b0_nets(self, g):
        table = gen_array.table_from_order(list(range(gen_array.SIDE * gen_array.SIDE)))
        drv = {"x_sp": 100, "x_sn": 200}
        nets = gen_array.drive_nets(table, g, drv, dx=1000, per_row=34)
        return {n["kind"]: n for n in nets if n["k"] == gen_array.N_UNARY}

    def test_b0_slot_tracks_pin_column(self):
        g = types.SimpleNamespace(px=27880, py=20000, y_sp=1000, y_sn=2000)
        base = self._b0_nets(g)
        col, row = gen_array.GROUP_PIN["elem_b0"]
        for delta in (1, -1):
            with mock.patch.dict(gen_array.GROUP_PIN, {"elem_b0": (col + delta, row)}):
                shifted = self._b0_nets(g)
            for kind in ("sp", "sn"):
                self.assertEqual(shifted[kind]["xp"] - base[kind]["xp"], delta * g.px)
                self.assertEqual(shifted[kind]["xt"] - base[kind]["xt"], delta * g.px)
                self.assertGreater(shifted[kind]["xt"], shifted[kind]["xp"])
                self.assertEqual(
                    shifted[kind]["xt"] - shifted[kind]["xp"],
                    base[kind]["xt"] - base[kind]["xp"],
                )


@unittest.skipIf(gen_array.db is None, "klayout not importable")
class TestRingSignalRails(unittest.TestCase):
    """Column rails, output collectors and output pins follow RING (issue #204)."""

    TRACKS = (("vbn", "TRK_VBN"), ("iref", "TRK_IREF"),
              ("outp", "TRK_OUTP"), ("outn", "TRK_OUTN"))

    def _build(self, ring):
        table = json.loads(gen_array.TABLE.read_text())
        with mock.patch.object(gen_array, "RING", ring):
            ly = gen_array.build(table)
        return ly, ly.cell(gen_array.TOP), gen_array.SIDE * gen_array.EL + 2 * ring

    def _pitch(self, ly):
        # unit pitch from the dummy-ring instances in the top cell
        top = ly.cell(gen_array.TOP)
        dummies = [i for i in top.each_inst() if i.cell.name == "dummy_cell"]
        xs = sorted({i.trans.disp.x for i in dummies})
        ys = sorted({i.trans.disp.y for i in dummies})
        return xs[1] - xs[0], ys[1] - ys[0]

    def _check_ring(self, ring):
        db = gen_array.db
        W = gen_array.W
        ly, top, n = self._build(ring)
        px, py = self._pitch(ly)
        m3 = db.Region(top.begin_shapes_rec(ly.layer(*gen_array.M[3]))).merged()
        m4 = db.Region(top.begin_shapes_rec(ly.layer(*gen_array.M[4]))).merged()
        v3 = db.Region(top.begin_shapes_rec(ly.layer(*gen_array.V[3])))
        for name, trk in self.TRACKS:
            t = getattr(gen_array, trk)
            for i in range(ring, n - ring):
                x = i * px + t
                strip = db.Region(db.Box(x - 1, -6000, x + 1, 10**7))   # above the driver rows
                polys = list((m3 & strip).merged().each())
                self.assertEqual(len(polys), 1, f"RING={ring} {name} col {i}: {len(polys)} M3 spans")
                cuts = list((v3 & strip).each())
                self.assertTrue(cuts, f"RING={ring} {name} col {i}: no Via3 cut")
                span = polys[0].bbox()
                if name in ("vbn", "iref"):
                    self.assertLessEqual(span.bottom, ring * py - 600)
                else:
                    self.assertGreaterEqual(span.top, (n - ring) * py - 600)
                for c in cuts:
                    cb = c.bbox()
                    self.assertTrue(span.contains(cb.p1) and span.contains(cb.p2))
                    cut_r = db.Region(cb)
                    self.assertTrue((cut_r - m3).is_empty())
                    self.assertTrue((cut_r - m4).is_empty())
        for name, trk in self.TRACKS[2:]:
            t = getattr(gen_array, trk)
            y = gen_array.RAIL_BOT[name]
            want = db.Box(ring * px + t - W // 2, y - W // 2,
                          (n - 1 - ring) * px + t + W // 2, y + W // 2)
            rails = [s.box for s in top.shapes(ly.layer(*gen_array.M[4])).each()
                     if s.is_box() and s.box.center().y == y]
            self.assertIn(want, rails, f"RING={ring} {name} collector extent")
            texts = [s.text for s in top.shapes(ly.layer(gen_array.M[4][0], gen_array.LABEL_DT)).each()
                     if s.is_text() and s.text.string == name]
            self.assertEqual(len(texts), 1)
            pt = db.Point(texts[0].x, texts[0].y)
            self.assertTrue(want.contains(pt), f"RING={ring} {name} label {pt} off its collector")
            self.assertEqual(texts[0].x, (ring + 1) * px + t)
            self.assertEqual(texts[0].y, y)

    def test_ring_2(self):
        self._check_ring(2)

    def test_ring_3(self):
        self._check_ring(3)

    def test_ring_1_label_coordinates_unchanged(self):
        ly, top, _ = self._build(1)
        px, _ = self._pitch(ly)
        got = {s.text.string: (s.text.x, s.text.y)
               for s in top.shapes(ly.layer(gen_array.M[4][0], gen_array.LABEL_DT)).each()
               if s.is_text() and s.text.string in ("outp", "outn")}
        self.assertEqual(got["outp"], (2 * px + gen_array.TRK_OUTP, gen_array.RAIL_BOT["outp"]))
        self.assertEqual(got["outn"], (2 * px + gen_array.TRK_OUTN, gen_array.RAIL_BOT["outn"]))


@unittest.skipIf(gen_array.db is None, "GDS read-back requires klayout")
class TestArrayReadBack(unittest.TestCase):
    def setUp(self):
        self.layout = gen_array.db.Layout()
        self.layout.read(str(gen_array.GDS))
        self.table = json.loads(gen_array.TABLE.read_text())

    def read_back(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "array.gds"
            gen_array.write(self.layout, path)
            return gen_array.read_back(path, self.table)

    def test_ambiguous_site_skips_only_its_pair(self):
        db = gen_array.db
        top = self.layout.top_cell()
        first = next(i for i in top.each_inst() if i.cell.name == "elem_t00")
        other = next(i for i in top.each_inst() if i.cell.name == "elem_t02")
        origin = first.trans
        step = db.Vector(1000, 0)
        other.transform(db.Trans(step))
        for offset in (0, 1000):
            with self.subTest(array_offset=offset):
                first.cell_inst = db.CellInstArray(
                    first.cell_index, db.Trans(offset, 0) * origin,
                    step, db.Vector(0, 0), 2, 1)
                errors = self.read_back()
                x, y = origin.disp.x, origin.disp.y
                placements = [(x + offset, y), (x + offset + step.x, y)]
                self.assertIn(f"elem_t00 (position 0): at {placements}, table says {(x, y)}", errors)
                self.assertEqual([e for e in errors if e.startswith("pair ")], [
                    "pair (7, 56) is not point-symmetric about the array centre"])

    def test_absent_cell_reports_diagnostics_and_continues(self):
        db = gen_array.db
        top = self.layout.top_cell()
        first = next(i for i in top.each_inst() if i.cell.name == "elem_t00")
        other = next(i for i in top.each_inst() if i.cell.name == "elem_t02")
        first.delete()
        other.transform(db.Trans(db.Vector(1000, 0)))
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "array.gds"
            top.write(str(path))
            errors = gen_array.read_back(path, self.table)
        self.assertTrue(any(e.startswith("elem_t00 (position 0): at None") for e in errors))
        self.assertIn("pair (7, 56) is not point-symmetric about the array centre", errors)
        self.assertIn("elem_t00: cell is missing from the stream", errors)

    def test_array_of_units_preserves_counts_and_routing(self):
        db = gen_array.db
        element = self.layout.cell("elem_t00")
        row = sorted((i for i in element.each_inst() if i.cell.name == "unit_cell"
                      and i.trans.disp.y == 0), key=lambda i: i.trans.disp.x)
        first, second = row[:2]
        first.cell_inst = db.CellInstArray(
            first.cell_index, first.trans, second.trans.disp - first.trans.disp,
            db.Vector(0, 0), 2, 1)
        second.delete()
        self.assertEqual(self.read_back(), [])


if __name__ == "__main__":
    unittest.main()
