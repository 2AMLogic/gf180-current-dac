#!/usr/bin/env python3
"""Analytic tests of the rail mesher and solver (exit 2 without klayout)."""

import copy
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

try:
    import klayout.db as db
except ModuleNotFoundError:
    db = None
    print("SKIP   klayout not importable (pin: layout/toolchain.json)", file=sys.stderr)
    sys.exit(2)

import network  # noqa: E402
import rail_ir  # noqa: E402

RSH = dict.fromkeys(network.LEVELS, 0.1)
RVIA = dict.fromkeys((1, 2, 3, 4), 5.0)


def geometry(metals, vias=()):
    """`metals` [(level, box)], `vias` [(lower level, box)] in dbu."""
    ly = db.Layout()
    top = ly.create_cell("t")
    m = {i: ly.layer(i, 0) for i in network.LEVELS}
    v = {i: ly.layer(10 + i, 0) for i in (1, 2, 3, 4)}
    for lvl, box in metals:
        top.shapes(m[lvl]).insert(db.Box(*box))
    for lvl, box in vias:
        top.shapes(v[lvl]).insert(db.Box(*box))
    return network.Geometry(db, top, m, v)


def resistance(geo, ports, fine=True):
    net = network.Network(geo, geo.net_of[0], ports, fine)
    v = net.factor(RSH, RVIA, ("a",)).solve({"b": 1.0})
    return net.port_voltage(v, "b")


class Mesh(unittest.TestCase):
    def test_straight_wire_is_sheet_resistance_times_squares(self):
        geo = geometry([(2, (0, 0, 100000, 1000))])
        ports = {"a": (2, (0, 0, 1000, 1000)), "b": (2, (99000, 0, 100000, 1000))}
        # between the port centres: 99 squares
        self.assertAlmostEqual(resistance(geo, ports), 0.1 * 99, places=9)

    def test_two_vias_on_one_wire_are_not_shorted(self):
        # M1 wire, a via at each end up to its own M2 pad: the current crosses the wire
        cuts = [(1, (240, 240, 760, 760)), (1, (50240, 240, 50760, 760))]
        geo = geometry([(1, (0, 0, 51000, 1000)), (2, (0, 0, 1000, 1000)),
                        (2, (50000, 0, 51000, 1000))], cuts)
        ports = {"a": (2, (0, 0, 1000, 1000)), "b": (2, (50000, 0, 51000, 1000))}
        for fine in (False, True):
            self.assertAlmostEqual(resistance(geo, ports, fine), 2 * 5.0 + 0.1 * 50,
                                   delta=0.1)

    def test_parallel_wires_halve_the_resistance(self):
        ends = [(2, (0, 0, 1000, 5000)), (2, (20000, 0, 21000, 5000))]
        one = [(2, (0, 0, 21000, 1000))]
        two = one + [(2, (0, 4000, 21000, 5000))]
        ports = {"a": (2, (0, 0, 1000, 1000)), "b": (2, (20000, 0, 21000, 1000))}
        r1 = resistance(geometry(one + ends), ports)
        r2 = resistance(geometry(two + ends), ports)
        self.assertLess(r2, 0.75 * r1)

    def test_current_leaving_equals_current_injected(self):
        geo = geometry([(2, (0, 0, 20000, 1000)), (2, (9000, 0, 10000, 9000))])
        net = network.Network(geo, geo.net_of[0], {
            "g": (2, (0, 0, 1000, 1000)), "x": (2, (19000, 0, 20000, 1000)),
            "y": (2, (9000, 8000, 10000, 9000))})
        fac = net.factor(RSH, RVIA, ("g",))
        v = fac.solve({"x": 2e-3, "y": 1e-3})
        self.assertAlmostEqual(fac.ground_current(v), 3e-3, places=12)


class _Lay:
    """Enough of rail_ir.Layout for linearity(): each element's units share a path."""

    class gen:
        BINARY_UNITS = [1, 2, 4, 8]
        N_LIVE_UNITS = 1023

    def __init__(self):
        self.units = [(0, 0, (f"elem_t{e:02d}",)) for e in range(63) for _ in range(16)]
        self.units += [(0, 0, (f"elem_b{j}",)) for j in range(4) for _ in range(1 << j)]


class Linearity(unittest.TestCase):
    def test_a_uniform_error_is_gain_only(self):
        got = rail_ir.linearity(_Lay(), [-0.07] * 1023)
        for key in ("inl_endpoint_lsb", "inl_bestfit_lsb", "dnl_lsb"):
            self.assertAlmostEqual(got[key], 0.0, places=9)

    def test_one_heavy_binary_group_shows_at_its_codes(self):
        delta = [0.0] * 1008 + [0.0] * 7 + [0.01] * 8      # the 8-unit group
        got = rail_ir.linearity(_Lay(), delta)
        self.assertAlmostEqual(got["inl_endpoint_lsb"], 0.08, delta=0.002)


class Freshness(unittest.TestCase):
    """compare_record() against a record that matches, then one change at a time."""

    def setUp(self):
        self.inputs = {"switching_sequence_sha256": "sha256:a", "pdk_revision": "r1"}
        self.bound = {"dnl_lsb": 0.9, "ratio_error": -0.07}
        self.cells = {"array_rows": [[None, 20.0, 30.0]], "reference_left_to_right": [10.0]}
        self.worst = {"dnl_lsb": 1.0}
        self.rec = copy.deepcopy({
            "inputs": self.inputs, "bound": self.bound, "vss_at_units": self.cells,
            "worst_case": {"dnl_lsb": {"value": 1.0, "coarse": 1.0}}})

    def errors(self):
        return rail_ir.compare_record(self.rec, self.inputs, self.bound, self.cells, self.worst)

    def test_matching_record_passes(self):
        self.assertEqual(self.errors(), [])

    def test_each_stale_item_fails(self):
        clean = copy.deepcopy(self.rec)
        for path, value in (
                (("bound", "dnl_lsb"), 0.0),
                (("vss_at_units", "array_rows", 0, 1), 21.0),
                (("inputs", "switching_sequence_sha256"), "sha256:b"),
                (("inputs", "pdk_revision"), "r2"),
                (("worst_case", "dnl_lsb", "coarse"), 0.95),
                (("worst_case", "dnl_lsb", "value"), 0.0)):
            self.rec = copy.deepcopy(clean)
            at = self.rec
            for key in path[:-1]:
                at = at[key]
            at[path[-1]] = value
            self.assertTrue(self.errors(), path)


class Mixes(unittest.TestCase):
    def test_each_via_level_varies_alone(self):
        mixes = rail_ir.covered_mixes()
        self.assertEqual(len(mixes), 271)
        labels = {rail_ir.mix_label(m) for m in mixes}
        for level in range(1, 5):
            self.assertIn(f"Via{level} nom", labels)
            self.assertIn(f"Via{level} ideal", labels)


if __name__ == "__main__":
    unittest.main()
