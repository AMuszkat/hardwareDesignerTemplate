#!/usr/bin/env python3
"""Placement checks for a board, read from the saved .kicad_pcb with KiCad's own pcbnew.

    tools/kpy tools/place/place.py gaps   --board board1 [--refs U2,C10]
    tools/kpy tools/place/place.py check  --board board1 plan.json
    tools/kpy tools/place/place.py apply  --board board1 plan.json
    tools/kpy tools/place/place.py auto   --board board1 spec.json
    tools/kpy tools/place/place.py sync   --board board1
    tools/kpy tools/place/place.py labels --board board1 [--dry-run]
    tools/kpy tools/place/place.py park   --board board1 [--refs J1,H1]
    tools/kpy tools/place/place.py drc    --board board1
    tools/kpy tools/place/place.py render --board board1 [--refs U2,C10 | --box X0,Y0,X1,Y1] [--side B]
    tools/kpy tools/place/place.py seed   --board board1 [--dry-run]

  gaps    courtyard gap to the nearest neighbour on each side, for every
          footprint on the board (per side).  Read-only.
  check   apply a plan IN MEMORY and test it (see README): courtyards per side,
          copper between different nets on a shared copper layer, silk marks
          against the neighbour's mask opening, pads and holes against the
          board edge, the keep-outs in <board>/placement.json.  Then the net
          span (MST of pad positions on the board) for every net the plan
          touches, before -> after, and each group's extent.  Read-only.
  apply   check, and if it passes, apply the plan and save through
          pcbnew.SaveBoard (backup first).  KiCad must be closed.  With KiCad
          open, apply the same plan with Konnect's set_component_placements
          instead (it cannot flip).
  sync    every project-library footprint on the board against its
          .kicad_mod: pads, attributes, silk / courtyard / fab geometry
          (back-side footprints compared after KiCad's flip).  Exit 1 on a
          difference.
  labels  reference designators to the Board Setup silk minimums, then a spot
          for each label on its own side; a label with no legal spot is hidden
          on silk (the Fab ${REFERENCE} still carries it).  KiCad must be closed.
  auto    supporting parts: the cheapest legal spot in a region by weighted
          distance to what each part connects to; writes <spec>.plan.json.
  park    move every part not kept off the board (east of the outline) so a
          re-placement starts from a clean floor.  KiCad must be closed.
  drc     KiCad's DRC with the schematic-parity test ON, summarised.
  seed    the handoff's data into this board's files, so nothing is typed:
          floorplan.json's zones into placement.json keep-outs (a zone you
          deleted after placing its part is never put back; one the handoff
          withdrew is removed), fab.json's hole-to-board-edge into
          hole_to_edge, and fab.json's copper layers and net classes into
          ROUTING_PLAN.md section 1, between markers.  Run it at board start
          and after every handoff revision that moves those pages.
  render  the placed area as a PNG to look at: copper, silk, courtyard and
          outline of one side (--side, default F), cropped to the courtyards
          of --refs plus --margin mm, or to --box (board mm), else to the
          board; --out (default <board>/placement/render_<side>.png),
          --scale (pixels per point, default 6).  Read-only.

A plan is JSON {"REF": [x, y, rot]} or [x, y, rot, "B"] for the back side
(absolute board mm, rotation in degrees as KiCad shows it).

Read tools/place/README.md.  Run with tools/kpy (it imports pcbnew).  gaps /
check / sync read the SAVED file: save in KiCad first (Konnect save_project).
"""

import argparse
import itertools
import json
import math
import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import boardsel                                     # noqa: E402


def die(msg, code=2):
    print(f"{Path(sys.argv[0]).stem or 'place'}: {msg}", file=sys.stderr)
    sys.exit(code)


@contextmanager
def quiet_stderr():
    sys.stderr.flush()
    saved, null = os.dup(2), os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 2)
    try:
        yield
    finally:
        os.dup2(saved, 2)
        os.close(null)
        os.close(saved)


def pcbnew_module():
    try:
        with quiet_stderr():
            import pcbnew
    except ImportError:
        die(f"cannot import pcbnew under {sys.executable}; run it with tools/kpy")
    return pcbnew


# KiCad keeps every coordinate as a whole nanometre, and pcbnew.ToMM of one is the double nearest that number
# of mm -- the same double as the number typed in placement.json or a plan.  Arithmetic on those doubles is
# not: 19.53 - 0.025 is 19.505000000000003, and a courtyard drawn exactly ON a keep-out's edge then reads as
# 3.6e-15 mm inside it; over a 5 um grid an exact touch came out as an overlap or as a gap at more than a
# quarter of the places.  The tests are strict (a touch is not a hit), so only the arithmetic was wrong.
# Two rules: an edge that is COMPUTED is put back on the grid (nm), and a distance compared with a limit is
# AT the limit when it is within half a nanometre of it (below).  No verdict moves by more than that half
# nanometre: an overlap of 1 nm, or a gap 1 nm under its minimum, still fails.
HALF_NM = 5e-7                                      # mm


def nm(v):
    """A computed length in mm, on KiCad's 1 nm grid: the same double as that value typed."""
    return round(v, 6)


def below(v, limit):
    """v < limit at KiCad's resolution: a value within half a nanometre of the limit is AT it."""
    return v < limit - HALF_NM


def rgap(a, c):
    """Edge-to-edge distance between two rectangles; negative = overlap depth.
    A 5-tuple (x0, y0, x1, y1, "circle") is a circle given by its bounding box."""
    if len(a) == 5 or len(c) == 5:
        if len(a) == 5 and len(c) == 5:
            r1, r2 = (a[2] - a[0]) / 2, (c[2] - c[0]) / 2
            return math.dist(((a[0] + a[2]) / 2, (a[1] + a[3]) / 2), ((c[0] + c[2]) / 2, (c[1] + c[3]) / 2)) - r1 - r2
        circ, rect = (a, c) if len(a) == 5 else (c, a)
        cx, cy, r = (circ[0] + circ[2]) / 2, (circ[1] + circ[3]) / 2, (circ[2] - circ[0]) / 2
        nx, ny = min(max(cx, rect[0]), rect[2]), min(max(cy, rect[1]), rect[3])
        return math.dist((nx, ny), (cx, cy)) - r
    dx = max(c[0] - a[2], a[0] - c[2])
    dy = max(c[1] - a[3], a[1] - c[3])
    if dx < 0 and dy < 0:
        return max(dx, dy)
    return math.hypot(max(dx, 0), max(dy, 0))


def grow(b, g):
    return (b[0] - g, b[1] - g, b[2] + g, b[3] + g)


