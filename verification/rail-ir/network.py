"""Distributed resistor network of one drawn metal net, and its DC solution.

The mesh is a cell-centred finite-volume grid per merged metal polygon: grid
lines run through every polygon vertex and every via-cut and port edge, so no
cell holds two separate places where current enters or leaves. The coarse mesh
leaves out a cut or port line that falls within `SNAP` of a vertex line, which
removes the slivers between a cut edge and the edge of the wire around it. A via cut is a
resistance shared over the overlap of the cells above and below it, in
proportion to area. The solver is Gaussian elimination on the conductance graph, first in
minimum-degree order (wires and ladders) and then, for the mesh that remains,
in a nested-dissection order taken from the cell positions; every update adds
positive terms, so it does not lose precision to cancellation. Stdlib plus the
pip `klayout` package.
"""

from __future__ import annotations

import heapq
from bisect import bisect_left, bisect_right

LEVELS = (1, 2, 3, 4, 5)
TILE = 8000     # dbu, spatial hash pitch
CHEAP = 3       # nodes of at most this degree are eliminated first
SNAP = 100      # dbu (50 nm), coarse mesh only
LEAF = 16       # nodes below which dissection stops


class Rects:
    """Point / box lookup over (x0, y0, x1, y1, payload) rectangles."""

    def __init__(self, rects):
        self.tiles: dict[tuple[int, int], list] = {}
        for r in rects:
            for i in range(r[0] // TILE, r[2] // TILE + 1):
                for j in range(r[1] // TILE, r[3] // TILE + 1):
                    self.tiles.setdefault((i, j), []).append(r)

    def overlapping(self, box):
        x0, y0, x1, y1 = box
        seen = []
        for i in range(x0 // TILE, x1 // TILE + 1):
            for j in range(y0 // TILE, y1 // TILE + 1):
                for r in self.tiles.get((i, j), ()):
                    if r[0] < x1 and x0 < r[2] and r[1] < y1 and y0 < r[3] and r not in seen:
                        seen.append(r)
        return seen


class Geometry:
    """Merged metal polygons and via cuts of a flat layout, grouped into nets."""

    def __init__(self, db, top, metal_layers, via_layers):
        """`metal_layers` {level: layer index}, `via_layers` {lower level: index}."""
        self.polys: list[tuple[int, list]] = []        # (level, [rects])
        self.index: dict[int, Rects] = {}
        for lvl in LEVELS:
            region = db.Region(top.begin_shapes_rec(metal_layers[lvl]))
            region.merge()
            rects = []
            for poly in region.each():
                pid = len(self.polys)
                mine = []
                for part in poly.decompose_trapezoids():
                    b = part.bbox()
                    if part.area() != b.area():
                        raise SystemExit(f"metal{lvl}: non-rectilinear shape")
                    mine.append((b.left, b.bottom, b.right, b.top))
                self.polys.append((lvl, mine))
                rects += [r + (pid,) for r in mine]
            self.index[lvl] = Rects(rects)
        parent = list(range(len(self.polys)))

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        self.cuts: list[tuple[int, tuple, int, int]] = []   # (lower level, box, poly lo, poly hi)
        for lvl, li in via_layers.items():
            it = top.begin_shapes_rec(li)
            boxes = set()
            while not it.at_end():
                b = it.shape().bbox().transformed(it.trans())
                boxes.add((b.left, b.bottom, b.right, b.top))
                it.next()
            for box in sorted(boxes):
                lo = {r[4] for r in self.index[lvl].overlapping(box)}
                hi = {r[4] for r in self.index[lvl + 1].overlapping(box)}
                if len(lo) != 1 or len(hi) != 1:
                    raise SystemExit(f"via{lvl} at {box}: lands on {len(lo)}/{len(hi)} polygons")
                a, b = lo.pop(), hi.pop()
                self.cuts.append((lvl, box, a, b))
                parent[find(a)] = find(b)
        self.net_of = [find(i) for i in range(len(self.polys))]

    def net_at(self, level: int, x: int, y: int) -> int:
        ids = {r[4] for r in self.index[level].overlapping((x, y, x + 1, y + 1))}
        if len(ids) != 1:
            raise SystemExit(f"no single metal{level} shape at ({x}, {y})")
        return self.net_of[ids.pop()]


class Network:
    """Resistor network of one net. `ports` {name: (level, box)} are metal areas
    where current enters or leaves; every port must lie on the net's metal."""

    def __init__(self, geo: Geometry, net: int, ports: dict, fine: bool = True):
        members = [i for i, n in enumerate(geo.net_of) if n == net]
        cuts = [c for c in geo.cuts if geo.net_of[c[2]] == net]
        extra: dict[int, list] = {i: [] for i in members}
        for lvl, box, lo, hi in cuts:
            extra[lo].append(box)
            extra[hi].append(box)
        port_polys = {}
        for name, (lvl, box) in ports.items():
            ids = {r[4] for r in geo.index[lvl].overlapping(box) if geo.net_of[r[4]] == net}
            if not ids:
                raise SystemExit(f"port {name}: no metal{lvl} of this net in {box}")
            port_polys[name] = ids
            for i in ids:
                extra[i].append(box)
        self.n = 0
        self.pos: list[tuple[int, int]] = []    # cell centre of each node, doubled dbu
        self.edges: list[tuple[int, int, int, float]] = []  # (a, b, kind, squares or cut share)
        cells: dict[int, Rects] = {}
        for pid in members:
            lvl, rects = geo.polys[pid]
            xs, ys = set(), set()
            x_lo, x_hi = min(r[0] for r in rects), max(r[2] for r in rects)
            y_lo, y_hi = min(r[1] for r in rects), max(r[3] for r in rects)
            for r in rects:
                xs.update((r[0], r[2]))
                ys.update((r[1], r[3]))
            for lines, lo, hi, a, b in ((xs, x_lo, x_hi, 0, 2), (ys, y_lo, y_hi, 1, 3)):
                vertex = sorted(lines)
                for v in (v for r in extra[pid] for v in (r[a], r[b]) if lo <= v <= hi):
                    k = bisect_left(vertex, v - (0 if fine else SNAP))
                    if fine or k == len(vertex) or vertex[k] > v + SNAP:
                        lines.add(v)
            xs, ys = sorted(xs), sorted(ys)
            grid: dict[tuple[int, int], int] = {}
            for r in rects:
                for i in range(bisect_left(xs, r[0]), bisect_right(xs, r[2]) - 1):
                    for j in range(bisect_left(ys, r[1]), bisect_right(ys, r[3]) - 1):
                        if (i, j) not in grid:
                            grid[(i, j)] = self.n
                            self.n += 1
                            self.pos.append((xs[i] + xs[i + 1], ys[j] + ys[j + 1]))
            mine = []
            for (i, j), a in grid.items():
                w, h = xs[i + 1] - xs[i], ys[j + 1] - ys[j]
                mine.append((xs[i], ys[j], xs[i + 1], ys[j + 1], a))
                b = grid.get((i + 1, j))
                if b is not None:
                    self.edges.append((a, b, lvl, (w + xs[i + 2] - xs[i + 1]) / 2 / h))
                b = grid.get((i, j + 1))
                if b is not None:
                    self.edges.append((a, b, lvl, (h + ys[j + 2] - ys[j + 1]) / 2 / w))
            cells[pid] = Rects(mine)
        for lvl, box, lo, hi in cuts:
            parts = []
            for a in cells[lo].overlapping(box):
                for b in cells[hi].overlapping(box):
                    area = (max(0, min(a[2], b[2], box[2]) - max(a[0], b[0], box[0]))
                            * max(0, min(a[3], b[3], box[3]) - max(a[1], b[1], box[1])))
                    if area:
                        parts.append((a[4], b[4], area))
            total = sum(p[2] for p in parts)
            for a, b, area in parts:
                self.edges.append((a, b, -lvl, area / total))     # kind < 0: via
        self.ports: dict[str, list[tuple[int, float]]] = {}
        for name, (lvl, box) in ports.items():
            got = []
            for pid in port_polys[name]:
                for c in cells[pid].overlapping(box):
                    got.append((c[4], (min(c[2], box[2]) - max(c[0], box[0]))
                                * (min(c[3], box[3]) - max(c[1], box[1]))))
            total = sum(a for _, a in got)
            self.ports[name] = [(node, a / total) for node, a in got]

    def conductances(self, rsh: dict[int, float], rvia: dict[int, float]):
        for a, b, kind, q in self.edges:
            yield a, b, (1.0 / (rsh[kind] * q) if kind > 0 else q / rvia[-kind])

    def factor(self, rsh, rvia, grounds) -> "Factor":
        """`grounds`: names of the ports held at 0 V (an ideal, common connection)."""
        return Factor(self, rsh, rvia, [node for g in grounds for node, _ in self.ports[g]])

    def port_voltage(self, v, name: str) -> float:
        return sum(v[node] * share for node, share in self.ports[name])


def dissect(nodes, adj, pos) -> list[int]:
    """Elimination order: recursively halve the nodes by position, taking the
    cut direction with the smaller separator, and eliminate separators last."""
    out: list[int] = []

    def split(nodes):
        if len(nodes) <= LEAF:
            out.extend(nodes)
            return
        best = None
        for axis in (0, 1):
            ranked = sorted(nodes, key=lambda i: (pos[i][axis], i))
            low, high = ranked[:len(ranked) // 2], ranked[len(ranked) // 2:]
            other = set(high)
            sep = [i for i in low if not other.isdisjoint(adj[i])]
            if best is None or len(sep) < len(best[0]):
                best = (sep, low, high)
        sep, low, high = best
        cut = set(sep)
        split([i for i in low if i not in cut])
        split(high)
        out.extend(sep)

    split(nodes)
    return out


class Factor:
    """Elimination of the grounded network; solve() takes {port: current in, A}."""

    def __init__(self, net: Network, rsh, rvia, grounded):
        self.net = net
        self.rsh, self.rvia = rsh, rvia
        self.grounded = set(grounded)
        adj: list[dict | None] = [{} for _ in range(net.n)]
        gnd = [0.0] * net.n
        for a, b, g in net.conductances(rsh, rvia):
            if a in self.grounded:
                a, b = b, a
            if b in self.grounded:
                if a not in self.grounded:
                    gnd[a] += g
            elif a != b:
                adj[a][b] = adj[a].get(b, 0.0) + g
                adj[b][a] = adj[b].get(a, 0.0) + g
        self.steps: list[tuple[int, float, list]] = []
        free = [i for i in range(net.n) if i not in self.grounded]
        done = bytearray(net.n)

        def eliminate(p):
            nbrs = adj[p]
            d = gnd[p] + sum(nbrs.values())
            if d <= 0.0:
                raise SystemExit("network has a part with no path to the connection point")
            items = list(nbrs.items())
            for n, g in items:
                row = adj[n]
                del row[p]
                f = g / d
                gnd[n] += f * gnd[p]
                for m, gm in items:
                    if m != n:
                        row[m] = row.get(m, 0.0) + f * gm
            self.steps.append((p, d, items))
            adj[p] = None
            done[p] = 1
            return items

        heap = [(len(adj[i]), i) for i in free if len(adj[i]) <= CHEAP]
        heapq.heapify(heap)
        while heap:
            deg, p = heapq.heappop(heap)
            if done[p] or len(adj[p]) != deg:
                continue        # stale entry
            for n, _ in eliminate(p):
                if len(adj[n]) <= CHEAP:
                    heapq.heappush(heap, (len(adj[n]), n))
        for p in dissect([i for i in free if not done[i]], adj, net.pos):
            eliminate(p)

    def solve(self, currents: dict[str, float]) -> list[float]:
        b = [0.0] * self.net.n
        for name, i in currents.items():
            for node, share in self.net.ports[name]:
                b[node] += i * share
        for p, d, items in self.steps:
            if b[p]:
                f = b[p] / d
                for n, g in items:
                    b[n] += g * f
        v = [0.0] * self.net.n
        for p, d, items in reversed(self.steps):
            v[p] = (b[p] + sum(g * v[n] for n, g in items)) / d
        return v

    def ground_current(self, v) -> float:
        """Current leaving through the grounded nodes, summed from the original edges."""
        total = 0.0
        for a, b, g in self.net.conductances(self.rsh, self.rvia):
            if (a in self.grounded) != (b in self.grounded):
                total += g * (v[b] if a in self.grounded else v[a])
        return total
