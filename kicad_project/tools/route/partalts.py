#!/usr/bin/env python3
"""partalts.py -- every legal position of a part (and of a companion placed beside one of its pads), each with
its pads' joins to their own nets' copper and its moving ends: the ALTERNATIVES a sitesolve spec turns into a
part-move option group (`"one"` / `"atmost1"`, one option an alternative).

    tools/kpy tools/route/partalts.py --board COPY REF BOX OUT.json
        [--rots 0,90,180,270] [--sides F,B] [--step 0.1] [--path x0,y0,x1,y1]
        [--end NET,..] [--join NET,..] [--companion CREF:CPAD@PAD] [--creach 1.5]
        [--viabars SPEC.json] [--top 40] [--spacing 0.25] [--workers N] [--brute] [--no-lanes]

COPY is a scratch copy OUTSIDE kicad_project/ (a copy inside a board folder is that board to every tool).
BOX x0,y0,x1,y1: the part's origin is stepped over it (--step) for every rotation and side.

WHAT A POSITION MUST PASS (cheapest first; the rejection counts are printed by reason):
  outline (the courtyard inside), courtyard against every other part's of that side (placement.json
  min_courtyard_gap), placement.json keep-outs (sites.Bars, as place.py check), the exit lanes of
  routing/prelayout.json (sites.Lanes), the part's pad copper against every foreign item at the stricter
  class clearance (sites.PadCopper, pcbnew's own shapes), then each pad's net:
  * an END net (--end): the pad is left as a moving end -- a sitesolve key's end (its centre, its long axis);
  * a JOIN net (--join; default: every other connected net): the pad joins its own net's copper, in this
    order -- (1) a straight link on the pad's layer along an axis (then a 45) to its net's track, via or pad
    within --joinreach; (2) a new through via on the pad's axis (sites.World.via_free: every layer, the
    via-to-pad gap) that REACHES the net: inside a filled zone of the net on an inner layer, or a straight
    inner link <= 0.8 mm to that fill or to an inner track of the net; (3) an L of two axis legs <= 3 mm on
    the pad's layer to its net's copper.  A JOIN pad with none of the three kills the position, unless the
    net is --soft: then the pad becomes an end too.  Every new link keeps the clearance from foreign copper
    on its layer, from the part's (and companion's) pads of another net, and from the joins already chosen
    for that position (new vias at VIA + CLR c-c).
  * a COMPANION (--companion C126:1@5): the part's pad 5 gets C126 beside it -- C126's pad 1 centred on pad
    5's axis ray (0.05 mm steps out to --creach), every rotation of C126, on the part's side; C126 passes
    the same tests as the part (its courtyard also clear of the part's new one), the link pad 5 -> C126.1
    is one straight axis segment clear of foreign copper, and C126's other pads join as above.  The
    nearest legal companion (link length + its joins) is taken.  Unconnected pads are copper only.
  Polygons: every net-tied copper polygon (PCB_SHAPE poly with a net; outline less its holes) is fixed
  copper of its net on its layer -- a part or companion pad on that layer, a link on it, a new via (every
  layer) inside one of another net or nearer its edge than the clearance is refused, counted under
  "polygon NET LAYER" (part pads), "c_polygon NET LAYER" (companion) and, in the via rejections,
  "polygon NET LAYER" (a new via) and "link polygon NET LAYER" (a link).  A join onto a via ends at the
  via's CENTRE, on the pad's axis (or 45) ray, or that ray gives no join (vialink: a link off a via's
  centre is via-offset/via-angle, which route.py check fails).
  Via bars: --viabars SPEC (a netgroup / sitesolve spec): no new via inside its "fields" boxes or its
  "block" rects with "vias" (+0.2), no link through a "block" rect of that layer.

OUTPUT (the format of the sitesB board script alts.py, which this replaces, so mkspec_*.py read it
unchanged): {"ref", "total", "alts": [{at, rot, side, dpath, cost, layer, pads[{num, net, rect}],
sig{centre, axis}, rail{what, kind, via, segs}, ends[...], joins[...], companions[...]}], "attached",
"rejected", "timing"}.  `sig` is the first end, `rail` the first join (a 2-pin pull-up reads as before);
`joins` every join {pad, net, what, kind, via, segs[[a, b, width, layer]]}, `ends` every end {pad, net,
centre, axis, layer}, `companions` [{ref, at, rot, side, pads, link{segs}, joins, ends}].  `attached`:
the copper on the board touching the part's (and companion's) pads now -- the tracks with an end in a pad
and the vias at their other end -- for the spec to remove with the move.  cost = distance of the part's
origin to --path + every join's length (+ the companion's link and joins).  --top: the cheapest N a
rotation and side, at least --spacing apart.

PARALLEL.  The board is loaded and indexed once, then (side, rotation, column) tasks fan out over a fork
pool (--workers, default cores - 2, capped by memory, tools/par.py); results are merged in task order, so
the output is the serial one byte for byte.  Every obstacle query reads a grid index (0.5 mm cells) of the
pads, tracks and vias by layer; links are tested analytically (segment to segment, segment to rectangle),
not by points.  --brute: no index (every item every query) and no memo -- the reference the test compares.

TIMING (board1 R_LSJ r242 R102, box 28.5,8.5,37.5,16, 4 rotations x 2 sides, step 0.1): the board script
ran 4 x 1 core, 2 h 05 min each, and never finished (killed); this tool -- see tools/route/README.md.

Tests: tools/kpy tools/route/test_partalts.py (a synthetic board: index = brute force, parallel = serial).
"""
import argparse
import json
import math
import os
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "place"))
sys.path.insert(1, str(HERE))
sys.path.insert(2, str(HERE.parent))

LINKW = 0.1016
HW = LINKW / 2
INLINK = 0.8
LMAX = 3.0


# ------------------------------------------------------------------------------------------ geometry (no pcbnew)
def seg_dist(p, a, b):
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


def rect_dist(px, py, L, T, R, B):
    return math.hypot(max(L - px, 0.0, px - R), max(T - py, 0.0, py - B))


def _cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _segs_cross(a, b, c, d):
    d1, d2, d3, d4 = _cross(c, d, a), _cross(c, d, b), _cross(a, b, c), _cross(a, b, d)
    if ((d1 > 0 > d2) or (d1 < 0 < d2)) and ((d3 > 0 > d4) or (d3 < 0 < d4)):
        return True
    return False


def seg_seg(a, b, c, d):
    """distance between segments a-b and c-d (0 when they cross)"""
    if _segs_cross(a, b, c, d):
        return 0.0
    return min(seg_dist(a, c, d), seg_dist(b, c, d), seg_dist(c, a, b), seg_dist(d, a, b))