class RectGrid:
    """Rectangles (x0, y0, x1, y1) in a bucket grid: the ones near a box without a scan of them all.

    A rectangle is listed in every cell it reaches, so two that share a point share a cell:
    `near` and `hits` never miss an overlap, and decide it by the same comparisons rgap makes
    (rgap < 0 between two rectangles is exactly: they overlap on both axes)."""

    def __init__(self, rects, cell=1.0):
        self.rects, self.cell, self.cells = rects, cell, {}
        for i, r in enumerate(rects):
            for ix in range(int(r[0] // cell), int(r[2] // cell) + 1):
                for iy in range(int(r[1] // cell), int(r[3] // cell) + 1):
                    self.cells.setdefault((ix, iy), []).append(i)

    def near(self, b):
        """Indices of the rectangles that share a cell with the box (a superset of those that touch it)."""
        c, cells, out = self.cell, self.cells, set()
        for ix in range(int(b[0] // c), int(b[2] // c) + 1):
            for iy in range(int(b[1] // c), int(b[3] // c) + 1):
                got = cells.get((ix, iy))
                if got:
                    out.update(got)
        return out

    def hits(self, b, among):
        """Does the box overlap one of the rectangles whose index is in `among`?"""
        x0, y0, x1, y1 = b
        c, cells, rects = self.cell, self.cells, self.rects
        for ix in range(int(x0 // c), int(x1 // c) + 1):
            for iy in range(int(y0 // c), int(y1 // c) + 1):
                for i in cells.get((ix, iy), ()):
                    if i in among:
                        r = rects[i]
                        if r[0] < x1 and x0 < r[2] and r[1] < y1 and y0 < r[3]:
                            return True
        return False


class PointGrid:
    """Points in a bucket grid, for the distance from a place to the nearest of them.

    `nearest(x, y)` is exactly min(math.hypot(x - qx, y - qy) for qx, qy in pts): the same hypot
    on the same floats, asked only of the points in the rings of cells round the place, out to the
    ring past which no point can be nearer than the best found -- or of every point, once the
    rings have cost more cells than there are points (a few far targets: the plain scan is cheaper)."""

    def __init__(self, pts, cell=1.0):
        self.cell, self.cells, self.pts = cell, {}, [tuple(q) for q in pts]
        for q in pts:
            self.cells.setdefault((int(q[0] // cell), int(q[1] // cell)), []).append(q)
        ks = list(self.cells)
        self.span = (min(k[0] for k in ks), min(k[1] for k in ks), max(k[0] for k in ks), max(k[1] for k in ks))

    def nearest(self, x, y):
        c, cells, hypot = self.cell, self.cells, math.hypot
        n = len(self.pts)
        if n <= 8:
            return min(hypot(x - qx, y - qy) for qx, qy in self.pts)
        ix, iy = int(x // c), int(y // c)
        s = self.span
        last = max(ix - s[0], s[2] - ix, iy - s[1], s[3] - iy, 0)    # the ring that holds the farthest cell
        best, k = 1e300, 0
        while True:
            if k == 0:
                ring = ((ix, iy),)
            else:
                ring = [(i, iy - k) for i in range(ix - k, ix + k + 1)] + [(i, iy + k) for i in range(ix - k, ix + k + 1)] \
                    + [(ix - k, j) for j in range(iy - k + 1, iy + k)] + [(ix + k, j) for j in range(iy - k + 1, iy + k)]
            for key in ring:
                got = cells.get(key)
                if got:
                    for qx, qy in got:
                        h = hypot(x - qx, y - qy)
                        if h < best:
                            best = h
            # a point in ring k + 1 or beyond is at least k cells away
            if k >= last or best <= k * c - 1e-9:
                return best
            k += 1
            if (2 * k + 1) ** 2 > 4 * n:
                return min(hypot(x - qx, y - qy) for qx, qy in self.pts)


# ---------------------------------------------------------------------------
# board model
# ---------------------------------------------------------------------------

class Board:
    def __init__(self, board_dir):
        self.dir = board_dir
        self.pcb = boardsel.one_pcb(board_dir)
        self.pn = pn = pcbnew_module()
        with quiet_stderr():
            self.b = pn.LoadBoard(str(self.pcb))
        self.mm = pn.ToMM
        cfg = board_dir / "placement.json"
        self.cfg = json.loads(cfg.read_text()) if cfg.exists() else {}
        self.fps = {f.GetReference(): f for f in self.b.GetFootprints()}
        refs = [f.GetReference() for f in self.b.GetFootprints()]
        dup = sorted({r for r in refs if refs.count(r) > 1})
        if dup:
            die(f"{len(dup)} reference(s) are used by more than one footprint: {', '.join(dup)}. "
                "Every footprint needs its own (mounting holes left at 'REF**' included): "
                "one of each pair would be invisible to every check here.")
        self.nocrt = set()                    # footprints judged by their pads: no courtyard
        self.outline = self._outline()
        self.rings = self._rings()
        # each ring's segments once -- (x1, y1, x2, y2, dx, dy, dx^2 + dy^2) -- and the edge distance at
        # the centre of every EDGE_CELL cell asked about (edge_clear)
        self._segs = [[(x1, y1, x2, y2, x2 - x1, y2 - y1, (x2 - x1) * (x2 - x1) + (y2 - y1) * (y2 - y1))
                       for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1])] for pts in self.rings or []]
        self._edge_at = {}
        ds = self.b.GetDesignSettings()
        self.mask_exp = self.mm(ds.m_SolderMaskExpansion)
        self.silk_clr = self.mm(ds.m_SilkClearance)
        self.web = self.mm(ds.m_SolderMaskMinWidth)
        # the Board Setup minimums (board_setup.py types them from 14_fab.md)
        self.text_h = self.mm(ds.m_MinSilkTextHeight)
        self.text_t = self.mm(ds.m_MinSilkTextThickness)
        self.edge_clr = self.mm(ds.m_CopperEdgeClearance)
        self.clearance = self.mm(ds.m_MinClearance)
        self.hole_edge = self.cfg.get("hole_to_edge")       # None = not transcribed yet
        self.hole_to_hole = self.mm(ds.m_HoleToHoleMin)
        self.CRT = {"F": pn.F_CrtYd, "B": pn.B_CrtYd}
        self.SILK = {"F": pn.F_SilkS, "B": pn.B_SilkS}

    def _outline(self):
        pts = []
        for d in self.b.GetDrawings():
            if d.GetLayer() == self.pn.Edge_Cuts:
                bb, w = d.GetBoundingBox(), d.GetWidth() / 2
                pts += [(self.mm(bb.GetLeft() + w), self.mm(bb.GetTop() + w)),
                        (self.mm(bb.GetRight() - w), self.mm(bb.GetBottom() - w))]
        if not pts:
            die("no board outline on Edge.Cuts")
        return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))

    def _rings(self):
        """The real outline: [outer ring, hole, hole, ...], each a list of (x, y)
        mm, from KiCad's own outline builder (arcs become short segments). None
        when KiCad cannot close the outline -- the checks then fall back to its
        bounding box and say so."""
        pn = self.pn
        try:
            ps = pn.SHAPE_POLY_SET()
            with quiet_stderr():
                try:                                  # KiCad 10: (outlines, infer-if-necessary)
                    ok = self.b.GetBoardPolygonOutlines(ps, False)
                except TypeError:                     # older signature
                    ok = self.b.GetBoardPolygonOutlines(ps)
            if not ok or ps.OutlineCount() != 1:
                return None
            def ring(ch):
                return [(self.mm(ch.CPoint(i).x), self.mm(ch.CPoint(i).y)) for i in range(ch.PointCount())]
            rings = [ring(ps.Outline(0))] + [ring(ps.Hole(0, h)) for h in range(ps.HoleCount(0))]
            return rings if len(rings[0]) >= 3 else None
        except Exception:                                    # noqa: BLE001 -- API drift
            return None

    def on_board(self, x, y):
        """Is the point on board material (inside the outline, outside its cut-outs)?"""
        if not self.rings:
            o = self.outline
            return o[0] <= x <= o[2] and o[1] <= y <= o[3]

        def inside(segs):
            c = False
            for x1, y1, x2, y2, _dx, _dy, _l in segs:
                if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                    c = not c
            return c
        return inside(self._segs[0]) and not any(inside(h) for h in self._segs[1:])

    def edge_dist(self, x, y):
        """Distance from a point to the nearest board edge; negative off the board."""
        if not self.rings:
            o = self.outline
            return min(x - o[0], y - o[1], o[2] - x, o[3] - y)
        best, hypot = 1e9, math.hypot
        for segs in self._segs:
            for x1, y1, _x2, _y2, dx, dy, L in segs:
                if L == 0:
                    t = 0.0
                else:
                    t = ((x - x1) * dx + (y - y1) * dy) / L
                    t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
                h = hypot(x - x1 - t * dx, y - y1 - t * dy)
                if h < best:
                    best = h
        return best if self.on_board(x, y) else -best

    def box_edge_dist(self, bx):
        """Smallest edge distance over a box's corners and edge midpoints."""
        xm, ym = (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2
        return min(self.edge_dist(x, y) for x, y in
                   ((bx[0], bx[1]), (bx[2], bx[1]), (bx[2], bx[3]), (bx[0], bx[3]),
                    (xm, bx[1]), (xm, bx[3]), (bx[0], ym), (bx[2], ym)))

    EDGE_CELL = 0.5

    def edge_clear(self, bx, need):
        """box_edge_dist(bx) >= need, without the exact distances where a bound settles it.

        The edge distance is signed (negative off the board) and changes by at most the distance
        moved, so the value at the centre of the box's EDGE_CELL cell, less the farthest any point
        of the box can be from that centre, is a floor under all eight points box_edge_dist
        measures (and the same sum a ceiling over them).  Only a box within that reach of an edge
        pays for the exact test -- on a 300-part board `labels` asked for 6 million exact distances,
        47 % of its 100 s (am27 board1), and nearly every one was millimetres inside."""
        if self.rings:
            c = self.EDGE_CELL
            xm, ym = (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2
            key = (int(xm // c), int(ym // c))
            at = self._edge_at.get(key)
            if at is None:
                at = self._edge_at[key] = self.edge_dist((key[0] + 0.5) * c, (key[1] + 0.5) * c)
            reach = c * 0.7072 + math.hypot(bx[2] - bx[0], bx[3] - bx[1]) / 2 + 1e-9
            if at - reach >= need:
                return True
            if at + reach < need:
                return False
        return self.box_edge_dist(bx) >= need

    def box(self, bb):
        return (self.mm(bb.GetLeft()), self.mm(bb.GetTop()), self.mm(bb.GetRight()), self.mm(bb.GetBottom()))

    def side(self, f):
        return "B" if f.IsFlipped() else "F"

    def courtyard(self, f):
        """(side, box) with the 0.05 mm line's centreline as the edge, or None.
        The centreline is the line's bounding box less half the line: a float sum, so each edge is put
        back on the nanometre (nm) -- an edge on the grid is then the double a plan or a keep-out types."""
        s = self.side(f)
        items = [g for g in f.GraphicalItems() if g.GetLayer() == self.CRT[s]]
        if not items:
            # No courtyard (a test point, a fiducial): still an obstacle, by the
            # extent of its pads -- a part planned on top of it must not pass.
            pb = [self.box(p.GetBoundingBox()) for p in f.Pads()]
            if not pb:
                return None
            self.nocrt.add(f.GetReference())
            return (min(b[0] for b in pb), min(b[1] for b in pb),
                    max(b[2] for b in pb), max(b[3] for b in pb))
        cy = [g.GetBoundingBox() for g in items]
        box = (nm(min(self.mm(c.GetLeft()) for c in cy) + 0.025), nm(min(self.mm(c.GetTop()) for c in cy) + 0.025),
               nm(max(self.mm(c.GetRight()) for c in cy) - 0.025), nm(max(self.mm(c.GetBottom()) for c in cy) - 0.025))
        if len(items) == 1 and items[0].GetShape() == self.pn.SHAPE_T_CIRCLE:
            return box + ("circle",)
        return box

    def courtyard_rects(self, f):
        """The courtyard as rectangles that cover it EXACTLY, not its box.

        An angled connector's courtyard follows the part -- body on one side,
        pin field on the other, narrower -- and judging it by its bounding box
        claims the body's full length over bare legs.  A
        rectilinear polygon is cut into row strips on its own vertex grid; any
        other shape (a rect, a circle, a slanted polygon) falls back to its box,
        which is conservative -- but a circle is judged as the circle it is (a test point next to a part: its box claims corners the circle never reaches, and `auto`, which measures the circle, then places what `check` refuses)."""
        box = self.courtyard(f)
        if not box:
            return []
        if len(box) == 5:
            return [box]                 # a circle stays a circle (rgap measures it; auto does too)
        box = box[:4]
        s = self.side(f)
        items = [g for g in f.GraphicalItems() if g.GetLayer() == self.CRT[s]]
        if len(items) != 1 or items[0].GetShape() != self.pn.SHAPE_T_POLY:
            return [box]
        pts = [(self.mm(q.x), self.mm(q.y)) for q in items[0].GetPolyPoints()]
        if len(pts) < 4 or any(abs(a[0] - b[0]) > 1e-6 + HALF_NM and abs(a[1] - b[1]) > 1e-6 + HALF_NM
                               for a, b in zip(pts, pts[1:] + pts[:1])):
            return [box]

        def inside(x, y):
            c = False
            for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
                if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                    c = not c
            return c
        xs = sorted({nm(q[0]) for q in pts})        # the vertices' own nanometres: a strip edge is the polygon's
        ys = sorted({nm(q[1]) for q in pts})
        rects = []
        for j in range(len(ys) - 1):
            run = None
            for i in range(len(xs) - 1):
                if inside((xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2):
                    run = (run[0] if run else xs[i], xs[i + 1])
                elif run:
                    rects.append((run[0], ys[j], run[1], ys[j + 1]))
                    run = None
            if run:
                rects.append((run[0], ys[j], run[1], ys[j + 1]))
        return rects or [box]

    def placed(self):
        """Footprints whose courtyard overlaps the outline (a mounting hole's
        courtyard runs over the edge and is still an obstacle); parts parked
        outside the outline are not."""
        o = self.outline
        out = {}
        for r, f in self.fps.items():
            c = self.courtyard(f)
            if c and c[0] < o[2] and c[2] > o[0] and c[1] < o[3] and c[3] > o[1]:
                out[r] = f
        return out

    def pads(self, f):
        pn = self.pn
        out = []
        for p in f.Pads():
            cu = set()
            npth = p.GetAttribute() == pn.PAD_ATTRIB_NPTH
            big = max(p.GetSizeX(), p.GetSizeY()) > max(p.GetDrillSizeX(), p.GetDrillSizeY())
            if not npth or big:                      # a bare NPTH is a hole, not copper
                for lay in p.GetLayerSet().CuStack():
                    cu.add("F" if lay == pn.F_Cu else ("B" if lay == pn.B_Cu else "In"))
            hole = p.GetDrillSizeX() > 0
            try:
                circ = p.GetShape(pn.F_Cu) == pn.PAD_SHAPE_CIRCLE
            except TypeError:                        # KiCad < 9: one shape for every layer
                circ = p.GetShape() == pn.PAD_SHAPE_CIRCLE
            out.append(dict(num=p.GetNumber(), net=p.GetNetname(), cu=cu, hole=hole, circle=circ,
                            drill=self.mm(max(p.GetDrillSizeX(), p.GetDrillSizeY())) if hole else 0.0,
                            box=self.box(p.GetBoundingBox()), pos=(self.mm(p.GetPosition().x), self.mm(p.GetPosition().y))))
        return out

    def silk(self, f):
        s = self.side(f)
        return [self.box(g.GetBoundingBox()) for g in f.GraphicalItems()
                if g.GetLayer() == self.SILK[s] and "TEXT" not in g.GetClass()]

    def apply_moves(self, moves):
        pn = self.pn
        for r, m in moves.items():
            f = self.fps[r]
            want_b = len(m) > 3 and str(m[3]).upper().startswith("B")
            if want_b != f.IsFlipped():
                f.Flip(f.GetPosition(), pn.FLIP_DIRECTION_LEFT_RIGHT)
            f.SetPosition(pn.VECTOR2I(pn.FromMM(m[0]), pn.FromMM(m[1])))
            f.SetOrientationDegrees(m[2])


def board_dir_arg(s):
    """boardN, the folder name or a path; None = the folder you are in, else
    this session's board (tools/boardsel.py).

    boardsel resolves any path INSIDE a board's folder to that board's folder: a
    scratch copy kept under <board>/tmpWork/ is, to every pcbnew tool, the real
    board -- `route.py apply --board <board>/tmpWork/x/cp/<board>` wrote the real
    board (board1 R1 g3, 2026-11-20; ripped by its manifest).  A path that holds a
    board of its own and resolves to another folder is refused here."""
    path = boardsel.resolve(s)
    if s not in (None, "") and str(s).rstrip("/") not in boardsel.boards():
        given = Path(s).expanduser()
        given = (given if given.is_absolute() else Path.cwd() / given).resolve()
        if given.is_dir() and given != path.resolve() and any(given.glob("*.kicad_pcb")):
            die(f"--board {s} holds a board of its own but lies inside {path.name}/, which every tool "
                f"resolves it to: this would read and WRITE {path.name}/'s real board.  Keep a scratch "
                f"copy outside kicad_project/ (the session's scratchpad) and file only its results in "
                f"{path.name}/tmpWork/.")
    return path


# ---------------------------------------------------------------------------
# gaps
# ---------------------------------------------------------------------------

def cmd_gaps(a):
    B = Board(a.board)
    P = B.placed()
    info = {r: (B.side(f), B.courtyard(f)) for r, f in P.items()}
    only = set(a.refs.split(",")) if a.refs else None
    print(f"{len(P)} footprints on the board")
    for r in sorted(P, key=lambda r: (info[r][0], info[r][1][1], info[r][1][0])):
        if only and r not in only:
            continue
        s, A = info[r]
        best = {}
        for c, (s2, C) in info.items():
            if c == r or s2 != s:
                continue
            dx, dy = max(C[0] - A[2], A[0] - C[2]), max(C[1] - A[3], A[1] - C[3])
            if dy < 0:
                d = "R" if C[0] >= A[2] - 1e-6 else ("L" if C[2] <= A[0] + 1e-6 else None)
                if d and (d not in best or dx < best[d][1]):
                    best[d] = (c, dx)
            if dx < 0:
                d = "B" if C[1] >= A[3] - 1e-6 else ("T" if C[3] <= A[1] + 1e-6 else None)
                if d and (d not in best or dy < best[d][1]):
                    best[d] = (c, dy)
        f = P[r]
        pos = f.GetPosition()
        near = "  ".join(f"{d}:{best[d][0]}={best[d][1]:.2f}" for d in "LRTB" if d in best)
        print(f"{r:6} {s} ({B.mm(pos.x):7.2f},{B.mm(pos.y):7.2f},{f.GetOrientationDegrees():4.0f})  {near}")
    return 0


# ---------------------------------------------------------------------------
# check / apply
# ---------------------------------------------------------------------------

def keepout_hits(B, box, side="F", ref=None):
    """Names of the keep-outs the box ENTERS; a box that only touches one does not (strict tests).
    Box and limits are put on the nanometre first (nm): the limit is a sum, outline + rect, and a caller's
    box may be a shifted one (`auto`) -- at a touch the two are then equal doubles, never 1e-15 apart."""
    o = B.outline
    box = [nm(v) for v in box[:4]]
    hits = []
    for k in B.cfg.get("keepouts", []):
        if k.get("side", "F") not in (side, "both") or ref in k.get("allow", []):
            continue
        r = k["rect"]
        x0 = nm(o[0] + r[0]) if r[0] is not None else -1e9
        y0 = nm(o[1] + r[1]) if r[1] is not None else -1e9
        x1 = nm(o[0] + r[2]) if r[2] is not None else 1e9
        y1 = nm(o[1] + r[3]) if r[3] is not None else 1e9
        if box[0] < x1 and box[2] > x0 and box[1] < y1 and box[3] > y0:
            hits.append(k["name"])
    return hits


def snapshot(B, refs):
    out = {}
    for r in refs:
        f = B.fps[r]
        out[r] = dict(side=B.side(f), box=B.courtyard(f), rects=B.courtyard_rects(f),
                      pads=B.pads(f), silk=B.silk(f))
    return out


def mst(points):
    if len(points) < 2:
        return 0.0
    left, total = set(range(1, len(points))), 0.0
    dist = {i: math.dist(points[0], points[i]) for i in left}
    while left:
        i = min(left, key=dist.get)
        total += dist[i]
        left.remove(i)
        for j in left:
            dist[j] = min(dist[j], math.dist(points[i], points[j]))
    return total


def run_check(B, moves, verbose=True):
    unknown = [r for r in moves if r not in B.fps]
    if unknown:
        die(f"not on the board: {unknown}")
    if B.hole_edge is None:
        die("placement.json: 'hole_to_edge' is not set. Copy the hole-to-board-edge "
            "minimum from handoff/14_fab.md (mm); a missing row there is a QUESTIONS.md item.")
    if not B.rings:
        print("note: KiCad could not close the board outline; edge tests use its bounding box")
    before_all = set(B.placed())
    before = snapshot(B, before_all | set(moves))
    B.apply_moves(moves)
    refs = set(B.placed()) | set(moves)
    after = snapshot(B, refs)
    fixed = set(B.cfg.get("fixed", []))
    overhang = set(B.cfg.get("overhang", []))
    min_cy = B.cfg.get("min_courtyard_gap", 0.03)
    # a selector drawn as two stock parts on one shared pad (placement.json "shared_pad"):
    # their courtyards overlap by design, so that pair skips the courtyard test and must
    # instead prove the merge -- the shared-net pads coincide and the parts sit at 90 deg
    shared_pairs = {frozenset(s["refs"]): s for s in B.cfg.get("shared_pad", [])}
    # mask web between two openings, and never less than the copper clearance
    pad_min = max(B.web + 2 * B.mask_exp, B.clearance)
    fails = []
    for pair, s in shared_pairs.items():
        a, b = sorted(pair)
        if a in refs and b in refs and (a in moves or b in moves):
            A, Bp = after[a], after[b]
            pa = [p for p in A["pads"] if p["net"].split("/")[-1] == s["net"]]
            pb = [p for p in Bp["pads"] if p["net"].split("/")[-1] == s["net"]]
            if not pa or not pb or math.dist(pa[0]["pos"], pb[0]["pos"]) > 0.01 + HALF_NM:
                fails.append(f"SHARED PAD {a}/{b}: the {s['net']} pads do not coincide")
            if A["side"] != Bp["side"]:
                fails.append(f"SHARED PAD {a}/{b}: not on one side")
            ra = B.fps[a].GetOrientationDegrees() if hasattr(B, "fps") and a in B.fps else None
            rb = B.fps[b].GetOrientationDegrees() if hasattr(B, "fps") and b in B.fps else None
            if ra is not None and rb is not None and round((ra - rb) % 180) != 90:
                fails.append(f"SHARED PAD {a}/{b}: not at 90 degrees ({ra:g} / {rb:g})")
    for x, y in itertools.combinations(sorted(refs), 2):
        if x not in moves and y not in moves:
            continue
        X, Y = after[x], after[y]
        if frozenset((x, y)) in shared_pairs:
            pass                                         # overlapping courtyards by design
        elif X["box"] and Y["box"] and X["side"] == Y["side"]:
            g = min(rgap(a_, b_) for a_ in X["rects"] for b_ in Y["rects"])
            if below(g, min_cy):
                fails.append(f"COURTYARD {x}-{y} ({X['side']}) gap {g:.3f}")
        for p in X["pads"]:
            for q in Y["pads"]:
                if p["hole"] and q["hole"]:              # drilling: any nets, plated or not
                    hh = math.dist(p["pos"], q["pos"]) - p["drill"] / 2 - q["drill"] / 2
                    if below(hh, B.hole_to_hole):
                        fails.append(f"HOLES {x}.{p['num']} - {y}.{q['num']} {hh:.3f} < {B.hole_to_hole:g}")
                shared = (p["cu"] & q["cu"]) or (p["hole"] and q["cu"]) or (q["hole"] and p["cu"])
                if not shared or (p["net"] and p["net"] == q["net"]):
                    continue
                g = rgap(p["box"], q["box"])
                if below(g, pad_min):
                    fails.append(f"PADS {x}.{p['num']}({p['net'].split('/')[-1]}) - {y}.{q['num']}({q['net'].split('/')[-1]}) {g:.3f} < {pad_min:.2f}")
        for h_ref, c_ref in ((x, y), (y, x)):
            H, C = after[h_ref], after[c_ref]
            if C["box"]:
                for p in H["pads"]:
                    if p["hole"]:
                        hb = (p["pos"][0] - p["drill"] / 2, p["pos"][1] - p["drill"] / 2,
                              p["pos"][0] + p["drill"] / 2, p["pos"][1] + p["drill"] / 2)
                        if any(below(rgap(hb, cr), 0) for cr in C["rects"]):
                            fails.append(f"PTH {h_ref}.{p['num']} inside {c_ref}'s courtyard")
        for s_ref, p_ref in ((x, y), (y, x)):
            S, P = after[s_ref], after[p_ref]
            for s in S["silk"]:
                for q in P["pads"]:
                    on_side = S["side"] in q["cu"] or q["hole"]
                    if on_side and below(rgap(s, q["box"]), B.mask_exp + B.silk_clr):
                        fails.append(f"SILK {s_ref} mark over {p_ref}.{q['num']} mask opening "
                                     f"({rgap(s, q['box']) - B.mask_exp:.3f} < {B.silk_clr:g})")
    o = B.outline
    for r in moves:
        if r in fixed:
            continue
        X = after[r]
        if X["box"] is None or r in B.nocrt:
            fails.append(f"NO COURTYARD {r}")
            continue
        bx = X["box"]
        if r not in overhang and any(below(B.box_edge_dist(cr), 0) for cr in X["rects"]):
            fails.append(f"OUTLINE {r}: courtyard off the board (list it under 'overhang' if a connector's pins are meant to)")
        for p in X["pads"]:
            e = B.box_edge_dist(p["box"])
            if p["cu"] and below(e, B.edge_clr):
                fails.append(f"EDGE {r}.{p['num']} copper {e:.2f} mm from the edge (< {B.edge_clr:g})")
            if p["hole"]:
                cx, cy = p["pos"]
                he = B.edge_dist(cx, cy) - p["drill"] / 2
                if below(he, B.hole_edge):
                    fails.append(f"EDGE {r}.{p['num']} hole {he:.2f} mm from the edge (< {B.hole_edge:g})")
        hits = sorted({h for cr in X["rects"] for h in keepout_hits(B, cr, X["side"], r)})
        if hits:
            fails.append(f"KEEPOUT {r}: {', '.join(hits)}")
    # a moved part's pad over copper that is already on the board: a via or a track of ANOTHER net under it is a
    # short, and saving the board hides it -- pcbnew gives the touching copper the pad's net (board 1: R33's pad
    # moved onto a capacitor's ground via and its supply via; both came back as LED_PWR, DRC silent, and only the
    # via-link audit after the next group named one of them).  Judged at the larger of the two nets' NET-CLASS
    # clearances (KiCad's own rule), never below the board's minimum: judged at the minimum alone (0.0889), board 1's
    # R205 / R206 move (RGMII, SE_50 0.2032) passed with a pad 0.110 mm from a DRAM via, and the route.py check that
    # followed counted the hit as 'before'.  Custom rules (a channel's CK / DQS spacing) are not read: `drc` is theirs.
    mm_ = B.pn.ToMM
    ns_, clr_ = B.b.GetDesignSettings().m_NetSettings, {}

    def cls_clr(net):
        if net not in clr_:
            try:
                clr_[net] = mm_(ns_.GetNetClassByName(B.b.FindNet(net).GetNetClassName()).GetClearance())
            except Exception:
                clr_[net] = B.clearance
        return max(clr_[net], B.clearance)
    def seg_gap(shape, s_):
        """Edge gap from a track (ax, ay, ex, ey, half width) to a pad: a box, or a 5-tuple circle (rgap's)."""
        ax, ay, ex, ey, hw = s_

        def pt_seg(px, py):
            dx, dy = ex - ax, ey - ay
            L = dx * dx + dy * dy
            u = 0.0 if L == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L))
            return math.dist((px, py), (ax + u * dx, ay + u * dy))
        if len(shape) == 5:
            return pt_seg((shape[0] + shape[2]) / 2, (shape[1] + shape[3]) / 2) - (shape[2] - shape[0]) / 2 - hw
        x0, y0, x1, y1 = shape
        # the segment enters the box: clip it (Liang-Barsky) -- copper over copper
        t0, t1, dx, dy = 0.0, 1.0, ex - ax, ey - ay
        for pq, qq in ((-dx, ax - x0), (dx, x1 - ax), (-dy, ay - y0), (dy, y1 - ay)):
            if pq == 0:
                if qq < 0:
                    t0, t1 = 1.0, 0.0
                    break
            else:
                tt = qq / pq
                if pq < 0:
                    t0 = max(t0, tt)
                else:
                    t1 = min(t1, tt)
        if t0 <= t1:
            return -hw
        d = min([rgap((x0, y0, x1, y1), (px - 1e-9, py - 1e-9, px + 1e-9, py + 1e-9)) for px, py in ((ax, ay), (ex, ey))]
                + [pt_seg(cx, cy) for cx, cy in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))])
        return d - hw
    cu_items = []
    for t in B.b.GetTracks():
        if t.GetClass() == "PCB_VIA":
            q = t.GetPosition(); r_ = mm_(t.GetWidth(B.pn.F_Cu)) / 2
            cu_items.append((None, (mm_(q.x) - r_, mm_(q.y) - r_, mm_(q.x) + r_, mm_(q.y) + r_, "circle"), None,
                             t.GetNetname(), f"via at ({mm_(q.x):.3f}, {mm_(q.y):.3f})", t))
        else:                                           # a track; an arc is judged by its box, then KiCad
            a_, e_ = t.GetStart(), t.GetEnd(); w_ = mm_(t.GetWidth()) / 2
            cu_items.append((t.GetLayerName(), (min(mm_(a_.x), mm_(e_.x)) - w_, min(mm_(a_.y), mm_(e_.y)) - w_,
                                                max(mm_(a_.x), mm_(e_.x)) + w_, max(mm_(a_.y), mm_(e_.y)) + w_),
                             (mm_(a_.x), mm_(a_.y), mm_(e_.x), mm_(e_.y), w_) if t.GetClass() == "PCB_TRACK" else None,
                             t.GetNetname(), f"track on {t.GetLayerName()} at ({mm_(a_.x):.3f}, {mm_(a_.y):.3f})", t))
    def kicad_gap(pad, item, lay, need):
        """KiCad's own shapes (a round-rect pad's corners, a via's annulus on that layer): None when they keep
        `need`, else the gap to 0.005 mm (0 or less: touching)."""
        try:
            ps, qs = pad.GetEffectiveShape(lay), item.GetEffectiveShape(lay)
            if not ps.Collide(qs, B.pn.FromMM(need) - 1):
                return None
            if ps.Collide(qs, 0):
                return 0.0
            lo, hi = 0.0, need
            while hi - lo > 0.005:
                mid = (lo + hi) / 2
                lo, hi = (lo, mid) if ps.Collide(qs, B.pn.FromMM(mid)) else (mid, hi)
            return hi
        except Exception:
            return False                                   # no shape API: the estimate stands
    for r in moves:
        kpads = list(B.fps[r].Pads())
        for k_, p in enumerate(after[r]["pads"]):
            if not p["cu"]:
                continue
            lays = {"F": "F.Cu", "B": "B.Cu"}
            pl = {lays.get(c, c) for c in p["cu"]}
            pshape = p["box"] + ("circle",) if p.get("circle") else p["box"]
            for lay, bx_, seg_, net_, what, item in cu_items:
                if not ((lay is None or lay in pl or p["hole"]) and net_ != p["net"]):
                    continue
                need = max(cls_clr(net_), cls_clr(p["net"]))
                if not below(rgap(p["box"], bx_), need):          # the boxes are apart: so is the copper
                    continue
                # exact: a via is a circle, a track its segment (a diagonal track's box is larger than its copper),
                # a round pad (a test point) a circle; a rotated rectangle stays its box, the safe side
                gap_ = seg_gap(pshape, seg_) if seg_ else rgap(pshape, bx_)
                if below(gap_, need) and k_ < len(kpads):
                    # the last word is KiCad's: a round-rect 0402's corner clears a via the box says is 0.185 away
                    kl = item.GetLayer() if lay else (B.pn.B_Cu if "B.Cu" in pl and "F.Cu" not in pl else B.pn.F_Cu)
                    kg = kicad_gap(kpads[k_], item, kl, need)
                    gap_ = need if kg is None else (gap_ if kg is False else kg)
                if below(gap_, need):
                    tail = ("a short the save would rename" if below(gap_, B.clearance)
                            else "under the net classes' clearance")
                    fails.append(f"COPPER {r}.{p['num']}({p['net'].split('/')[-1] or 'no net'}) over a {what} of "
                                 f"{net_.split('/')[-1] or 'no net'}: gap {gap_:.3f} < {need:g} -- {tail}")
    ok = not fails
    for fl in fails:
        print(fl)
    near = sorted(B.nocrt & refs - set(moves))
    if near:
        print(f"note: no courtyard on {', '.join(near)} -- judged by their pads' extent")
    print("CHECKS PASS" if ok else f"CHECKS FAIL ({len(fails)})")
    if verbose:
        ignore = set(B.cfg.get("ignore_nets", []))
        nets = {}
        for r in moves:
            for p in after[r]["pads"]:
                if p["net"] and p["net"] not in ignore and not p["net"].startswith("unconnected"):
                    nets.setdefault(p["net"], None)
        rows = []
        for n in nets:
            pa = [p["pos"] for r in refs for p in after[r]["pads"] if p["net"] == n]
            pb = [p["pos"] for r in before if r in before_all for p in before[r]["pads"] if p["net"] == n]
            rows.append((n, len(pa), mst(pb), mst(pa)))
        if rows:
            print("net span on the board (MST of pad positions), before -> after [pads placed]:")
            for n, k, s0, s1 in sorted(rows, key=lambda t: -t[3])[:a_limit(B)]:
                print(f"  {n.split('/')[-1]:>18} {s0:6.1f} -> {s1:6.1f} mm  [{k}]")
        for name, members in B.cfg.get("groups", {}).items():
            m = [r for r in members if r in after and after[r]["box"] and r in moves]
            if not m:
                continue
            bx = [after[r]["box"] for r in m]
            e = (min(b[0] for b in bx), min(b[1] for b in bx), max(b[2] for b in bx), max(b[3] for b in bx))
            print(f"group {name}: {e[2]-e[0]:.2f} x {e[3]-e[1]:.2f} mm at ({e[0]:.2f},{e[1]:.2f})")
    return ok


def a_limit(B):
    return B.cfg.get("net_report_limit", 40)


def load_moves(path):
    moves = json.loads(Path(path).read_text())
    return {k: v for k, v in moves.items() if not k.startswith("_")}


def cmd_check(a):
    B = Board(a.board)
    return 0 if run_check(B, load_moves(a.moves)) else 1


def locks(pcb):
    return [p for p in (pcb.parent / f"~{pcb.name}.lck", pcb.parent / f"~{pcb.stem}.kicad_pro.lck") if p.exists()]


def kicad_alive():
    """is a kicad or kicad-cli process running (by its own name: never a pattern match on a command line)"""
    import os
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if open(f"/proc/{d}/comm").read().strip() in ("kicad", "kicad-cli", "pcbnew", "eeschema"):
                    return True
            except OSError:
                pass
    return False


def lock_msg(pcb):
    """what to say when a lock file is there: KiCad has it open, or the lock is STALE (a run that died after starting kicad-cli
    leaves ~<board>.kicad_pro.lck behind; board1's RV29 was refused twice with no KiCad running)"""
    held = ", ".join(p.name for p in locks(pcb))
    if kicad_alive():
        return f"KiCad has the board open ({held}); close it first"
    return (f"lock file {held} but no kicad / kicad-cli process is running: a STALE lock, left by a run that died -- "
            f"remove it (it is in your own board folder) and run again")


def cmd_apply(a):
    B = Board(a.board)
    held = locks(B.pcb)
    if held and not a.dry_run:
        die(f"KiCad has the board open ({', '.join(p.name for p in held)}); use Konnect set_component_placements, or close KiCad", 3)
    moves = load_moves(a.moves)
    if not run_check(B, moves, verbose=False):
        die("plan fails its checks; nothing written", 1)
    if a.dry_run:
        print("(dry run: the plan passes; nothing written)")
        return 0
    n0 = (len(B.b.GetFootprints()), len(B.b.GetTracks()), len(B.b.GetDrawings()))
    backup = B.pcb.with_suffix(".kicad_pcb.place-bak")
    shutil.copy2(B.pcb, backup)
    with quiet_stderr():
        ok = B.pn.SaveBoard(str(B.pcb), B.b)
    if not ok or n0 != (len(B.b.GetFootprints()), len(B.b.GetTracks()), len(B.b.GetDrawings())):
        shutil.copy2(backup, B.pcb)
        die("save failed or item counts moved; board restored", 4)
    C = Board(a.board)                    # read back what was saved
    bad = []
    for r, m in moves.items():
        f = C.fps[r]
        p = f.GetPosition()
        side = "B" if len(m) > 3 and str(m[3]).upper().startswith("B") else "F"
        if abs(C.mm(p.x) - m[0]) > 1e-4 or abs(C.mm(p.y) - m[1]) > 1e-4 or C.side(f) != side \
                or abs(((f.GetOrientationDegrees() - m[2]) + 180) % 360 - 180) > 1e-3:
            bad.append(r)
    if bad:
        shutil.copy2(backup, B.pcb)
        die(f"saved positions differ from the plan for {bad}; board restored", 4)
    print(f"applied {len(moves)} placements to {B.pcb.name} (read back and matched; previous copy {backup.name})")
    return 0


# ---------------------------------------------------------------------------
# sync
# ---------------------------------------------------------------------------

def cmd_sync(a):
    sys.path.insert(0, str(ROOT / "tools" / "fp"))
    import fp as FP
    B_dir = a.board
    pcb = boardsel.one_pcb(B_dir)
    pretties = sorted((B_dir / "lib").glob("*.pretty"))
    if not pretties:
        print("0 project-library footprints to compare (lib/ has no .pretty yet): nothing to differ")
        return 0
    if len(pretties) != 1:
        die("expected one lib/*.pretty")
    lib = pretties[0]
    stem = lib.name[:-len(".pretty")]
    tree = FP.raw_parse(pcb.read_text())
    G = ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly")
    PAD_INSTANCE = ("uuid", "net", "pinfunction", "pintype", "property")   # board-side, or never written on boards
    OWNED = ("exclude_from_bom", "exclude_from_pos_files", "dnp")          # set from the symbol by Update PCB
    FLIP_LAYER = lambda s: ("B." + s[2:] if s.startswith("F.") else ("F." + s[2:] if s.startswith("B.") else s))

    def r4(node):   # board geometry is whole nanometres: compare at 0.1 um
        if isinstance(node, list):
            return [r4(x) for x in node]
        try:
            return repr(round(float(node), 4) + 0.0)
        except ValueError:
            return node

    def mirror(node):
        """A library item as KiCad stores it on a back-side footprint: layers
        swapped, local y mirrored (KiCad flips top-bottom in the local frame)."""
        if not isinstance(node, list):
            return node
        out = [node[0]]
        for k in node[1:]:
            if isinstance(k, list) and k and k[0] in ("start", "end", "center", "mid", "at", "xy") and len(k) >= 3:
                v = [k[0], k[1], repr(-float(k[2]) + 0.0)] + k[3:]
                if k[0] == "at" and len(k) > 3:
                    v[3] = repr((-float(k[3])) % 360)
                out.append(v)
            elif isinstance(k, list) and k and k[0] in ("layer", "layers"):
                out.append([k[0]] + ['"%s"' % FLIP_LAYER(FP.rq(x)) if isinstance(x, str) else x for x in k[1:]])
            else:
                out.append(mirror(k))
        return out

    def norm(x):
        x = json.loads(json.dumps(x).replace('["type", "default"]', '["type", "solid"]'))
        if x[0] == "fp_rect":
            # KiCad stores a rect rotated off 90 degrees (or flipped) as a 4-point
            # polygon, and may swap its corners: compare every rect as its polygon
            st = next(k for k in x if isinstance(k, list) and k[0] == "start")
            en = next(k for k in x if isinstance(k, list) and k[0] == "end")
            x0, y0, x1, y1 = float(st[1]), float(st[2]), float(en[1]), float(en[2])
            pts = ["pts"] + [["xy", repr(a), repr(b)] for a, b in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            x = ["fp_poly", pts] + [k for k in x[1:] if not (isinstance(k, list) and k[0] in ("start", "end"))]
        s = r4(FP._norm([k for k in x if not (isinstance(k, list) and k and k[0] == "uuid")]))
        if x[0] == "fp_poly":
            pts = sorted(json.dumps(p) for p in s[1][1:])
            s[1] = [s[1][0]] + sorted(set(pts))
        return json.dumps(s)

    def padn(x, rot):
        x = [list(k) if isinstance(k, list) else k for k in x]
        for k in x:
            if isinstance(k, list) and k[0] == "at":
                ang = ((float(k[3]) if len(k) > 3 else 0.0) - rot) % 360
                k[:] = k[:3] + ([f"{ang:g}"] if 1e-6 < ang < 360 - 1e-6 else [])
        return json.dumps(r4(FP._norm([k for k in x if not (isinstance(k, list) and k and k[0] in PAD_INSTANCE)])))

    def graphics(node, layer):
        return sorted(norm(x) for x in node if isinstance(x, list) and x[0] in G and FP.rlayer(x) == layer)

    def pads(node, rot=0.0):
        return sorted(padn(x, rot) for x in node if isinstance(x, list) and x[0] == "pad")

    def attrs(node):
        at = next((k for k in node if isinstance(k, list) and k[0] == "attr"), ["attr"])
        return sorted(x for x in at[1:] if x not in OWNED)

    bad, n, nb = [], 0, 0
    for f in tree:
        if not (isinstance(f, list) and f[0] == "footprint"):
            continue
        libname, _, name = FP.rq(f[1]).partition(":")
        if libname != stem or not name:
            continue
        ref = next(FP.rq(k[2]) for k in f if isinstance(k, list) and k[0] == "property" and FP.rq(k[1]) == "Reference")
        path = lib / f"{name}.kicad_mod"
        if not path.exists():
            bad.append(f"{ref}: {name} is not in {lib.name}")
            continue
        L = FP.raw_parse(path.read_text())
        back = FP.rq(FP.rkid(f, "layer")[1]) == "B.Cu"
        if back:
            L = [mirror(k) if isinstance(k, list) and k and k[0] in G + ("pad",) else k for k in L]
            nb += 1
        n += 1
        at = next((k for k in f if isinstance(k, list) and k[0] == "at"), ["at", 0, 0])
        rot = float(at[3]) if len(at) > 3 else 0.0
        if pads(f, rot) != pads(L, 0.0 if not back else 0.0):
            bad.append(f"{ref} pads")
        if attrs(f) != attrs(L):
            bad.append(f"{ref} attr {attrs(f)} vs library {attrs(L)}")
        side = "B." if back else "F."
        for layer in ("SilkS", "CrtYd", "Fab"):
            if graphics(f, side + layer) != graphics(L, side + layer):
                bad.append(f"{ref} {side}{layer}")
    print(f"{n} {stem} footprints compared with the library ({nb} on the back): "
          + ("all identical" if not bad else "DIFFER: " + ", ".join(bad)))
    return 1 if bad else 0


# ---------------------------------------------------------------------------
# labels
# ---------------------------------------------------------------------------

def cmd_labels(a):
    B = Board(a.board)
    pn = B.pn
    pcb = B.pcb
    if not a.dry_run and locks(pcb):
        die(lock_msg(pcb), 3)
    H, T = B.text_h, B.text_t
    if H <= 0 or T <= 0:
        die("Board Setup has no silkscreen text minimums yet: run "
            "tools/board_setup/board_setup.py apply first (they come from 14_fab.md)")
    for f in B.fps.values():                      # every label to the fab's minimum
        r = f.Reference()
        r.SetTextSize(pn.VECTOR2I(pn.FromMM(H), pn.FromMM(H)))
        r.SetTextThickness(pn.FromMM(T))
    P = B.placed()
    hide = set(B.cfg.get("labels", {}).get("hide", []))
    # labels.own_nearest: references (fnmatch patterns, e.g. "TP*") whose label may NEVER sit nearer
    # another part's pad than its own -- a test point's label read off by a probe (board1 RV8.4);
    # every other label only pays for it (a hard rule there hides labels a dense board needs)
    import fnmatch
    strict_pats = B.cfg.get("labels", {}).get("own_nearest", [])
    strict = lambda ref: any(fnmatch.fnmatch(ref, pat) for pat in strict_pats)
    own_margin = float(B.cfg.get("labels", {}).get("own_margin", 0.5))
    own_center = float(B.cfg.get("labels", {}).get("own_center", 0.3))   # off its pad's axis, at most
    o = B.outline
    # labels.edge_min: a label's distance from Edge.Cuts (the outline AND every cut-out); default the
    # silk clearance.  A routed outline wanders by its tolerance, so a label 0.149 mm off a cut-out
    # can be nicked (board2 RV23.2): set it to the outline tolerance + the silk clearance
    e_min = float(B.cfg.get("labels", {}).get("edge_min", B.silk_clr))
    inner = (o[0] + e_min, o[1] + e_min, o[2] - e_min, o[3] - e_min)
    g_pad = B.mask_exp + B.silk_clr
    STEP, TOP = 0.25, 40
    clr = B.silk_clr
    clash = lambda p, q: rgap(p, q) < clr
    result, hidden = {}, sorted(r for r in P if r in hide)
    # every footprint's pads and side read from pcbnew ONCE: the loops below asked for all of them again
    # for every label (326 x 326 footprints on the harness's large board)
    pads_of = {r: B.pads(f) for r, f in B.fps.items()}
    side_of = {r: B.side(f) for r, f in B.fps.items()}
    ctr = lambda bb: ((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2)
    for side in ("F", "B"):
        # obstacles on this side: pads with copper here (or a hole), silk marks here,
        # every courtyard on this side (a label under a part is unreadable)
        obst, cyd = [], {}
        for r, f in B.fps.items():
            for p in pads_of[r]:
                if side in p["cu"] or p["hole"]:
                    obst.append(grow(p["box"], g_pad))
            if side_of[r] == side:
                obst += [grow(s, B.silk_clr) for s in B.silk(f)]
                # ... and its other silk text (a value, a note drawn in the footprint)
                obst += [grow(B.box(g.GetBoundingBox()), B.silk_clr) for g in f.GraphicalItems()
                         if g.GetLayer() == B.SILK[side] and "TEXT" in g.GetClass()]
                # GraphicalItems() holds no fields: a Value shown on the silk (board2's
                # BOOT / POWER) is one, and the designator landed on it
                obst += [grow(B.box(g.GetBoundingBox()), B.silk_clr) for g in f.GetFields()
                         if not g.IsReference() and g.IsVisible() and g.GetLayer() == B.SILK[side]]
                c = B.courtyard(f)
                if c:
                    cyd[r] = c[:4]
        # board-level silk on this side: logos, revision text, drawn lines
        obst += [grow(B.box(d.GetBoundingBox()), B.silk_clr) for d in B.b.GetDrawings()
                 if d.GetLayer() == B.SILK[side]]
        # vias: a tented via is a bump under the mask, and a designator printed over it breaks up
        # (board2 RV21.4 / RV22.6: 16 labels over the routing's vias). Labels move after routing.
        for t in B.b.GetTracks():
            if t.Type() == pn.PCB_VIA_T:
                obst.append(grow(B.box(t.GetBoundingBox()), B.silk_clr))
        todo = [r for r in P if r not in hide and side_of[r] == side and r in cyd]
        # bucket grids: the obstacles, the courtyards and this side's pads near a box, without a scan of all
        og = RectGrid(obst)
        cyd_refs = list(cyd)
        cg = RectGrid([cyd[q] for q in cyd_refs])
        side_pads = [(q, p["box"]) for q in B.fps if side_of[q] == side for p in pads_of[q]]
        pg = RectGrid([pb[:4] for _q, pb in side_pads])

        def text_box(ref, x, y, ang):
            ref.SetTextAngleDegrees(ang)
            ref.SetPosition(pn.VECTOR2I(pn.FromMM(x), pn.FromMM(y)))
            return B.box(ref.GetBoundingBox())

        cands = {}
        import collections
        why_ = collections.defaultdict(dict)
        for r in todo:
            ref = P[r].Reference()
            c = cyd[r]
            cx, cy = (c[0] + c[2]) / 2, (c[1] + c[3]) / 2
            # what a spot is tested against: the obstacles and courtyards within 6 mm of the part
            # (1e-6 on the query box: the grid must hand back everything the exact test keeps)
            near_obst = {i for i in og.near(grow(c, 6.0 + 1e-6)) if rgap(c, obst[i]) < 6.0}
            near_cyd = {i for i in cg.near(grow(c, 6.0 + 1e-6)) if rgap(c, cg.rects[i]) < 6.0}
            # a label reads as the part whose pad is nearest it: a spot nearer a
            # FOREIGN pad than any of its own pays heavily (board2 RV5.4 / RV6.1:
            # "SW2" printed over J7's pin 1, "C8" under C9's pad)
            own_p = [ctr(p["box"]) for p in pads_of[r]]
            for_p = [ctr(side_pads[i][1]) for i in sorted(pg.near(grow(c, 8.0 + 1e-6)))
                     if side_pads[i][0] != r and rgap(c, side_pads[i][1]) < 8.0]

            def own_by(sx, sy, m):
                if not own_p or not for_p:
                    return True
                return min(math.dist((sx, sy), q) for q in for_p) - min(math.dist((sx, sy), q) for q in own_p) >= m

            def foreign(sx, sy):
                if not own_p or not for_p:
                    return 0.0
                mine = min(math.dist((sx, sy), q) for q in own_p)
                theirs = min(math.dist((sx, sy), q) for q in for_p)
                return 50.0 + (mine - theirs) if theirs < mine else 0.0
            out = []
            for ang in (0, 90):
                w0 = text_box(ref, 0, 0, ang)
                tw, th = w0[2] - w0[0], w0[3] - w0[1]
                for d in [i * STEP + 0.05 for i in range(0, 9)]:
                    spots = []
                    n = int((c[2] - c[0] + tw) / 2 / STEP) + 2
                    spots += [(cx + k * STEP, c[1] - d - th / 2) for k in range(-n, n + 1)]
                    spots += [(cx + k * STEP, c[3] + d + th / 2) for k in range(-n, n + 1)]
                    n = int((c[3] - c[1] + th) / 2 / STEP) + 2
                    spots += [(c[0] - d - tw / 2, cy + k * STEP) for k in range(-n, n + 1)]
                    spots += [(c[2] + d + tw / 2, cy + k * STEP) for k in range(-n, n + 1)]
                    for sx, sy in spots:
                        bx = (sx - tw / 2, sy - th / 2, sx + tw / 2, sy + th / 2)
                        if bx[0] < inner[0] or bx[1] < inner[1] or bx[2] > inner[2] or bx[3] > inner[3] \
                                or not B.edge_clear(bx, e_min):
                            why_[r]["edge"] = why_[r].get("edge", 0) + 1
                            continue
                        if og.hits(bx, near_obst):
                            why_[r]["obst"] = why_[r].get("obst", 0) + 1
                            continue
                        if cg.hits(bx, near_cyd):
                            why_[r]["courtyard"] = why_[r].get("courtyard", 0) + 1
                            continue
                        # a label nearer a FOREIGN pad than its own is never placed: a probe set
                        # by it lands on the wrong part (board1 RV8.4: a row of test points at
                        # 2.13 mm took five labels by the clash count alone, the penalty outbid)
                        fo = foreign(sx, sy)
                        off = 0.0
                        if strict(r):
                            # a probe user must SEE whose label it is: its own pad by a plain margin
                            # (labels.own_margin, 0.5 mm), and the label over / under / beside its pad
                            # centre, not half-way to the next (board1 RV9.3)
                            if fo > 0 or not own_by(sx, sy, own_margin):
                                continue
                            off = min(abs(sx - q[0]) for q in own_p) if abs(sy - cy) > abs(sx - cx) \
                                else min(abs(sy - q[1]) for q in own_p)
                            if off > own_center:         # over / under / beside its pad, not between two
                                continue
                            off *= 2.0
                        out.append((math.dist((sx, sy), (cx, cy)) + (0.4 if ang else 0.0) + fo + off,
                                    ang, sx, sy, bx))
            out.sort(key=lambda t: t[0])
            cands[r] = out
            if os.environ.get("HW_LABEL_DEBUG") and strict(r):
                print("  label", r, len(out), "candidates; courtyard", [round(v, 2) for v in c], dict(why_[r]))

        # The greedy assignment.  feas[r]: r's spots that clash with no label placed so far, kept as the
        # labels are placed (a new label only strikes spots within the clearance of its own box) instead
        # of every spot being re-tested against every placed label on every turn.  A label's spots can
        # only clash with a box inside the hull of those spots grown by the clearance, so the hulls
        # (all of a label's spots; its first TOP) decide most pairs with four comparisons.
        def hull(ks):
            return (min(k[4][0] for k in ks), min(k[4][1] for k in ks),
                    max(k[4][2] for k in ks), max(k[4][3] for k in ks))

        def apart(h, bx):                       # no rectangle inside h is within the clearance of bx
            return h[0] - bx[2] >= clr or bx[0] - h[2] >= clr or h[1] - bx[3] >= clr or bx[1] - h[3] >= clr

        feas = {r: cands[r] for r in todo}
        top = {r: feas[r][:TOP] for r in todo}
        all_hull = {r: hull(feas[r]) for r in todo if feas[r]}
        top_hull = {r: hull(top[r]) for r in todo if top[r]}
        while todo:
            for r in [r for r in todo if not feas[r]]:
                if os.environ.get("HW_LABEL_DEBUG") and strict(r):
                    print("  lost", r, "first candidates", [[round(v, 2) for v in k[1:4]] for k in cands[r][:4]])
                hidden.append(r)
                todo.remove(r)
            if not todo:
                break
            # the own-nearest labels first: their spots are few, and a free label takes one for nothing
            r = min(todo, key=lambda r: (not strict(r), len(feas[r]), feas[r][0][0]))
            mine = top_hull[r]
            rivals = [q for q in todo if q != r and not apart(top_hull[q], mine)]
            best = best_key = None
            for k in top[r]:
                kb, n_clash, n_shut = k[4], 0, 0
                for q in rivals:
                    if apart(top_hull[q], kb):
                        continue
                    n = sum(1 for m in top[q] if clash(kb, m[4]))
                    n_clash += n
                    if n == len(top[q]):         # this spot would leave q none of its first TOP
                        n_shut += 1
                key = (n_clash + 100 * n_shut, k[0])
                if best is None or key < best_key:
                    best, best_key = k, key
            result[r] = best[1:4]
            if os.environ.get("HW_LABEL_DEBUG") and strict(r):
                print("  placed", r, [round(v, 2) for v in best[1:4]], [round(v, 2) for v in best[4]])
            todo.remove(r)
            took = best[4]
            for q in todo:
                if apart(all_hull[q], took):
                    continue
                kept = [k for k in feas[q] if not clash(k[4], took)]
                if len(kept) != len(feas[q]):
                    feas[q], top[q] = kept, kept[:TOP]
                    if kept:
                        top_hull[q] = hull(top[q])
    for r, (ang, sx, sy) in result.items():
        ref = P[r].Reference()
        ref.SetTextAngleDegrees(ang)
        ref.SetPosition(pn.VECTOR2I(pn.FromMM(sx), pn.FromMM(sy)))
        ref.SetVisible(True)
    for r in hidden:
        P[r].Reference().SetVisible(False)
    if a.dry_run and a.json:                     # the whole result, for a diff or a hash
        print(json.dumps({"placed": {r: list(result[r]) for r in sorted(result)}, "hidden": sorted(hidden)},
                         indent=1))
        return 0
    print(f"labels: {len(B.fps)} designators set to {H:g} mm / {T:g} mm stroke; "
          f"{len(result)} placed next to their part, {len(hidden)} hidden on silk "
          f"(still on Fab as ${{REFERENCE}}): {', '.join(sorted(hidden)) or '-'}")
    if a.dry_run:
        print("(dry run, nothing written)")
        return 0
    backup = pcb.with_suffix(".kicad_pcb.labels-bak")
    shutil.copy2(pcb, backup)
    with quiet_stderr():
        ok = pn.SaveBoard(str(pcb), B.b)
    if not ok:
        die(f"SaveBoard failed; {backup.name} holds the previous board", 4)
    print(f"saved {pcb.name} (previous copy: {backup.name})")
    return 0


# ---------------------------------------------------------------------------
# auto: place supporting parts next to what they connect to
# ---------------------------------------------------------------------------

def cmd_auto(a):
    """spec JSON:
      {"base": "plan.json" (optional: hand-placed parts applied first),
       "step": 0.1,
       "parts": [{"ref": "C306", "side": "F"|"B", "region": [x0, y0, x1, y1],
                  "rots": [0, 90, 180, 270], "pins": {"1": ["U3", "7"]},
                  "anchors": ["U3"], "weights": {"GND": 0.2}}, ...]}
    Parts are placed in order. Cost = sum over the part's pads of weight x
    distance to its target: an explicit pin, else the nearest pad of the same
    net on the anchor parts (or anywhere on the board). Candidates must pass
    the same courtyard / copper / silk / edge / keep-out rules as `check`.
    Writes <spec>.plan.json (base + new) for `check` and `apply`."""
    B = Board(a.board)
    spec = json.loads(Path(a.moves).read_text())
    pn = B.pn
    plan = {}
    if spec.get("base"):
        base_path = Path(spec["base"])
        if not base_path.is_absolute():
            base_path = Path(a.moves).parent / base_path
        plan.update(load_moves(base_path))
        B.apply_moves(plan)
    step = spec.get("step", 0.1)
    avoid = [tuple(v) for v in spec.get("avoid", [])]      # reserved areas (e.g. a BGA's dog-bone via field)
    fixed = set(B.cfg.get("fixed", []))
    overhang = set(B.cfg.get("overhang", []))
    min_cy = B.cfg.get("min_courtyard_gap", 0.03)
    pad_min = max(B.web + 2 * B.mask_exp, B.clearance)
    o = B.outline

    def geometry(f, side, rot):
        """courtyard, pads, silk of footprint f at (0, 0, rot) on side, relative."""
        if (side == "B") != f.IsFlipped():
            f.Flip(f.GetPosition(), pn.FLIP_DIRECTION_LEFT_RIGHT)
        f.SetPosition(pn.VECTOR2I(0, 0))
        f.SetOrientationDegrees(rot)
        return B.courtyard(f), B.pads(f), B.silk(f)

    def shift(bx, dx, dy):
        return (bx[0] + dx, bx[1] + dy, bx[2] + dx, bx[3] + dy)

    placed_info = {}
    for r, f in B.placed().items():
        placed_info[r] = dict(side=B.side(f), box=B.courtyard(f), pads=B.pads(f), silk=B.silk(f))

    missing = [it.get("ref") for it in spec.get("parts", []) if it.get("ref") not in B.fps]
    if missing:
        die(f"spec names parts that are not on the board: {missing}")
    homeless = []
    for item in spec["parts"]:
        r = item["ref"]
        f = B.fps[r]
        side = item.get("side", "F")
        rots = item.get("rots", [0, 90, 180, 270])
        region = item["region"]
        weights = dict(item.get("weights", {}))        # e.g. {"GND": 0.25}: a plane net pulls less
        anchors = item.get("anchors")
        others = {q: v for q, v in placed_info.items() if q != r}
        targets = {}
        geo = {}
        for rot in rots:
            geo[rot] = geometry(f, side, rot)
        for p in geo[rots[0]][1]:
            n = p["net"]
            if not n or n.startswith("unconnected"):
                continue
            pin = item.get("pins", {}).get(p["num"])
            if pin:
                q = placed_info.get(pin[0])
                pts = [pp["pos"] for pp in (q["pads"] if q else []) if pp["num"] == str(pin[1])]
            else:
                pool = [placed_info[q] for q in (anchors or others) if q in placed_info and q != r]
                pts = [pp["pos"] for v in pool for pp in v["pads"] if pp["net"] == n]
            if pts:
                # the nearest target from a bucket grid: the cost loop below asks it for every place
                # in the region, and a rail's pads under a BGA are hundreds of points
                targets[p["num"]] = (PointGrid(pts).nearest, weights.get(n.split("/")[-1], weights.get(n, 1.0)))
        # nearby obstacles only
        reach = grow(region, 12.0)
        near = {q: v for q, v in others.items() if v["box"] and rgap(v["box"], reach) < 0}
        near_avoid = [v for v in avoid if rgap(v, reach) < 0]
        # cost first for every candidate (cheap), legality only for the best ones
        best = []
        nx = int(round((region[2] - region[0]) / step)) + 1
        ny = int(round((region[3] - region[1]) / step)) + 1
        for rot in rots:
            cyr, padsr, silkr = geo[rot]
            if cyr is None:
                die(f"{r} has no courtyard")
            tp = [(p["pos"], targets[p["num"]]) for p in padsr if p["num"] in targets]
            for i in range(nx):
                x = region[0] + i * step
                for j in range(ny):
                    y = region[1] + j * step
                    cost = 0.0
                    for (px, py), (nearest, w) in tp:
                        cost += w * nearest(px + x, py + y)
                    best.append((cost, rot, x, y))
        best.sort()
        chosen = None
        for cost, rot, x, y in best:
            cyr, padsr, silkr = geo[rot]
            cb = shift(cyr, x, y)
            # check's own measure (the outline itself, not its bounding box), 1e-4 inside: a courtyard
            # flush with the edge passed here and failed check (board1 P50: TP100 at x 54.0, edge 55.0)
            if r not in overhang and r not in fixed and not B.edge_clear(cb, 1e-4):
                continue
            # 1e-4 over the minimum: `check` measures the courtyard's own rectangles, this the
            # shifted box -- a spot exactly at the gap rounds either way, and auto's output must pass check
            if any(v["side"] == side and rgap(cb, v["box"]) < min_cy + 1e-4 for v in near.values()):
                continue
            if any(rgap(cb, v) < 0 for v in near_avoid):
                continue
            pads_abs = [dict(p, box=shift(p["box"], x, y), pos=(p["pos"][0] + x, p["pos"][1] + y)) for p in padsr]
            silk_abs = [shift(s, x, y) for s in silkr]
            bad = False
            for p in pads_abs:
                pb = p["box"]
                if p["cu"] and min(pb[0] - o[0], pb[1] - o[1], o[2] - pb[2], o[3] - pb[3]) < B.edge_clr:
                    bad = True
                    break
            if bad or keepout_hits(B, cb, side, r):
                continue
            for q, v in near.items():
                for pp in v["pads"]:                     # a neighbour's plated hole inside this courtyard
                    if pp["hole"]:
                        hb = (pp["pos"][0] - pp["drill"] / 2, pp["pos"][1] - pp["drill"] / 2,
                              pp["pos"][0] + pp["drill"] / 2, pp["pos"][1] + pp["drill"] / 2)
                        if rgap(hb, cb) < 0:
                            bad = True
                            break
                if bad:
                    break
                for p in pads_abs:                       # this part's own holes inside a neighbour's courtyard
                    if p["hole"] and v["box"]:
                        hb = (p["pos"][0] - p["drill"] / 2, p["pos"][1] - p["drill"] / 2,
                              p["pos"][0] + p["drill"] / 2, p["pos"][1] + p["drill"] / 2)
                        if rgap(hb, v["box"]) < 0:
                            bad = True
                            break
                    for pp in v["pads"]:
                        shared = (p["cu"] & pp["cu"]) or (p["hole"] and pp["cu"]) or (pp["hole"] and p["cu"])
                        if shared and not (p["net"] and p["net"] == pp["net"]) and rgap(p["box"], pp["box"]) < pad_min:
                            bad = True
                            break
                        if p["hole"] and pp["hole"]:
                            hh = math.dist(p["pos"], pp["pos"]) - p["drill"] / 2 - pp["drill"] / 2
                            if hh < B.hole_to_hole:
                                bad = True
                                break
                    if bad:
                        break
                if bad:
                    break
                for s in silk_abs:
                    if any((side in pp["cu"] or pp["hole"]) and rgap(s, pp["box"]) < B.mask_exp + B.silk_clr for pp in v["pads"]):
                        bad = True
                        break
                if v["side"] == side:
                    for s in v["silk"]:
                        if any((v["side"] in p["cu"] or p["hole"]) and rgap(s, p["box"]) < B.mask_exp + B.silk_clr for p in pads_abs):
                            bad = True
                            break
                if bad:
                    break
            if not bad:
                chosen = (cost, rot, x, y, cb, pads_abs, silk_abs)
                break
        if chosen is None:
            print(f"{r}: NO legal spot in region {region}")
            homeless.append(r)
            continue
        cost, rot, x, y, cb, pads_abs, silk_abs = chosen
        x, y = round(x, 3), round(y, 3)
        plan[r] = [x, y, rot] + (["B"] if side == "B" else [])
        placed_info[r] = dict(side=side, box=cb, pads=pads_abs, silk=silk_abs)
        print(f"{r:6} -> ({x:7.2f},{y:7.2f},{rot:4}) {side}  cost {cost:6.2f}")
        # leave the footprint where it was chosen, for the next part's obstacles
        geometry(f, side, rot)
        f.SetPosition(pn.VECTOR2I(pn.FromMM(x), pn.FromMM(y)))
    out = Path(a.moves).with_suffix(".plan.json")
    out.write_text(json.dumps(plan, indent=1) + "\n")
    print(f"wrote {out} ({len(plan)} placements)"
          + (f"; NO spot for {', '.join(homeless)}" if homeless else ""))
    return 1 if homeless else 0


def cmd_park(a):
    """Move parts off the board (front side, on a grid east of the outline) so a
    re-placement starts from a clean floor. Parked parts are not 'placed', so no
    legality check applies to them; KiCad must be closed."""
    B = Board(a.board)
    if locks(B.pcb) and not a.dry_run:
        die(lock_msg(B.pcb), 3)
    keep = set((a.refs or "").split(",")) - {""}
    spec = json.loads(Path(a.moves).read_text()) if a.moves else {}
    keep |= set(spec.get("keep", []))
    # `fixed` parts (mounting holes) and locked footprints stay where they are
    keep |= set(B.cfg.get("fixed", [])) | {r for r, f in B.fps.items() if f.IsLocked()}
    o = B.outline
    n, y, row_h = 0, o[1], 0.0
    x = o[2] + 5.0
    for r, f in sorted(B.fps.items()):
        if r in keep:
            continue
        c = B.courtyard(f)
        if c and c[0] < o[2] + 10 and c[2] > o[0] - 10 and c[1] < o[3] + 10 and c[3] > o[1] - 10:
            if f.IsFlipped():
                f.Flip(f.GetPosition(), B.pn.FLIP_DIRECTION_LEFT_RIGHT)
            f.SetOrientationDegrees(0)
            c = B.courtyard(f)                      # its extent as it now lies
            pos = f.GetPosition()
            px, py = B.mm(pos.x), B.mm(pos.y)
            w, h = c[2] - c[0], c[3] - c[1]
            if n and n % 12 == 0:                   # next row, below the tallest part so far
                x, y, row_h = o[2] + 5.0, y + row_h + 1.0, 0.0
            # put the courtyard's own left/top edge at (x, y): the whole part clears the board
            f.SetPosition(B.pn.VECTOR2I(B.pn.FromMM(px + x - c[0]), B.pn.FromMM(py + y - c[1])))
            x, row_h = x + w + 1.0, max(row_h, h)
            n += 1
    if a.dry_run:
        print(f"(dry run) would park {n} footprints east of the board; {len(keep)} kept in place")
        return 0
    backup = B.pcb.with_suffix(".kicad_pcb.park-bak")
    shutil.copy2(B.pcb, backup)
    with quiet_stderr():
        ok = B.pn.SaveBoard(str(B.pcb), B.b)
    if not ok:
        die("SaveBoard failed", 4)
    print(f"parked {n} footprints east of the board, front side, rotation 0 ({len(keep)} kept in place)")
    return 0


def _walk(d):
    """Every (key, value) of a nested dict, depth first."""
    if isinstance(d, dict):
        for k, v in d.items():
            yield k, v
            yield from _walk(v)


def thin_silk(B):
    """Unfilled silk strokes narrower than the project's default silk line --
    the one `board_setup.py apply` sets from 14_fab's silkscreen row (KiCad's
    stock marks are 0.12; DRC tests only text). [(ref, own_lib, shape, width)]."""
    pn = B.pn
    floor = pn.ToMM(B.b.GetDesignSettings().GetLineThickness(pn.F_SilkS))
    stem = next((p.name[:-len(".pretty")] for p in (Path(B.pcb).parent / "lib").glob("*.pretty")), None)
    out = []
    for r, f in B.fps.items():
        own = str(f.GetFPID().GetLibNickname()) == stem
        for g in f.GraphicalItems():
            if g.GetLayer() in (pn.F_SilkS, pn.B_SilkS) and g.GetClass() == "PCB_SHAPE" \
                    and not g.IsAnyFill() and pn.ToMM(g.GetWidth()) < floor - 1e-6:
                out.append((r, own, g, pn.ToMM(g.GetWidth())))
    return floor, out


def near_silk(B):
    """Silk strokes nearer a pad of their OWN footprint than the silk clearance + the mask
    expansion (14_fab's "silk >= N mm off every pad", which board_setup types as clearance to
    the mask opening).  KiCad's DRC does not test a footprint's silk against its own pads, and
    KiCad's stock 0402 bars sit 0.085 mm off theirs (board2 RV23.1).  [(ref, own_lib, shape,
    gap, keep)]: keep is the longest stretch of a segment that clears every own pad, or None."""
    pn = B.pn
    need = B.silk_clr + B.mask_exp
    stem = next((p.name[:-len(".pretty")] for p in (Path(B.pcb).parent / "lib").glob("*.pretty")), None)
    out = []
    for r, f in B.fps.items():
        own = str(f.GetFPID().GetLibNickname()) == stem
        pads = {}                                        # copper layer -> [(polygon, its box in mm)], built once

        def pad_polys(cu):
            if cu not in pads:
                pads[cu] = []
                for p in f.Pads():
                    if p.IsOnLayer(cu):
                        s_ = pn.SHAPE_POLY_SET()
                        p.TransformShapeToPolygon(s_, cu, 0, pn.FromMM(0.002), pn.ERROR_OUTSIDE)
                        bb = s_.BBox()
                        pads[cu].append((s_, (pn.ToMM(bb.GetLeft()), pn.ToMM(bb.GetTop()),
                                              pn.ToMM(bb.GetRight()), pn.ToMM(bb.GetBottom()))))
            return pads[cu]
        for g in f.GraphicalItems():
            if g.GetLayer() not in (pn.F_SilkS, pn.B_SilkS) or g.GetClass() != "PCB_SHAPE":
                continue
            cu = pn.F_Cu if g.GetLayer() == pn.F_SilkS else pn.B_Cu
            boxed = pad_polys(cu)
            polys = [s_ for s_, _ in boxed]
            if not polys:
                continue
            w = pn.ToMM(g.GetWidth())
            if g.GetShape() != pn.SHAPE_T_SEGMENT:
                pts = [g.GetPosition()]
                sh = g.GetEffectiveShape()
                d = min(pn.ToMM(int(q.SquaredDistance(sh.Centre() if hasattr(sh, "Centre") else pts[0]) ** 0.5))
                        for q in polys) - w / 2
                if d < need - 1e-4:
                    out.append((r, own, g, d, None))
                continue
            a_, b_ = g.GetStart(), g.GetEnd()
            L = pn.ToMM(int(((b_.x - a_.x) ** 2 + (b_.y - a_.y) ** 2) ** 0.5))
            # Only a pad whose box comes within reach of the stroke's own box can fail a sample or
            # set the gap of a failing stroke: every other pad is at least `need` off all of it (a
            # pad lies inside its box, the stroke inside its own; 0.001 mm covers the rounding).
            # A BGA's outline was sampled against all its balls: 8 M distance calls of 8.4 M.
            x0, x1 = sorted((pn.ToMM(a_.x), pn.ToMM(b_.x)))
            y0, y1 = sorted((pn.ToMM(a_.y), pn.ToMM(b_.y)))
            reach = need + w / 2 + 1e-3
            polys = [s_ for s_, (l_, t_, r_, b2) in boxed
                     if math.hypot(max(l_ - x1, x0 - r_, 0.0), max(t_ - y1, y0 - b2, 0.0)) < reach]
            if not polys:
                continue
            n = max(2, int(L / 0.005))
            ok = []
            dmin = 1e9
            for k in range(n + 1):
                v = pn.VECTOR2I(int(a_.x + (b_.x - a_.x) * k / n), int(a_.y + (b_.y - a_.y) * k / n))
                d = min(pn.ToMM(int(q.SquaredDistance(v) ** 0.5)) for q in polys) - w / 2
                dmin = min(dmin, d)
                # the stroke's round end reaches w / 2 past its point along the segment as well
                ok.append(d >= need - 1e-4)
            if dmin >= need - 1e-4:
                continue
            best, run = None, None
            for k, o in enumerate(ok + [False]):
                if o and run is None:
                    run = k
                elif not o and run is not None:
                    if best is None or k - run > best[1] - best[0]:
                        best = (run, k - 1)
                    run = None
            keep = None
            if best:
                # pull each kept end back by w / 2 (its round cap) unless it is the stroke's own end
                k0, k1 = best
                t0 = k0 / n + (0 if k0 == 0 else (w / 2) / L)
                t1 = k1 / n - (0 if k1 == n else (w / 2) / L)
                if (t1 - t0) * L >= 2 * w:
                    keep = (pn.VECTOR2I(int(a_.x + (b_.x - a_.x) * t0), int(a_.y + (b_.y - a_.y) * t0)),
                            pn.VECTOR2I(int(a_.x + (b_.x - a_.x) * t1), int(a_.y + (b_.y - a_.y) * t1)))
            out.append((r, own, g, dmin, keep))
    return need, out


def cmd_silk(a):
    """Raise every unfilled silk stroke narrower than the project's default silk
    line (14_fab's, via board_setup) on the STOCK footprints the board carries
    (KiCad's chip R/C, which never enter the project library). A project-library
    footprint is fixed at the source -- `fp.py tidy <name> --silk-width W`, then
    refresh.py -- so `sync` stays exact; this refuses to touch one. KiCad closed."""
    B = Board(a.board)
    if locks(B.pcb) and not a.dry_run:
        die(lock_msg(B.pcb), 3)
    floor, thin = thin_silk(B)
    own = sorted({r for r, o, _, _ in thin if o})
    if own:
        die(f"project-library footprints with silk under {floor:g} mm: {', '.join(own)} -- "
            f"fp.py tidy <name> --silk-width {floor:g}, then refresh.py --layers SilkS", 2)
    for r, _, g, _ in thin:
        g.SetWidth(B.pn.FromMM(floor))
    print(f"{len(thin)} silk stroke(s) on {len({r for r, *_ in thin})} stock footprint(s) "
          f"raised to {floor:g} mm" + (" (dry run)" if a.dry_run else ""))
    # ... then every stroke nearer its own pads than 14_fab allows: trimmed to the longest stretch
    # that clears them, or dropped when that is shorter than twice its width (an 0402's bar
    # between its pads carries nothing) -- AFTER the widening, which grows a stroke toward them
    need, near = near_silk(B)
    own_n = sorted({r for r, o, *_ in near if o})
    if own_n:
        die(f"project-library footprints with silk under {need:g} mm off their own pads: {', '.join(own_n)} -- "
            f"fp.py tidy <name> --silk-drop / --silk-keep, then refresh.py --layers SilkS", 2)
    trimmed = dropped = 0
    for r, _, g, d, keep in near:
        if keep:
            g.SetStart(keep[0]); g.SetEnd(keep[1]); trimmed += 1
        else:
            g.GetParentFootprint().Remove(g); dropped += 1
    print(f"{len(near)} silk stroke(s) under {need:g} mm off their own pads on "
          f"{len({r for r, *_ in near})} stock footprint(s): {trimmed} trimmed, {dropped} dropped"
          + (" (dry run)" if a.dry_run else ""))
    if a.dry_run or not (thin or near):
        return 0
    # the stock footprints edited here now differ from KiCad's library copy, and DRC says so
    # (lib_footprint_mismatch): recorded in placement.json, which `drc` reads to set exactly
    # those aside -- the edit is this tool's, made for 14_fab's silk rule, and said once
    cfg_file = Path(B.pcb).parent / "placement.json"
    cfg = json.loads(cfg_file.read_text()) if cfg_file.exists() else {}
    ed = cfg.setdefault("silk_edited", {"refs": [], "why": "place.py silk: stock footprints' silk widened "
                                         "to 14_fab's line, or trimmed / dropped off their own pads; KiCad "
                                         "then reports lib_footprint_mismatch for them"})
    ed["refs"] = sorted(set(ed.get("refs", [])) | {r for r, *_ in near})
    cfg_file.write_text(json.dumps(cfg, indent=2) + "\n")
    backup = B.pcb.with_suffix(".kicad_pcb.silk-bak")
    shutil.copy2(B.pcb, backup)
    with quiet_stderr():
        B.pn.SaveBoard(str(B.pcb), B.b)
    print(f"saved {B.pcb.name} (previous copy: {backup.name}); now run `place.py drc`")
    return 0


def cmd_drc(a):
    """KiCad's own DRC WITH the schematic-parity test, summarised.

    ⚠ `kicad-cli pcb drc` only tests parity when given --schematic-parity. Without
    it the report's `schematic_parity` list is simply empty, which reads exactly
    like a pass -- and that is how pads left with no net by a scripted footprint
    swap go unnoticed until the router never connects them. Never run the bare
    command; run this.

    Board-only footprints listed under `fixed` in placement.json (the mounting
    holes) are expected as `extra_footprint` and do not fail the run. Anything
    else in the parity list exits 1."""
    board_dir = Path(a.board)
    pcb = boardsel.one_pcb(board_dir)
    if not pcb.with_suffix(".kicad_sch").exists():
        die(f"{pcb.with_suffix('.kicad_sch').name} is not beside the board: the parity test "
            "cannot run, and a run without it reads exactly like a pass", 4)
    import drccache
    d, msg = drccache.report(pcb, board_dir)
    if a.out and d is not None:                      # the whole report, item positions and all
        import json
        Path(a.out).write_text(json.dumps(d, indent=1))
        print(f"report: {a.out}")
    lines, rc = drc_summary(Board(a.board), d, msg)
    if rc == 4:
        die(lines[-1], 4)
    for ln in lines:
        print(ln)
    return rc


PLAN_BEGIN = "<!-- BEGIN handoff/fab.json -- generated by `place.py seed`; never edit these rows -->"
PLAN_END = "<!-- END handoff/fab.json -->"
CU = __import__("re").compile(r"^(F|B|In\d+)\.Cu$")


def plan_block(fab):
    """ROUTING_PLAN.md section 1's two tables, from fab.json."""
    L = [PLAN_BEGIN, "| layer | carries (14_fab.md) |", "|---|---|"]
    cu = [r for r in fab.get("stackup", []) if CU.match(str(r["layer"] or ""))]
    L += [f"| {r['layer']} | {r['carries'] or ''} |" for r in cu] or \
        ["| UNSET | 14_fab.md has no stackup for this board yet: a question, not a row to type |"]
    L += ["", "| class | nets | track | clearance | via drill / pad | note |", "|---|---|---|---|---|---|"]
    L += [f"| {c['class']} | {c['nets']} | {c['track'] if c['track'] is not None else 'UNSET'} | "
          f"{c['clearance'] if c['clearance'] is not None else 'UNSET'} | {c['via'] if c['via'] is not None else 'UNSET'} | "
          f"{c['note'] or ''} |" for c in fab.get("netclasses", [])]
    return "\n".join(L + [PLAN_END])


def cmd_seed(a):
    board = Path(a.board)
    hd = board / "handoff"
    cfg_p = board / "placement.json"
    cfg = json.loads(cfg_p.read_text()) if cfg_p.exists() else {"keepouts": []}
    said = []
    fp = hd / "floorplan.json"
    if fp.exists():
        zones = json.loads(fp.read_text()).get("zones", [])
        kos = cfg.setdefault("keepouts", [])
        seeded = set(cfg.get("seeded_zones", []))
        names = {z["name"] for z in zones}
        for k in [k for k in kos if k.get("from") == "handoff/floorplan.json" and k["name"] not in names]:
            kos.remove(k)
            said.append(f"keep-out {k['name']!r}: withdrawn by the handoff, removed")
        for z in zones:
            want = {"name": z["name"], "rect": z["rect"], "side": z.get("side", "F"), "allow": z.get("allow", []),
                    "note": (z.get("note", "") + (f" ({z['source']})" if z.get("source") else "")).strip(),
                    "from": "handoff/floorplan.json"}
            have = next((k for k in kos if k.get("name") == z["name"]), None)
            if have is None and z["name"] in seeded:
                said.append(f"keep-out {z['name']!r}: deleted here after it was seeded (its part placed) -- not put back")
            elif have is None:
                kos.append(want)
                said.append(f"keep-out {z['name']!r}: added")
            elif have.get("from") != "handoff/floorplan.json":
                said.append(f"keep-out {z['name']!r}: this board's own entry has that name -- left as it is")
            elif have != want:
                kos[kos.index(have)] = want
                said.append(f"keep-out {z['name']!r}: updated to the handoff's")
            seeded.add(z["name"])
        cfg["seeded_zones"] = sorted(seeded)
    else:
        said.append("handoff/floorplan.json: not published -- keep-outs untouched")
    fab_p = hd / "fab.json"
    fab = json.loads(fab_p.read_text()) if fab_p.exists() else None
    if fab:
        h = (fab.get("constraints", {}).get("Hole to board edge") or {}).get("value")
        try:
            h = float(h) if h is not None else None
        except ValueError:
            h = None
        if h is None:
            said.append("fab.json: hole to board edge is UNSET -- hole_to_edge left; that is a question")
        elif cfg.get("hole_to_edge") != h:
            said.append(f"hole_to_edge: {cfg.get('hole_to_edge')} -> {h:g} (fab.json, 14_fab.md)")
            cfg["hole_to_edge"] = h
        rp = board / "ROUTING_PLAN.md"
        if rp.exists():
            text = rp.read_text()
            blk = plan_block(fab)
            if PLAN_BEGIN in text and PLAN_END in text:
                i, j = text.index(PLAN_BEGIN), text.index(PLAN_END) + len(PLAN_END)
                new = text[:i] + blk + text[j:]
            else:
                m = __import__("re").search(r"(?m)^## 1\..*$", text)
                at = text.find("\n\n", m.end()) if m else len(text)
                new = text[:at] + "\n\n" + blk + "\n" + text[at:]
            if new != text:
                said.append("ROUTING_PLAN.md section 1: the layer and class tables written from fab.json")
                if not a.dry_run:
                    rp.write_text(new)
    else:
        said.append("handoff/fab.json: not published -- hole_to_edge and ROUTING_PLAN.md untouched")
    if not a.dry_run:
        cfg_p.write_text(json.dumps(cfg, indent=1) + "\n")
    for s_ in said:
        print(("(dry run) " if a.dry_run else "") + s_)
    return 0


def cmd_render(a):
    """kicad-cli's PDF of one side, cropped (pdfcrop.py) -- the picture the placement skill looks at."""
    import subprocess
    import tempfile
    import pdfcrop
    B = Board(a.board)
    s = a.side
    layers = f"{s}.Cu,{s}.SilkS,{s}.CrtYd,Edge.Cuts"
    if a.box:
        box = tuple(float(v) for v in a.box.split(","))
        if len(box) != 4:
            die("--box takes X0,Y0,X1,Y1")
    elif a.refs:
        boxes = []
        for r in a.refs.split(","):
            if r not in B.fps:
                die(f"--refs: {r} is not on the board")
            c = B.courtyard(B.fps[r]) or B.box(B.fps[r].GetBoundingBox())
            boxes.append(c[:4])
        m = a.margin
        box = (min(b[0] for b in boxes) - m, min(b[1] for b in boxes) - m,
               max(b[2] for b in boxes) + m, max(b[3] for b in boxes) + m)
    else:
        box = None                                    # the ink: the board and what is on it
    out = Path(a.out) if a.out else Path(a.board) / "placement" / f"render_{s}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        pdf = Path(td) / "side.pdf"
        r = subprocess.run(["kicad-cli", "pcb", "export", "pdf", "--layers", layers, "--mode-single",
                            "--black-and-white", "-o", str(pdf), str(B.pcb)], capture_output=True, text=True)
        if not pdf.exists():
            die(f"kicad-cli pcb export pdf failed: {r.stderr.strip()[-300:]}", 4)
        if not pdfcrop.raster(pdf, out, a.scale, box):
            return 1
    print(f"{out}" + (f"  (board mm {', '.join(f'{v:.2f}' for v in box)})" if box else "  (the whole board)"))
    return 0


def drc_summary(B, d, msg):
    """(lines, rc) of `place.py drc` for a loaded board, its DRC report and kicad-cli's
    output: rc 0 clean parity, 1 a parity problem or thin silk, 4 the test did not run
    (the reason is the last line).  `route.py audit` calls it in-process."""
    import collections
    if d is None:
        return [f"kicad-cli pcb drc failed: {msg.strip()[-300:]}"], 4
    # kicad-cli says on STDERR when it could not build the schematic netlist --
    # and then writes an EMPTY parity list, which is indistinguishable from a pass.
    if "parity" in msg.lower() and ("fail" in msg.lower() or "unable" in msg.lower()):
        return ["the schematic-parity test did NOT run: " + " ".join(msg.split())[-300:]
                + " -- fix the schematic (annotate, ERC), then re-run"], 4
    cfg_file = Path(B.pcb).parent / "placement.json"
    fixed = set((json.loads(cfg_file.read_text()) if cfg_file.exists() else {}).get("fixed", []))
    out = []
    edited = set((json.loads(cfg_file.read_text()) if cfg_file.exists() else {}).get("silk_edited", {}).get("refs", []))

    def set_aside(v):
        # a stock footprint `place.py silk` edited for 14_fab's silk rule differs from KiCad's copy
        refs = {i.get("description", "").split()[-1] for i in v.get("items", [])}
        return v["type"] == "lib_footprint_mismatch" and refs and refs <= edited
    aside = [v for v in d.get("violations", []) if set_aside(v)]
    viol = collections.Counter(v["type"] for v in d.get("violations", []) if not set_aside(v))
    # KiCad's report stops at 199 violations a test and 499 unconnected items: a count AT the limit is "at least",
    # stays the same whatever a group routes, and says nothing about it (board1's RV24.7: "as before" at the limit)
    capped = sorted(t for t, n in viol.items() if n >= 199)
    out.append(f"violations: {dict(viol) or 'none'}"
               + (f" ({len(aside)} lib_footprint_mismatch on footprints `place.py silk` edited -- "
                  f"placement.json 'silk_edited' -- set aside)" if aside else "")
               + (f" [{', '.join(capped)}: AT KiCad's report limit of 199 a test -- at least that many]" if capped else ""))
    n_unc = len(d.get('unconnected_items', []))
    out.append(f"unconnected: {n_unc}" + (" [AT KiCad's report limit of 499 -- at least that many; `route.py status` counts the open links, "
                                          "and a routed group is judged net by net]" if n_unc >= 499 else ""))
    bad = []
    for v in d.get("schematic_parity", []):
        who = " ".join(i.get("description", "") for i in v.get("items", []))
        ref = who.split()[-1] if who else "?"
        if v["type"] == "extra_footprint" and ref in fixed:
            continue
        bad.append(f"{v['type']}: {v['description'][:90]} [{ref}]")
    n_ok = len(d.get("schematic_parity", [])) - len(bad)
    out.append(f"schematic parity: {len(bad)} problem(s)"
               + (f" ({n_ok} board-only footprint(s) from placement.json 'fixed' ignored)" if n_ok else ""))
    out += ["  PARITY " + b for b in bad]
    # no silkscreen printed (14_fab's "Silkscreen line / text" row says "not used"): the footprints'
    # silk stays as the libraries have it and no silk stroke is judged
    try:
        fabj = json.loads((Path(B.pcb).parent / "handoff" / "fab.json").read_text())
        row = next((v for k, v in _walk(fabj) if k.lower().startswith("silkscreen line")), None)
        silk_off = isinstance(row, dict) and "not used" in str(row.get("value", "")).lower()
    except (OSError, ValueError):
        silk_off = False
    if silk_off:
        out.append("silk: not printed (14_fab: silkscreen not used) -- strokes not checked")
        return out, (1 if bad else 0)
    # silk line width: KiCad's DRC tests text thickness, never a stroke's width
    floor, thin = thin_silk(B)
    out.append(f"silk strokes under {floor:g} mm: {len(thin)}"
               + (f" on {', '.join(sorted({r for r, *_ in thin}))} -- `place.py silk` (stock) / "
                  f"`fp.py tidy --silk-width` (library)" if thin else ""))
    need, near = near_silk(B)
    out.append(f"silk strokes under {need:g} mm off their own pads: {len(near)}"
               + (f" on {', '.join(sorted({r for r, *_ in near}))} -- `place.py silk` (stock) / "
                  f"`fp.py tidy --silk-drop` (library)" if near else ""))
    return out, (1 if bad or thin or near else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["gaps", "check", "apply", "sync", "labels", "auto", "park", "drc", "silk",
                                        "render", "seed"])
    ap.add_argument("moves", nargs="?", help="check/apply: plan JSON")
    ap.add_argument("--board", help="boardN, the folder name or a path (default: the folder "
                    "you are in, else this session's board)")
    ap.add_argument("--refs", help="gaps: only these references; park: references to leave in place")
    ap.add_argument("--dry-run", action="store_true", help="apply / labels / park: write nothing")
    ap.add_argument("--json", action="store_true", help="labels --dry-run: print the result as JSON "
                    "({placed: {ref: [angle, x, y]}, hidden: [ref]}) instead of the summary")
    ap.add_argument("--side", choices=["F", "B"], default="F", help="render: the side to draw")
    ap.add_argument("--box", help="render: X0,Y0,X1,Y1 in board mm")
    ap.add_argument("--margin", type=float, default=2.0, help="render: mm round the --refs courtyards")
    ap.add_argument("--scale", type=float, default=6.0, help="render: pixels per PDF point")
    ap.add_argument("--out", help="render: the PNG to write; drc: also write the full DRC JSON report there")
    a = ap.parse_args()
    a.board = board_dir_arg(a.board)
    if a.moves:
        a.moves = str(boardsel.in_board(a.board, a.moves))    # as typed, else inside the board folder
    if a.dry_run and a.command not in ("apply", "labels", "park", "silk", "seed"):
        die(f"--dry-run has no meaning for {a.command} (it writes nothing anyway)")
    if a.json and not (a.command == "labels" and a.dry_run):
        die("--json goes with labels --dry-run")
    if a.command in ("check", "apply", "auto") and not a.moves:
        die(f"{a.command} needs a plan or spec file")
    sys.exit({"gaps": cmd_gaps, "check": cmd_check, "apply": cmd_apply, "sync": cmd_sync,
              "labels": cmd_labels, "auto": cmd_auto, "park": cmd_park, "drc": cmd_drc, "silk": cmd_silk,
              "render": cmd_render, "seed": cmd_seed}[a.command](a))


if __name__ == "__main__":
    main()