def seg_in_rect(a, b, r):
    """does segment a-b touch rect r = (L, T, R, B)? (Liang-Barsky clip)"""
    t0, t1 = 0.0, 1.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in ((-dx, a[0] - r[0]), (dx, r[2] - a[0]), (-dy, a[1] - r[1]), (dy, r[3] - a[1])):
        if p == 0:
            if q < 0:
                return False
        else:
            t = q / p
            if p < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
            if t0 > t1:
                return False
    return True


def seg_rect(a, b, r):
    """distance between segment a-b and rect r (0 inside / crossing): exact for a convex pair"""
    if seg_in_rect(a, b, r):
        return 0.0
    L, T, R, B = r
    return min(rect_dist(a[0], a[1], L, T, R, B), rect_dist(b[0], b[1], L, T, R, B),
               seg_dist((L, T), a, b), seg_dist((R, T), a, b), seg_dist((R, B), a, b), seg_dist((L, B), a, b))


def in_ring(x, y, pts):
    """ray parity: (x, y) inside the closed ring pts"""
    c, n = False, len(pts)
    for i in range(n):
        (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            c = not c
    return c


def poly_hit(net, layers, pts=(), segs=(), rects=(), r=0.0):
    """the first net-tied copper polygon of ANOTHER net on one of `layers` that new copper reaches -- points
    (x, y) of radius r (a via: every layer), segments (a, b) of half width HW, rects (L, T, R, B) -- inside
    it (outline less holes) or nearer its edge than the clearance; -> "NET LAYER" or None.  The polygons
    are fixed copper a count has to keep off (board1 R_LSJ r244 B1k: a C63_50 GND via in a +5V_IN F.Cu
    polygon passed partalts and sitesolve, failed route.py check)."""
    clr = C.clr
    for n, Ln, ring, holes, hw, bb in C.polys:
        if n == net or Ln not in layers:
            continue
        m = hw + clr + max(r, HW) + 1e-6
        near = [q for q in pts if bb[0] - m <= q[0] <= bb[2] + m and bb[1] - m <= q[1] <= bb[3] + m]
        nsg = [g for g in segs if min(g[0][0], g[1][0]) <= bb[2] + m and max(g[0][0], g[1][0]) >= bb[0] - m
               and min(g[0][1], g[1][1]) <= bb[3] + m and max(g[0][1], g[1][1]) >= bb[1] - m]
        nrc = [q for q in rects if q[0] <= bb[2] + m and q[2] >= bb[0] - m and q[1] <= bb[3] + m and q[3] >= bb[1] - m]
        if not (near or nsg or nrc):
            continue
        ins = lambda x, y: in_ring(x, y, ring) and not any(in_ring(x, y, h) for h in holes)
        if any(ins(*q) for q in near) or any(ins(*g[0]) or ins(*g[1]) for g in nsg) \
                or any(ins((q[0] + q[2]) / 2, (q[1] + q[3]) / 2) for q in nrc):
            return f"{n} {Ln}"
        for rg in [ring] + holes:
            for a, b in zip(rg, rg[1:] + rg[:1]):
                if any(seg_dist(q, a, b) - hw - r < clr for q in near) \
                        or any(seg_seg(g[0], g[1], a, b) - hw - HW < clr for g in nsg) \
                        or any(seg_rect(a, b, q) - hw < clr for q in nrc):
                    return f"{n} {Ln}"
    return None


def inrect(x, y, r, m=0.0):
    return r[0] - m <= x <= r[2] + m and r[1] - m <= y <= r[3] + m


class Grid:
    """items by 0.5 mm cell; query(box) -> the items whose box meets it, each once, in insertion order"""
    CELL = 0.5

    def __init__(self, items, boxf):
        self.items, self.g = items, {}
        c = self.CELL
        for i, it in enumerate(items):
            x0, y0, x1, y1 = boxf(it)
            for u in range(int(math.floor(x0 / c)), int(math.floor(x1 / c)) + 1):
                for v in range(int(math.floor(y0 / c)), int(math.floor(y1 / c)) + 1):
                    self.g.setdefault((u, v), []).append(i)

    def query(self, x0, y0, x1, y1):
        c, got = self.CELL, set()
        for u in range(int(math.floor(x0 / c)), int(math.floor(x1 / c)) + 1):
            for v in range(int(math.floor(y0 / c)), int(math.floor(y1 / c)) + 1):
                got.update(self.g.get((u, v), ()))
        return [self.items[i] for i in sorted(got)]


class Linear:
    """the brute-force index: every item, every query"""

    def __init__(self, items, boxf):
        self.items = items

    def query(self, *_box):
        return self.items


def _pbox(p):
    return p[1], p[2], p[3], p[4]


def _tbox(t):
    (a, b, w) = t[1], t[2], t[3]
    return min(a[0], b[0]) - w / 2, min(a[1], b[1]) - w / 2, max(a[0], b[0]) + w / 2, max(a[1], b[1]) + w / 2


def _vbox(v):
    return v[1] - v[3], v[2] - v[3], v[1] + v[3], v[2] + v[3]


class Geo:
    """the board's copper as plain data: pads (net, L, T, R, B) and tracks (net, a, b, w) by layer, vias
    (net, x, y, r) on every layer; queries through Grid (or Linear: --brute)."""

    def __init__(self, layers, vias, clr, brute=False):
        I = Linear if brute else Grid
        self.clr = clr
        self.L = {Ln: (I(d["pads"], _pbox), I(d["trks"], _tbox)) for Ln, d in layers.items()}
        self.raw = layers
        self.V = I(vias, _vbox)
        self.maxw = max([t[3] for d in layers.values() for t in d["trks"]] + [0.0])
        self.maxr = max([v[3] for v in vias] + [0.0])

    def link_ok(self, Ln, a, b, net, others=(), bars=(), newcu=()):
        """the straight link a-b (LINKW) on Ln keeps CLR from every FOREIGN pad, track and via, from the
        part's pads of another net (`others`), and from new copper of another net; enters no bar rect"""
        clr = self.clr
        m = HW + clr + max(self.maxw / 2, self.maxr) + 1e-6
        x0, y0, x1, y1 = min(a[0], b[0]) - m, min(a[1], b[1]) - m, max(a[0], b[0]) + m, max(a[1], b[1]) + m
        P, T = self.L[Ln]
        for p in P.query(x0, y0, x1, y1):
            if p[0] != net and seg_rect(a, b, p[1:5]) - HW < clr:
                return False
        for t in T.query(x0, y0, x1, y1):
            if t[0] != net and seg_seg(a, b, t[1], t[2]) - t[3] / 2 - HW < clr:
                return False
        for v in self.V.query(x0, y0, x1, y1):
            if v[0] != net and seg_dist((v[1], v[2]), a, b) - v[3] - HW < clr:
                return False
        for r in others:
            if seg_rect(a, b, r) - HW < clr:
                return False
        for r in bars:
            if seg_rect(a, b, r) <= HW:
                return False
        ph = poly_hit(net, (Ln,), segs=[(a, b)]) if getattr(C, "polys", None) else None
        if ph:
            C.phits["link polygon " + ph] += 1
            return False
        for c in newcu:
            if c[0] == net:
                continue
            if c[1] == "via":
                if seg_dist(c[2], a, b) - c[3] - HW < clr:
                    return False
            elif c[1] == Ln and seg_seg(a, b, c[2], c[3]) - c[4] / 2 - HW < clr:
                return False
        return True

    def own_items(self, Ln, net, x0, y0, x1, y1):
        P, T = self.L[Ln]
        return ([p for p in P.query(x0, y0, x1, y1) if p[0] == net],
                [t for t in T.query(x0, y0, x1, y1) if t[0] == net],
                [v for v in self.V.query(x0, y0, x1, y1) if v[0] == net])

    @staticmethod
    def on_own(x, y, own, Ln):
        pads, trks, vias = own
        for t in trks:
            if seg_dist((x, y), t[1], t[2]) <= t[3] / 2 - 0.005:
                return f"track {Ln}"
        for v in vias:
            if math.hypot(x - v[1], y - v[2]) <= v[3] - 0.005:
                return f"via ({v[1]!r},{v[2]!r})"
        for p in pads:
            if inrect(x, y, p[1:5], -0.005):
                return "pad"
        return None


# ------------------------------------------------------------------------------------------ the search
class Ctx:
    """everything a worker reads: built once in the parent, inherited by fork"""
    pass


C = Ctx()


def via_barred(x, y):
    return any(inrect(x, y, r, 0.2) for r in C.viabar)


def lbars(Ln):
    return C.lbar.get(Ln, ())


def join_link(rect, Ln, net, others, newcu):
    """(1): the nearest axis (then 45) point where the pad's straight link meets its own net's copper"""
    L, T, R, Bo = rect
    cx, cy = (L + R) / 2, (T + Bo) / 2
    jr = C.joinreach
    own = C.geo.own_items(Ln, net, cx - jr - 1, cy - jr - 1, cx + jr + 1, cy + jr + 1)
    if not any(own):
        return None
    best = None
    for dirs, tag in ((((1, 0), (-1, 0), (0, 1), (0, -1)), "axis"), (((1, 1), (1, -1), (-1, 1), (-1, -1)), "45")):
        for dx, dy in dirs:
            for i in range(1, int(jr / 0.01)):
                t = i * 0.01
                x, y = cx + dx * t, cy + dy * t
                if inrect(x, y, rect):
                    continue
                w = C.geo.on_own(x, y, own, Ln)
                if w and w.startswith("via ("):
                    # a link onto a via ends in its centre (vialink's judge: off the centre is via-offset /
                    # via-angle; board1 R_LSJ r244 C63_50 VDD_SOC ended 0.19 mm off its join via): the centre
                    # on this ray, or no join this way
                    vx, vy = (float(q) for q in w[5:-1].split(","))
                    tt = (vx - cx) * dx + (vy - cy) * dy
                    if abs((vx - cx) * dy - (vy - cy) * dx) / math.hypot(dx, dy) > 0.005 or tt <= 0:
                        break
                    x, y = cx + dx * tt / (dx * dx + dy * dy), cy + dy * tt / (dx * dx + dy * dy)
                if w:
                    if C.geo.link_ok(Ln, (cx, cy), (x, y), net, others, lbars(Ln), newcu):
                        d = math.hypot(x - cx, y - cy)
                        if best is None or (tag, d) < (best[3], best[0]):
                            best = (d, round(x, 3), round(y, 3), tag, "join " + w,
                                    [[[cx, cy], [round(x, 3), round(y, 3)], LINKW, Ln]], None)
                    break
        if best:
            return best
    return None


def rail_reach(x, y, net):
    """the via reaches its net: inside a fill of the net on an inner layer, or an inner straight link
    <= INLINK (clear on that layer) to the fill or to an inner track of the net.  -> (what, seg) or None"""
    key = (x, y, net)                     # exact: a rounded key answers a point with its neighbour's reach
    if not C.brute and key in C.reach_memo:
        return C.reach_memo[key]
    r = _rail_reach(x, y, net)
    if not C.brute:
        C.reach_memo[key] = r
    return r


def inside(k, F, u, v):
    """F.Contains, memoised on the point Contains is given (integer nm): the probes of neighbouring
    positions are the same points (the origins on --step, the probes on 0.02 from a pad centre), and
    SHAPE_POLY_SET.Contains on a board-sized fill is ~0.25 ms -- the whole search's time before this memo
    (board1 R102: 73 s a column, 2 s after).  The key IS the query: a key rounded coarser than nm (it was
    0.1 um) answers a point with its neighbour's Contains, so a result depended on which position a worker
    had searched before -- parallel != serial one run in two (test_partalts R1, 2026-12-10)."""
    import pcbnew
    q = pcbnew.VECTOR2I(pcbnew.FromMM(u), pcbnew.FromMM(v))
    if C.brute:
        return F.Contains(q)
    key = (k, q.x, q.y)
    r = C.cmemo.get(key)
    if r is None:
        r = C.cmemo[key] = F.Contains(q)
    return r


def fill_edges(k, F):
    """the fill's outline edges (outlines and holes) in a Grid, built once a fill"""
    g = C.edges.get(k)
    if g is None:
        import pcbnew
        e = []
        for i in range(F.OutlineCount()):
            chains = [F.COutline(i)] + [F.CHole(i, h) for h in range(F.HoleCount(i))]
            for ch in chains:
                m = ch.PointCount()
                pts = [(pcbnew.ToMM(ch.CPoint(j).x), pcbnew.ToMM(ch.CPoint(j).y)) for j in range(m)]
                e += [(pts[j], pts[(j + 1) % m]) for j in range(m) if pts[j] != pts[(j + 1) % m]]
        g = C.edges[k] = Grid(e, lambda q: (min(q[0][0], q[1][0]), min(q[0][1], q[1][1]),
                                            max(q[0][0], q[1][0]), max(q[0][1], q[1][1])))
    return g


def ray_inside(k, F, x, y, dx, dy, ts):
    """inside(F) at (x, y) + t (dx, dy) for each t, from ONE Contains (the start) and the outline's
    crossings along the ray (even-odd); a probe ON an edge, or an edge along the ray, asks Contains.
    The same answers as a Contains a probe (--brute does that), ~100x cheaper."""
    if C.brute:
        return [inside(k, F, x + dx * t, y + dy * t) for t in ts]
    T = max(ts)
    x1, y1 = x + dx * T, y + dy * T
    cr, degen = [], False
    for a, b in fill_edges(k, F).query(min(x, x1) - 1e-6, min(y, y1) - 1e-6, max(x, x1) + 1e-6, max(y, y1) + 1e-6):
        if dy == 0:                                    # ray along x at y
            pa, pb, qa, qb, c0 = a[1], b[1], a[0], b[0], x
            lv = y
        else:
            pa, pb, qa, qb, c0 = a[0], b[0], a[1], b[1], y
            lv = x
        if abs(pa - lv) < 1e-7 or abs(pb - lv) < 1e-7:
            if min(qa, qb) - 1e-7 <= max(c0, c0 + (dx or dy) * T) and max(qa, qb) + 1e-7 >= min(c0, c0 + (dx or dy) * T):
                degen = True
                break
            continue
        if (pa > lv) != (pb > lv):
            q = qa + (lv - pa) * (qb - qa) / (pb - pa)
            t = (q - c0) * (dx or dy)
            if abs(t) < 1e-7:                          # the start ON an edge: Contains decides it
                degen = True
                break
            if 0 <= t <= T + 1e-9:
                cr.append(t)
    if degen:
        return [inside(k, F, x + dx * t, y + dy * t) for t in ts]
    s0 = inside(k, F, x, y)
    cr.sort()
    out = []
    import bisect
    for t in ts:
        j = bisect.bisect_left(cr, t - 1e-7)
        if j < len(cr) and abs(cr[j] - t) < 1e-7:
            out.append(inside(k, F, x + dx * t, y + dy * t))
        else:
            out.append(s0 ^ (j % 2 == 1))
    return out


def _rail_reach(x, y, net):
    fills = C.fills.get(net, [])
    for k, (Ln, F) in enumerate(fills):
        if inside((net, k), F, x, y):
            return (f"{Ln} fill", None)
    n = int(INLINK / 0.02)
    for k, (Ln, F) in enumerate(fills):
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ins = ray_inside((net, k), F, x, y, dx, dy, [i * 0.02 for i in range(1, n + 1)] +
                             [i * 0.02 + 0.15 for i in range(1, n + 1)])
            for i in range(1, n + 1):
                u, v = x + dx * i * 0.02, y + dy * i * 0.02
                if ins[i - 1] and ins[n + i - 1]:
                    if C.geo.link_ok(Ln, (x, y), (u, v), net, (), lbars(Ln)):
                        return (f"{Ln} link {i * 0.02:.2f} to fill at ({u:.2f},{v:.2f})",
                                [[x, y], [round(u, 4), round(v, 4)], LINKW, Ln])
                    break
    best = None
    for Ln in C.inner:
        _P, T = C.geo.L[Ln]
        for t in T.query(x - INLINK - 1, y - INLINK - 1, x + INLINK + 1, y + INLINK + 1):
            if t[0] != net:
                continue
            p0, p1, w = t[1], t[2], t[3]
            d = seg_dist((x, y), p0, p1)
            if d <= w / 2:
                return (f"on {Ln} track", None)
            if d <= INLINK:
                dx, dy = p1[0] - p0[0], p1[1] - p0[1]
                L2 = dx * dx + dy * dy
                tt = 0 if L2 == 0 else max(0, min(1, ((x - p0[0]) * dx + (y - p0[1]) * dy) / L2))
                q = (p0[0] + tt * dx, p0[1] + tt * dy)
                if (best is None or d < best[0]) and C.geo.link_ok(Ln, (x, y), q, net, (), lbars(Ln)):
                    best = (d, f"{Ln} link {d:.2f} to trunk at ({q[0]:.2f},{q[1]:.2f})",
                            [[x, y], [round(q[0], 4), round(q[1], 4)], LINKW, Ln])
    return best and (best[1], best[2])


def newvia(rect, Ln, net, fullnet, others, newcu, vrej):
    """(2): a new through via on the pad's axis (then 45) that reaches the net"""
    import sites as S
    L, T, R, Bo = rect
    cx, cy = (L + R) / 2, (T + Bo) / 2
    for kind in ("axis", "45"):
        for d, x, y in S.World.candidates(rect, kind):
            if S.rect_dist(x, y, *rect) < S.OWN:
                vrej["own"] += 1
                continue
            if any(S.rect_dist(x, y, *r) - S.VIA / 2 < C.clr for r in others):
                vrej["otherpad"] += 1
                continue
            if via_barred(x, y):
                vrej["field"] += 1
                continue
            ph = poly_hit(net, C.cu, pts=[(x, y)], r=S.VIA / 2)
            if ph:
                vrej["polygon " + ph] += 1
                continue
            if any(c[1] == "via" and math.hypot(x - c[2][0], y - c[2][1]) < S.VIA + C.clr for c in newcu):
                vrej["newvia"] += 1
                continue
            reach = rail_reach(x, y, net)
            if not reach:
                vrej["noreach"] += 1
                continue
            ok = C.W.via_ok(x, y, net=net) if C.brute else C.W.via_free(x, y, net)
            if not ok:
                vrej["viafree"] += 1
                continue
            if any(c[1] != "via" and c[0] != net and seg_dist((x, y), c[2], c[3]) - c[4] / 2 - S.VIA / 2 < C.clr
                   for c in newcu):
                vrej["newtrack"] += 1
                continue
            if not C.geo.link_ok(Ln, (cx, cy), (x, y), net, others, lbars(Ln), newcu):
                vrej["link"] += 1
                continue
            if C.LN:
                k = C.LN.via_keys(x, y, fullnet, S.VIA / 2)
                if k and C.LN.shut({}, k):
                    vrej["lane"] += 1
                    continue
            segs = [[[cx, cy], [x, y], LINKW, Ln]] + ([reach[1]] if reach[1] else [])
            return (d, x, y, kind, "via " + reach[0], segs, [x, y])
    return None


def join_l(rect, Ln, net, others, newcu):
    """(3): an L of one or two axis legs <= LMAX on the pad's layer to its net's copper"""
    L, T, R, Bo = rect
    cx, cy = (L + R) / 2, (T + Bo) / 2
    pads, trks, vias = C.geo.own_items(Ln, net, cx - LMAX - 0.5, cy - LMAX - 0.5, cx + LMAX + 0.5, cy + LMAX + 0.5)
    tg = [(v[1], v[2], f"via ({v[1]:.3f},{v[2]:.3f})") for v in vias]
    for t in trks:
        p0, p1 = t[1], t[2]
        n = max(1, int(math.dist(p0, p1) / 0.1))
        tg += [(p0[0] + (p1[0] - p0[0]) * k / n, p0[1] + (p1[1] - p0[1]) * k / n, "track " + Ln) for k in range(n + 1)]
    tg += [((p[1] + p[3]) / 2, (p[2] + p[4]) / 2, "pad") for p in pads]
    tg = sorted(((abs(tx - cx) + abs(ty - cy), i, tx, ty, w) for i, (tx, ty, w) in enumerate(tg)))
    for dl, _i, tx, ty, what in tg:
        if dl > LMAX:
            break
        for cxy in ((tx, cy), (cx, ty)):
            legs = [l for l in (((cx, cy), cxy), (cxy, (tx, ty))) if math.dist(*l) > 1e-3]
            if all(C.geo.link_ok(Ln, l[0], l[1], net, others, lbars(Ln), newcu) for l in legs):
                return (dl, round(tx, 3), round(ty, 3), "L" if len(legs) > 1 else "axis",
                        f"join {what} by {Ln} track {dl:.2f} (corner {cxy[0]:.2f},{cxy[1]:.2f})",
                        [[list(l[0]), list(l[1]), LINKW, Ln] for l in legs], None)
    return None


def r4(v):
    return [round(q, 4) for q in v]


def do_joins(pads, Ln, newcu, vrej):
    """each pad of a JOIN / soft net joined; -> (joins, ends, cost) or None.  pads: [(num, net, full, rect)]"""
    joins, ends, cost = [], [], 0.0
    for k, (num, net, full, rect) in enumerate(pads):
        if net is None:
            continue
        if net in C.ends:
            ends.append(end_rec(num, net, rect, Ln))
            continue
        others = [p[3] for p in pads if p[1] != net]
        v = (join_link(rect, Ln, net, others, newcu) or newvia(rect, Ln, net, full, others, newcu, vrej)
             or join_l(rect, Ln, net, others, newcu))
        if v is None:
            if net in C.soft:
                ends.append(end_rec(num, net, rect, Ln))
                continue
            return None
        d, x, y, kind, what, segs, via = v
        segs = [[r4(s[0]), r4(s[1]), s[2], s[3]] for s in segs if math.dist(s[0], s[1]) > 1e-3]
        for s in segs:
            newcu.append((net, s[3], tuple(s[0]), tuple(s[1]), s[2]))
        if via:
            import sites as S
            newcu.append((net, "via", (via[0], via[1]), S.VIA / 2))
        joins.append(dict(pad=num, net=net, what=what, kind=kind, via=via, segs=segs, d=round(d, 3)))
        cost += d
    return joins, ends, cost


def end_rec(num, net, rect, Ln):
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    return dict(pad=num, net=net, centre=r4(((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)),
                axis="y" if h > w else "x", layer=Ln)


def geom(sd, rot, part):
    """the part's pads, courtyard and courtyard rects at rotation `rot`, relative to its origin"""
    return C.local[(part, sd)]["turn"][rot]


def court_ok(cc, crs, sd, mine=None):
    """-> rejection reason or None"""
    ol, gap = C.outline, C.gap
    if cc[0] < ol[0] or cc[1] < ol[1] or cc[2] > ol[2] or cc[3] > ol[3]:
        return "outline"
    for o in C.others_c[sd] + ([mine] if mine else []):
        if cc[0] < o[2] + gap and o[0] < cc[2] + gap and cc[1] < o[3] + gap and o[1] < cc[3] + gap:
            return "court"
    if C.BR[sd].hits(crs):
        return "keepout"
    return None


def lanes_shut(rects, pads, sd):
    if not C.LN:
        return False
    import sites as S
    held = {}
    for r, p in zip(rects, pads):
        if p[6]:
            S.Lanes.add(held, C.LN.pad_keys(r, p[6], sd))
    return bool(C.LN.shut({}, held))


def companion(sd, Ln, x, y, rects, pads, cc_main, newcu, vrej, rej):
    """the nearest legal companion beside the anchor pad; -> (record, cost) or None"""
    cref, cpad, apad = C.comp
    k = next(i for i, p in enumerate(pads) if p[4] == apad)
    ar = rects[k]
    acx, acy = (ar[0] + ar[2]) / 2, (ar[1] + ar[3]) / 2
    anet = pads[k][5]
    best = None
    for crot in C.crots:
        cl = geom(sd, crot, cref)
        cpads, cc0, ccrs = cl["pads"], cl["court"], cl["crs"]
        j = next(i for i, p in enumerate(cpads) if p[4] == cpad)
        pcx, pcy = (cpads[j][0] + cpads[j][2]) / 2, (cpads[j][1] + cpads[j][3]) / 2
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            for i in range(1, int(C.creach / 0.05) + 1):
                d = i * 0.05
                tx, ty = acx + dx * d, acy + dy * d
                ox, oy = round(tx - pcx, 4), round(ty - pcy, 4)
                crects = [(p[0] + ox, p[1] + oy, p[2] + ox, p[3] + oy) for p in cpads]
                if any(rect_gap(cr, r) < C.clr for cr, cp in zip(crects, cpads) for r, p in zip(rects, pads)
                       if not (cp[5] and cp[5] == p[5])):
                    rej["c_pad"] += 1
                    continue
                cc = (cc0[0] + ox, cc0[1] + oy, cc0[2] + ox, cc0[3] + oy)
                why = court_ok(cc, [(q[0] + ox, q[1] + oy, q[2] + ox, q[3] + oy) for q in ccrs], sd, cc_main)
                if why:
                    rej["c_" + why] += 1
                    continue
                if lanes_shut(crects, cpads, sd):
                    rej["c_lanes"] += 1
                    continue
                ph = next((h for h in (poly_hit(p[5], (Ln,), rects=[r]) for p, r in zip(cpads, crects)) if h), None)
                if ph:
                    rej["c_polygon " + ph] += 1
                    continue
                if best is not None and d >= best[1]:
                    break
                if not C.geo.link_ok(Ln, (acx, acy), (tx, ty), anet,
                                     [r for r, p in zip(rects + crects, list(pads) + list(cpads)) if p[5] != anet],
                                     lbars(Ln), newcu):
                    rej["c_link"] += 1
                    continue
                if C.PCc[sd].test(C.cps[(cref, sd)], ox, oy, crot):
                    rej["c_padcopper"] += 1
                    continue
                link = [r4((acx, acy)), r4((tx, ty)), LINKW, Ln]
                nc = list(newcu) + [(anet, Ln, tuple(link[0]), tuple(link[1]), LINKW)]
                jp = [(p[4], p[5] if p[5] and i2 != j else None, p[6], r) for i2, (p, r) in enumerate(zip(cpads, crects))]
                jp_all = jp + [(p[4], None, p[6], r) for p, r in zip(pads, rects)]
                # the companion's own joins see the part's pads (of another net) as others
                got = do_joins_with(jp, jp_all, Ln, nc, vrej)
                if got is None:
                    rej["c_join"] += 1
                    continue
                joins, ends, jc = got
                c = d + jc
                if best is None or c < best[1]:
                    best = (dict(ref=cref, at=[ox, oy], rot=crot, side=sd,
                                 pads=[dict(num=p[4], net=p[5], rect=r4(r)) for p, r in zip(cpads, crects)],
                                 link=dict(segs=[link]), joins=joins, ends=ends), c, nc)
                break
    return best


def rect_gap(a, b):
    return math.hypot(max(b[0] - a[2], a[0] - b[2], 0.0), max(b[1] - a[3], a[1] - b[3], 0.0))


def do_joins_with(jp, jp_all, Ln, newcu, vrej):
    """do_joins for the pads jp, `others` drawn from jp_all (every pad of the part and its companion)"""
    joins, ends, cost = [], [], 0.0
    for num, net, full, rect in jp:
        if net is None:
            continue
        if net in C.ends:
            ends.append(end_rec(num, net, rect, Ln))
            continue
        others = [q[3] for q in jp_all if q[1] != net and q[3] is not rect]
        v = (join_link(rect, Ln, net, others, newcu) or newvia(rect, Ln, net, full, others, newcu, vrej)
             or join_l(rect, Ln, net, others, newcu))
        if v is None:
            if net in C.soft:
                ends.append(end_rec(num, net, rect, Ln))
                continue
            return None
        d, x, y, kind, what, segs, via = v
        segs = [[r4(s[0]), r4(s[1]), s[2], s[3]] for s in segs if math.dist(s[0], s[1]) > 1e-3]
        for s in segs:
            newcu.append((net, s[3], tuple(s[0]), tuple(s[1]), s[2]))
        if via:
            import sites as S
            newcu.append((net, "via", (via[0], via[1]), S.VIA / 2))
        joins.append(dict(pad=num, net=net, what=what, kind=kind, via=via, segs=segs, d=round(d, 3)))
        cost += d
    return joins, ends, cost


def task(t):
    """one (side, rot, column): every y of that x.  -> (alts, rejections, via rejections)"""
    sd, rot, i = t
    rej, vrej = Counter(), Counter()
    C.phits = Counter()                        # links a polygon kills (Geo.link_ok), merged into vrej below
    out = []
    g = geom(sd, rot, C.ref)
    pads, c, crs = g["pads"], g["court"], g["crs"]
    Ln = "F.Cu" if sd == "F" else "B.Cu"
    x0, y0, x1, y1 = C.box
    x = round(x0 + i * C.step, 3)
    for j in range(int(round((y1 - y0) / C.step)) + 1):
        y = round(y0 + j * C.step, 3)
        cc = (c[0] + x, c[1] + y, c[2] + x, c[3] + y)
        why = court_ok(cc, [(q[0] + x, q[1] + y, q[2] + x, q[3] + y) for q in crs], sd)
        if why:
            rej[why] += 1
            continue
        rects = [(p[0] + x, p[1] + y, p[2] + x, p[3] + y) for p in pads]
        if lanes_shut(rects, pads, sd):
            rej["lanes"] += 1
            continue
        if C.PC[sd].test(C.cps[(C.ref, sd)], x, y, rot):
            rej["padcopper"] += 1
            continue
        ph = next((h for h in (poly_hit(p[5], (Ln,), rects=[r]) for p, r in zip(pads, rects)) if h), None)
        if ph:
            rej["polygon " + ph] += 1
            continue
        newcu = []
        anchor = C.comp[2] if C.comp else None
        jp = [(p[4], p[5] if p[5] and p[4] != anchor else None, p[6], r) for p, r in zip(pads, rects)]
        got = do_joins_with(jp, jp, Ln, newcu, vrej)
        if got is None:
            rej["nojoin"] += 1
            continue
        joins, ends, cost = got
        comps = []
        if C.comp:
            cb = companion(sd, Ln, x, y, rects, pads, cc, newcu, vrej, rej)
            if cb is None:
                rej["nocompanion"] += 1
                continue
            comps.append(cb[0])
            cost += cb[1]
        dpath = seg_dist((x, y), C.path[:2], C.path[2:]) if C.path else 0.0
        rec = dict(at=[x, y], rot=rot, side=sd, dpath=round(dpath, 3), cost=round(dpath + cost, 3), layer=Ln,
                   pads=[dict(num=p[4], net=p[5], rect=r4(r)) for p, r in zip(pads, rects)])
        if ends:
            e = ends[0]
            ax = e["axis"]
            if joins:                               # a 2-pin pull-up: the axis between its two pads (alts.py)
                rp = next(r for p, r in zip(pads, rects) if p[4] == joins[0]["pad"])
                rc = ((rp[0] + rp[2]) / 2, (rp[1] + rp[3]) / 2)
                ax = "x" if abs(e["centre"][0] - rc[0]) > abs(e["centre"][1] - rc[1]) else "y"
            rec["sig"] = dict(centre=e["centre"], axis=ax)
        if joins:
            j0 = joins[0]
            rec["rail"] = dict(what=j0["what"], kind=j0["kind"], via=j0["via"], segs=j0["segs"])
        rec.update(ends=ends, joins=joins, companions=comps)
        out.append(rec)
    vrej.update(C.phits)
    return out, rej, vrej


# ------------------------------------------------------------------------------------------ set-up (pcbnew)
def setup(a):
    import pcbnew
    import sites as S
    C.brute = a.brute
    C.reach_memo, C.cmemo, C.edges = {}, {}, {}
    B = S.make_board(Path(a.board))
    mm = B.mm
    S.configure(B, clr=a.clr, gates=getattr(B, "gates", None))
    C.clr = S.CLR
    C.LN = None if a.no_lanes else S.load_lanes(B)
    refs = [a.ref] + ([a.companion.split(":")[0]] if a.companion else [])
    for r in refs:
        if r not in B.fps:
            sys.exit(f"partalts: no footprint {r} on {a.board}")
    short = lambda n: n.split("/")[-1]
    C.attached = _attached(B, refs, short)
    gone = set() if a.keep_attached else {_akey(d) for d in C.attached}
    W = S.World(B, ignore=set(refs))
    if gone:                                   # the copper that moves with the part is no obstacle
        W.tracks = [t for t in W.tracks if ("track", t.net, r3(t[0]), r3(t[1])) not in gone
                    and ("track", t.net, r3(t[1]), r3(t[0])) not in gone]
        W.vias = [v for v in W.vias if ("via", v.net, r3(v[:2])) not in gone]
    W.lanes = C.LN
    C.W = W
    cu = [B.b.GetLayerName(l) for l in B.b.GetEnabledLayers().CuStack()]
    C.inner = [l for l in cu if l not in ("F.Cu", "B.Cu")]
    layers = {}
    for Ln in cu:
        Lid = B.b.GetLayerID(Ln)
        pads, trks = [], []
        for ref, fp in B.fps.items():
            if ref in refs:
                continue
            for p in fp.Pads():
                if p.IsOnLayer(Lid) and p.IsOnCopperLayer():
                    bb = p.GetBoundingBox()
                    pads.append((short(p.GetNetname()), mm(bb.GetLeft()), mm(bb.GetTop()), mm(bb.GetRight()), mm(bb.GetBottom())))
        for t in B.b.GetTracks():
            if t.Type() != pcbnew.PCB_VIA_T and t.GetLayer() == Lid:
                tr = (short(t.GetNetname()), (mm(t.GetStart().x), mm(t.GetStart().y)),
                      (mm(t.GetEnd().x), mm(t.GetEnd().y)), mm(t.GetWidth()))
                if ("track", tr[0], r3(tr[1]), r3(tr[2])) not in gone:
                    trks.append(tr)
        layers[Ln] = dict(pads=pads, trks=trks)
    vias = [(short(t.GetNetname()), mm(t.GetPosition().x), mm(t.GetPosition().y), mm(t.GetBoundingBox().GetWidth()) / 2)
            for t in B.b.GetTracks() if t.Type() == pcbnew.PCB_VIA_T
            and ("via", short(t.GetNetname()), r3((mm(t.GetPosition().x), mm(t.GetPosition().y)))) not in gone]
    C.geo = Geo(layers, vias, C.clr, brute=a.brute)
    C.cu, C.phits = cu, Counter()
    # every net-tied copper polygon (outlines and holes): fixed copper of its net on its layer (poly_hit)
    C.polys = []
    for d in B.b.GetDrawings():
        if d.GetClass() != "PCB_SHAPE" or d.GetNetCode() <= 0 or not d.IsOnCopperLayer() \
                or d.GetShape() != pcbnew.SHAPE_T_POLY:
            continue
        ps = d.GetPolyShape()
        for oi in range(ps.OutlineCount()):
            ring = lambda ch: [(mm(ch.CPoint(k).x), mm(ch.CPoint(k).y)) for k in range(ch.PointCount())]
            o = ring(ps.Outline(oi))
            if not o:
                continue
            C.polys.append((short(d.GetNetname()), B.b.GetLayerName(d.GetLayer()), o,
                            [ring(ps.Hole(oi, h)) for h in range(ps.HoleCount(oi))], mm(d.GetWidth()) / 2,
                            (min(q[0] for q in o), min(q[1] for q in o), max(q[0] for q in o), max(q[1] for q in o))))
    C.fills = {}
    for z in B.b.Zones():
        if z.GetIsRuleArea():
            continue
        for Ln in C.inner:
            Lid = B.b.GetLayerID(Ln)
            if z.IsOnLayer(Lid):
                C.fills.setdefault(short(z.GetNetname()), []).append((Ln, z.GetFilledPolysList(Lid)))
    # via bars from a spec
    C.viabar, C.lbar = [], {}
    if a.viabars:
        spec = json.loads(Path(a.viabars).read_text())
        C.viabar = [fl["box"] for fl in spec.get("fields", [])] + [bk["rect"] for bk in spec.get("block", []) if bk.get("vias")]
        for bk in spec.get("block", []):
            for L in bk.get("layers") or []:
                C.lbar.setdefault(L, []).append(bk["rect"])
    C.outline, C.gap = B.outline, B.cfg.get("min_courtyard_gap", 0.03)
    C.others_c = {sd: [o for r, o in W.court.items() if r not in refs and W.side[r] == sd] for sd in ("F", "B")}
    C.BR = {sd: S.Bars(B, a.ref, sd, True, [], []) for sd in ("F", "B")}
    # pad copper, the moved refs' old pads not counted as obstacles
    C.PC, C.PCc = {}, {}
    for sd in ("F", "B"):
        C.PC[sd] = _padcopper(S, B, a.ref, refs, gone, short)
        if a.companion:
            C.PCc[sd] = _padcopper(S, B, refs[1], refs, gone, short)
    # local geometry per part and side, turned per rotation; checked against pcbnew's own placement
    C.local, C.cps = {}, {}
    rots = [float(v) for v in a.rots.split(",")]
    C.crots = [float(v) for v in a.crots.split(",")]
    for part, rr in ((a.ref, rots),) + (((refs[1], C.crots),) if a.companion else ()):
        f = B.fps[part]
        pos = (mm(f.GetPosition().x), mm(f.GetPosition().y))
        for sd in a.sides.split(","):
            cp = S.part_copy(B, f, sd)
            g = f if sd == B.side(f) else cp
            r0 = g.GetOrientationDegrees()
            local = []
            for p in g.Pads():
                if not p.IsOnCopperLayer():
                    continue
                bb = p.GetBoundingBox()
                n = short(p.GetNetname())
                conn = p.GetNetCode() > 0 and not n.startswith("unconnected-")
                local.append((mm(bb.GetLeft()) - pos[0], mm(bb.GetTop()) - pos[1], mm(bb.GetRight()) - pos[0],
                              mm(bb.GetBottom()) - pos[1], p.GetNumber(), n if conn else None, p.GetNetname() if conn else None))
            court = B.courtyard(g)[:4]
            lc = (court[0] - pos[0], court[1] - pos[1], court[2] - pos[0], court[3] - pos[1])
            lcr = [(q[0] - pos[0], q[1] - pos[1], q[2] - pos[0], q[3] - pos[1]) for q in B.courtyard_rects(g)]
            turn = {}
            for rot in rr:
                dt = (rot - r0) % 360
                turn[rot] = dict(pads=[S.turn_rect(r, dt) for r in local], court=S.turn_rect(lc, dt)[:4],
                                 crs=[S.turn_rect(q, dt)[:4] for q in lcr])
                _selfcheck(B, cp, rot, turn[rot]["pads"], part, sd)
            C.local[(part, sd)] = dict(turn=turn)
            C.cps[(part, sd)] = cp
    return B


def r3(p):
    return (round(p[0], 3), round(p[1], 3))


def _akey(d):
    return ("track", d["net"], r3(d["a"]), r3(d["b"])) if d["kind"] == "track" else ("via", d["net"], r3(d["at"]))


def _padcopper(S, B, ref, refs, gone, short):
    """sites.PadCopper without the other moved part's pads and without the copper that moves with them"""
    pc = S.PadCopper(B, ref)
    drop = tuple(f"pad {r}." for r in refs if r != ref)
    mm = B.mm

    def keep(it):
        if drop and str(it[1]).startswith(drop):
            return False
        if gone and it[1] in ("track", "via"):
            o, n = it[0], short(it[3])
            if it[1] == "via":
                return ("via", n, r3((mm(o.GetPosition().x), mm(o.GetPosition().y)))) not in gone
            return ("track", n, r3((mm(o.GetStart().x), mm(o.GetStart().y))), r3((mm(o.GetEnd().x), mm(o.GetEnd().y)))) not in gone
        return True
    for k in list(pc._grid):
        pc._grid[k] = [it for it in pc._grid[k] if keep(it)]
    return pc


def _selfcheck(B, cp, rot, pads, part, sd):
    """the turned local pads equal pcbnew's own pads at a test position (turn_rect's sense)"""
    pn, mm = B.pn, B.mm
    x, y = 10.0, 10.0
    cp.SetOrientationDegrees(rot)
    cp.SetPosition(pn.VECTOR2I(pn.FromMM(x), pn.FromMM(y)))
    got = sorted((p.GetNumber(), round(mm(p.GetBoundingBox().GetLeft()) - x, 3), round(mm(p.GetBoundingBox().GetTop()) - y, 3))
                 for p in cp.Pads() if p.IsOnCopperLayer())
    want = sorted((p[4], round(p[0], 3), round(p[1], 3)) for p in pads)
    if got != want:
        sys.exit(f"partalts: {part} {sd} r{rot}: turned pads differ from pcbnew's ({got} vs {want}) -- turn_rect's sense")


def _attached(B, refs, short):
    import pcbnew
    mm = B.mm
    out, ends = [], []
    for r in refs:
        for p in B.fps[r].Pads():
            if p.GetNetCode() <= 0:
                continue
            for t in B.b.GetTracks():
                if t.Type() == pcbnew.PCB_VIA_T or t.GetNetCode() != p.GetNetCode() or not p.IsOnLayer(t.GetLayer()):
                    continue
                for q, o in ((t.GetStart(), t.GetEnd()), (t.GetEnd(), t.GetStart())):
                    if p.HitTest(q, 0):
                        out.append(dict(kind="track", net=short(t.GetNetname()), layer=B.b.GetLayerName(t.GetLayer()),
                                        a=[mm(t.GetStart().x), mm(t.GetStart().y)], b=[mm(t.GetEnd().x), mm(t.GetEnd().y)],
                                        pad=f"{r}.{p.GetNumber()}"))
                        ends.append((t.GetNetCode(), o))
                        break
    for t in B.b.GetTracks():
        if t.Type() == pcbnew.PCB_VIA_T:
            for nc, o in ends:
                if t.GetNetCode() == nc and t.GetPosition() == o:
                    out.append(dict(kind="via", net=short(t.GetNetname()), at=[mm(o.x), mm(o.y)]))
    return out


# ------------------------------------------------------------------------------------------ main
def fork_map(fn, tasks, n):
    if n <= 1 or len(tasks) <= 1:
        return [fn(t) for t in tasks]
    import multiprocessing as mp
    with mp.get_context("fork").Pool(n) as P:
        return P.map(fn, tasks, chunksize=1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--board", required=True, help="the scratch copy (outside kicad_project/)")
    ap.add_argument("ref"); ap.add_argument("box"); ap.add_argument("out")
    ap.add_argument("--rots", default="0,90,180,270"); ap.add_argument("--sides", default="F,B")
    ap.add_argument("--step", type=float, default=0.1)
    ap.add_argument("--path", default=None, help="x0,y0,x1,y1: rank by the origin's distance to it")
    ap.add_argument("--end", default="", help="nets left as moving ends (sitesolve keys)")
    ap.add_argument("--join", default="", help="nets that must join their copper (default: every other)")
    ap.add_argument("--soft", default="", help="nets that join if they can, else become ends")
    ap.add_argument("--companion", default=None, help="CREF:CPAD@PAD -- CREF's pad CPAD beside the part's PAD")
    ap.add_argument("--crots", default="0,90,180,270"); ap.add_argument("--creach", type=float, default=1.5)
    ap.add_argument("--joinreach", type=float, default=1.5)
    ap.add_argument("--viabars", default=None); ap.add_argument("--clr", type=float, default=0.1016)
    ap.add_argument("--top", type=int, default=40, help="the cheapest N a rotation and side")
    ap.add_argument("--spacing", type=float, default=0.25)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--brute", action="store_true", help="no index, no memo (the test's reference)")
    ap.add_argument("--no-lanes", action="store_true")
    ap.add_argument("--keep-attached", action="store_true",
                    help="the copper touching the moved pads stays an obstacle (and a join target): the spec keeps it")
    a = ap.parse_args(argv)
    if "/kicad_project/" in str(Path(a.board).resolve()) + "/":
        sys.exit("partalts: --board must be a scratch copy OUTSIDE kicad_project/ (a copy there is the real board)")
    t0 = time.time()
    C.ref, C.step, C.box = a.ref, a.step, [float(v) for v in a.box.split(",")]
    C.path = [float(v) for v in a.path.split(",")] if a.path else None
    C.ends = set(filter(None, a.end.split(",")))
    C.soft = set(filter(None, a.soft.split(",")))
    C.joinreach, C.creach = a.joinreach, a.creach
    C.comp = None
    if a.companion:
        cr, rest = a.companion.split(":")
        cpad, apad = rest.split("@")
        C.comp = (cr, cpad, apad)
    setup(a)
    if a.join:                                       # nets not named --join / --end / --soft: soft
        C.soft |= {p[5] for v in C.local.values() for t in v["turn"].values() for p in t["pads"] if p[5]} \
            - set(a.join.split(",")) - C.ends
    t1 = time.time()
    nx = int(round((C.box[2] - C.box[0]) / C.step)) + 1
    tasks = [(sd, float(r), i) for sd in a.sides.split(",") for r in a.rots.split(",") for i in range(nx)]
    n = a.workers
    if n > 1:
        import par
        cap = par.mem_jobs()
        if cap is not None and cap < n:
            print(f"partalts: {cap} workers, not {n} (memory)", file=sys.stderr)
            n = cap
    res = fork_map(task, tasks, n)
    t2 = time.time()
    out, rej, vrej = [], Counter(), Counter()
    for o, r, v in res:
        out += o
        rej.update(r)
        vrej.update(v)
    out.sort(key=lambda d: (d["cost"], d["side"], d["rot"], d["at"]))
    pick, per = [], Counter()
    for d in out:
        g = (d["side"], d["rot"])
        if per[g] >= a.top:
            continue
        if all(d["side"] != q["side"] or d["rot"] != q["rot"] or math.dist(d["at"], q["at"]) > a.spacing for q in pick):
            pick.append(d)
            per[g] += 1
    timing = dict(setup_s=round(t1 - t0, 1), search_s=round(t2 - t1, 1), workers=n, tasks=len(tasks),
                  positions=len(tasks) * (int(round((C.box[3] - C.box[1]) / C.step)) + 1))
    json.dump(dict(ref=a.ref, companion=a.companion, total=len(out), alts=pick, attached=C.attached,
                   rejected=dict(sorted(rej.items())), via_rejected=dict(sorted(vrej.items())),
                   args=sys.argv[1:] if argv is None else argv, timing=timing),
              open(a.out, "w"), indent=1)
    print(f"{a.ref}: {timing['positions']} positions, {len(out)} legal, kept {len(pick)}; rejected {dict(sorted(rej.items()))}; "
          f"via {dict(sorted(vrej.items()))}; set-up {timing['setup_s']} s, search {timing['search_s']} s on {n} worker(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
