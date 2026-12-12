#!/usr/bin/env python3
"""sitesolve.py -- an EXACT count of via sites: how many of a set of nets can drop a via in a region at
once, under the board's own rules and exit-lane gate.  A count, never a plan: it writes no board.

    tools/kpy tools/route/sitesolve.py gen --board COPY SPEC.json OUT.json[.gz]
              [--pull NAME:D ...] [--drop NAME ...] [--line NAME ...] [--gate assign|plan|strict]
              [--via-in-pad REGEX] [--nodom] [--pairs] [--refcheck N|all]
    tools/.venv/bin/python tools/route/sitesolve.py solve CANDS.json[.gz] OUT.json
              [--free BALL,..] [--freeany] [--gnd new|old|off] [--gate G] [--need N] [--atmost N]
              [--time S] [--workers N]
    python3 tools/route/sitesolve.py run --board COPY SPEC.json --out DIR [gen terms] [solve terms]
    python3 tools/route/sitesolve.py table --board COPY SPEC.json ROWS.json --out DIR [--jobs N]

THE TRAP.  A depth-first site search capped at N nodes cannot prove "no set": it stops, and "none in
400k nodes" reads like a wall.  board1 NORTHGAP r10 (2026-11-24): the capped DFS found 3 of 8 nets and
the exact count on the same strip found 4 of 8 -- and proved 8 of 8 infeasible.  This tool is that exact
count, generic: `gen` lists EVERY candidate site on a grid (pcbnew), `solve` (CP-SAT, ortools) maximises
the nets sited; its answer is OPTIMAL or INFEASIBLE -- a proof inside the model -- or says FEASIBLE at
the time limit.

GEN (pcbnew, tools/kpy) lists, for every net of the spec:
  * its ENDS: where its link starts -- the net's pad centre ("pad": "REF.NUM") or one polyline stub per
    alternative ("ends": [{"pts": [[x, y], ...], "rel": false, "width": W, "layer": L}]; "rel" makes the
    points offsets from the pad).  A stub that fails the fixed copper at "stub_clearance" is dropped.
  * every via SITE on the grid anchored at the end (x = ex + i*grid, y = ey + j*grid) inside "region",
    no further than "link.max_lateral" across the link axis, its link ONE straight segment from the end:
    "straight" (along "link.axis" only, the default) or "diag45" (axial, or a single 45-degree segment
    reaching max_lateral at most).  Every site's stub + link is walked and judged by vialink.py's own
    test (walk, judge_link: one piece, centred, axial, a 45 unless the guide's via_link diag is "never";
    a field part's pad, an inner layer and a run over LINK_MAX are not judged, as route.py check's
    vialink gate judges them not); a site that fails is dropped.  "straight45" (an axial run plus a 45:
    two pieces, which vialink fails as via-angle) is refused (board1 R_LSJ r243) -- unless that link
    (global, per key or per end) also says "exception": true: then each bent site is a VIA-LINK
    EXCEPTION candidate ("exc"), walked and judged like any site except its bend (via-angle); solve
    charges it --costexc W (0.01 mm units, default 1000) on top of its 45, so a legal site always wins
    at equal keys, lists every one chosen under "exceptions" (key, net, pad, via, link) and prints
    "LEAD: N via-link exception(s)" -- route.py check fails each unless the user's
    routing/vialink_exceptions.json declares it;
  * what each candidate BLOCKS: the (ball, lane) pairs of "exit_lanes" (exitlane.py's own judge and
    rule: lane width/2 + the stricter clearance), stub, link and via together;
  * GND stitch candidates ("gnd"): sites on gnd.grid in gnd.box inside a filled pour of gnd.net on
    gnd.layers ("inner" = every copper layer but the outer two), each covering the candidates within
    gnd.reach that have no gnd.net via within reach already;
  * every PAIRWISE CONFLICT among the new items (vias c-c, via to track, track to track on a layer).
Fixed copper (read in "box" + 0.6 mm): tracks (arcs as two chords), vias (every layer), pads (circle or
bounding box, per copper layer), net-tied copper polygons (every outline less its holes, loaded when its
BOX meets the box, a key's region or end, or an option's adds, + 1 mm), the spec's "tracks" (copper
planned but not on the board).  Pours are not obstacles (they refill) -- unless "zones_fixed": "REGEX"
names their nets: then those zones' fills are fixed copper like a polygon.
CLEARANCE: "clearance" in the spec is a flat number (a model term, as an older count used); absent, the
larger of the two nets' class clearances and Board Setup's minimum clearance -- RBoard's classes, as
route.py reads them.  Every gap is tested at clearance + "margin".  Two new vias stand at least
r1 + r2 + clearance apart (same net too) and drill/2 + drill/2 + Board Setup's hole-to-hole; a new via's
drill keeps Board Setup's hole clearance to other copper.  Not modelled: a custom .kicad_dru rule other
than the exit-lane rule, pad-local overrides.  Layer names are the board's own.
BOARD EDGE: every site's via (copper and hole), link and stub, every stitch, line and option add keeps
copper-to-edge (the guide's "copper to edge", else Board Setup's -- route.edge_min, what route.py check
holds) and hole-to-edge (placement.json "hole_to_edge", as place.py reads it); "edge": {"copper": mm,
"hole": mm} in the spec overrides either.  A site that fails is dropped, an option dead
(`DEAD opt: edge copper|hole via|track|pad`).
Via size: "via" [dia, drill], else the first net's class via.  Link width: "link.width", else the class's.
ALT VIA SIZES: "via_alt": {"size": D, "drill": H, "cost": C, "keys": [KEY, ..], "region": [x0, y0, x1, y1],
  "only_dead": false} (or a list of them; neither "keys" nor "region" = every key; "region" holds the via's
  centre) -- a covered key may also site its via at D/H, every rule held at that size (pad gap, hole
  clearance, hole-to-hole, edge, lanes, vialink, each pairwise conflict at each via's own size: r1 + r2 +
  clearance, (h1 + h2)/2 + hole-to-hole); "only_dead": the alt size only at grid points where the spec's
  via fails.  Solve charges C a use on the options' scale (keys met first, then options + alt vias +
  freed balls by cost), lists each chosen under "via_alt" (key, net, via, size [D, H], alt index, cost),
  marks its nets entry "via_size", and prints "LEAD: N alt via(s)": a size the board's rules must allow
  (14_fab.md, the net class) before it is laid.  Dominance never drops a standard-via site for an alt one
  (board1 R_LSJ r244 B1k: 20 vias the count had placed at 0.35 off the strip, the spec's via 0.4).
WHAT-IF TERMS (each named in the spec, chosen on the command line, so a table row is a set of terms):
  --pull NAME:D   "pulls": {NAME: {"net", "layer", "verts": [x0, y0, x1, y1], "dir": [dx, dy]}} -- that
                  net-tied polygon's vertices inside verts moved D mm along dir; the polygon's narrowest
                  depth along dir over the moved span is reported (neck) before and after.
  --drop NAME     "drops": {NAME: {"net", "layer", "box"}} -- that net's tracks on that layer with both
                  ends in box taken out (in memory).
  --line NAME     "lines": {NAME: {"net", "layer", "dir": "v"|"h", "at": [lo, hi], "span": [a, b],
                  "grid", "width"}} -- a straight line of that net whose position is a VARIABLE (one of
                  the legal positions on the grid; the solver picks it with the sites).
OPTIONS (in the solve, not on the command line): "options": {NAME: {"cost", "group", "remove": [SEL..],
  "add": [ITEM..], "drop": [KEY..]}}, "option_groups": {G: "one"|"atmost1"} -- named booleans the
  solver chooses, each at its cost.  SEL matches fixed copper by "net" (a regex), "kind" (track, via,
  pad), "layer", "ref", "at" [x, y], "box" (any point; "all": every point), "outside" (not wholly
  inside that box); ITEM is {"kind": "pad", "net", "layers", "rect"} | {"kind": "seg", "net", "layer",
  "a", "b", "width"} | {"kind": "via", "net", "at", "d"?, "drill"?}.  A site that fails only on removable
  copper NEEDS one of its options on; on added copper, that option off.  An option's added copper that
  hits fixed copper kills it ("dead"; gen prints what killed each, by net/layer/kind -- the copper a rip
  option would have to take), hits removable copper needs that removal (a clause: not opt, or one of the
  options that remove that item -- the dead test is rip-aware and exact; test_sitesolve.py rip_aware),
  hits another option's copper excludes it; its tracks and vias shut exit lanes like any site.  "drop" meets a key without a
  site.  "excl": [NAMES] -- options never on together with this one (named on either side; a pair of one
  group excludes itself already): the clash of two PARTS that option copper does not show -- courtyards,
  place.py's pad gap (mask web), silk over a mask opening (board1 R_LSJ r244 A2k: C63_15 + R103_22 closed
  133/133 and failed place.py check).  An end may carry "opt_on" / "opt_off" [names] (it exists only with / without them) and
  "shift" [dx, dy] (a part moved by an option).  Stitches and lines treat an option's copper as fixed.
  VIA TO PAD, OWN NET (with "pad_gap"): an option's VIA is judged against every pad of its own net too,
  as a candidate site is -- its copper keeps pad_gap from the pad, or it stands IN the pad of a part
  "via_in_pad": {"refs": REGEX (default C\\d+: capacitors; --via-in-pad REGEX overrides), "centre_tol":
  mm (0.005)} allows, centred (its copper wholly inside the pad, or its centre within centre_tol of the
  pad's); else the option is dead, `DEAD opt: viapad REF.PAD (...)`.  An option's own added pad holds
  a via only when the add names its "ref" (and "pad").  A same-net track on a pad is its connection.
  (board1 R_LSJ r242 relay6: a GND via 0.100 from U100.5 and a +1V8 via in L104.2 passed gen.)
  AN OPTION'S OWN VIA LINKS: each via an option adds is walked over that option's added tracks of its
  net (on F/B), to the net's pads the option does not take away and the pads it adds, and judged by
  vialink.py's own test as a site's link is; a link that fails kills the option,
  `DEAD opt: vialink KIND REF.PAD` (board1 R_LSJ r243: re-lays that passed gen failed route.py check).
  An option's tracks that touch a FIXED via of their net (a join onto the board's via) are walked and
  judged the same way at that via: a link ending off its centre is dead too.
  POLYGONS ON EVERY LAYER: an option's via inside a polygon of another net on ANY copper layer, its pad
  or track inside one on its own layer, or any of them nearer a polygon's edge (or a hole's) than the
  clearance: `DEAD opt: polygon NET LAYER` (board1 R_LSJ r244 B1k: C63_50's GND via stood inside a
  +5V_IN F.Cu polygon and passed).

SOLVE (CP-SAT, tools/.venv): at most one site a net; no two conflicting items; the EXIT GATE of the
lanes (exitlane.evaluate's: assign -- every ring-1 ball's straight lane free and every ring-2 ball
matched to a free lane of its own; plan -- assign and each ring-2 ball's planned lane free; strict --
no lane shut), except the balls SHUT ON THE BASE BOARD under that gate (gen's base_fail, from
exitlane.judge_entry -- route.py check fails only a ball the plan shuts that the base had open, so the
count and the check agree by default) and the balls --free names; --free beyond the base set and
--freeany (any ball, each a cost) are LOOSER than the check and print LEAD; GND (--gnd new: a
site with no GND via within reach needs a chosen new stitch within reach; old: only the vias there; off:
ignored).  Objective: nets sited, then fewest freed balls, then fewest stitches, then link length
(--cost45 W: a 45-degree link costs W x 0.01 mm).  With options: keys met (sited or dropped), then the
options' cost plus --freecost C (default 20) a freed ball, then stitches, then length; --forbid P,..
keeps every option whose name starts with P off.
Prints OPTIMAL / INFEASIBLE / FEASIBLE-at-limit, the nets sited and failing, the freed balls, and writes
the sites (via, link, stitch, line position, matching) as JSON.

CONFLICTS (gen's last step, `conf`, run by gen itself in tools/.venv -- numpy is not in KiCad's Python; the
listing and the conflict step each run over every core, a fork pool, HW_SITESOLVE_JOBS caps it):
  * the relation is conflict_ref() term for term, vectorised (Conf) over a grid hash; --refcheck N|all
    compares N items' whole neighbour sets with the scalar one and exits 3 on any difference.
  * RUNS, not pairs: a's later neighbours are cut into runs [a, l, r], each l..r one group's items (a
    key's sites, a line's places) with no live non-neighbour between.  A group holds one item at most,
    so a run is ONE clique, x_a + sum x[l..r] <= 1 -- exactly its pairs.  solve writes it as a 3-literal
    clause over a per-group ladder G(l) = sum of the group's live x with id >= l (linear equalities at
    the run ends only): (not x_a) or (not G(l)) or G(after r).  solve --pairs writes every pair instead
    (the reference); gen --pairs also writes the pairs into the file.  EXACT: the same constraints.
  * DOMINANCE (--nodom turns it off): site b is dropped when a site a of the SAME KEY, within
    spec dom_window ids (120) and dom_reach mm (0.11), has every conflict b has or fewer (N(a) <= N(b),
    the whole relation, stitches and lines included), shuts no lane b does not (blocks subset), needs
    no option b does not (needs, as clauses, subset), costs no more (len <= and no 45 where b has none,
    so for every --cost45 >= 0), and, GND on in the spec, needs no stitch or is covered by every
    stitch that covers b; ties by the lower id.  SOUND for every solve term (--free, --freeany,
    --gate, --gnd, --forbid, --need, --atmost): in any solution with b chosen, a in its place is a
    solution at no more cost -- no chosen item conflicts with a (N(a) <= N(b)), the gate, the needs and
    the stitches are monotone, and the key's count is unchanged; "a no worse than b" is a strict
    partial order, so every dropped site has a live one no worse (chains end at a maximal one).  The
    optimum and an INFEASIBLE are therefore those of the full model; only WHICH of equal sites is
    reported can differ.  Not reduced: two sites of different keys, a site against a stitch or a line.
  PROOF on board1 R_LSJ spec_B_r35only (2026-12-10): the old file's 95,318,973 pairs restricted to the
  live sites = the runs expanded (61,373,437), id for id (tmpWork/R_LSJ/r242/perf/compare_old.py).

TABLE: ROWS.json = [{"label", "gen": [gen terms], "solve": [solve terms], "cost": "..."}]; each distinct
gen is run once (par.cmap, kpy), each row solved in parallel, and DIR/table.tsv written:
terms | sited/N | failing nets | cost | status | solve file.  RUN: one row, the candidate file cached in
DIR by a hash of the spec, the board file and the gen terms.

PROOF: tools/route/test_sitesolve.py -- a synthetic board whose count is known by hand (k of N, one more
with a polygon pulled, INFEASIBLE when N > slots), a dense case where runs, pairs and runs + dominance give
one optimum and one INFEASIBLE and the vectorised relation equals the scalar one item for item, and, given
board1's scratch copy, the identity with the r10c count it replaces.
"""
import bisect
import collections
import gzip
import hashlib
import json
import math
import re
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
KPY = TOOLS / "kpy"
VPY = TOOLS / ".venv" / "bin" / "python"
CELL = 0.5
GATES = ("assign", "plan", "strict")


def die(msg, code=2):
    print(f"sitesolve: {msg}", file=sys.stderr)
    sys.exit(code)


def say(*a):
    print(*a, flush=True)


def leaf(n):
    return (n or "").split("/")[-1]


def load_json(p):
    p = str(p)
    with (gzip.open(p, "rt") if p.endswith(".gz") else open(p)) as f:
        return json.load(f)


def dump_json(obj, p):
    p = str(p)
    with (gzip.open(p, "wt") if p.endswith(".gz") else open(p, "w")) as f:
        json.dump(obj, f)


def opt(a, name, default=None, many=False):
    """--name VALUE (many: every occurrence)."""
    out = [a[i + 1] for i, x in enumerate(a[:-1]) if x == name]
    if many:
        return out
    return out[-1] if out else default


# ---------------------------------------------------------------------------------------- geometry
def psd(px, py, A, B):
    (ax, ay), (bx, by) = A, B
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def ssd(A, B, C, D):
    def cross(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])
    d1, d2, d3, d4 = cross(C, D, A), cross(C, D, B), cross(A, B, C), cross(A, B, D)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return 0.0
    return min(psd(*A, C, D), psd(*B, C, D), psd(*C, A, B), psd(*D, A, B))


def rect_pt(r, x, y):
    return math.hypot(max(r[0] - x, 0, x - r[2]), max(r[1] - y, 0, y - r[3]))


def rect_seg(r, A, B):
    if rect_pt(r, *A) == 0 or rect_pt(r, *B) == 0:
        return 0.0
    cs = [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]
    return min(ssd(A, B, cs[i], cs[(i + 1) % 4]) for i in range(4))


def in_poly(x, y, pts):
    c = False
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            c = not c
    return c


def in_polyh(x, y, pts, holes=()):
    """inside the outline and in none of its holes"""
    return in_poly(x, y, pts) and not any(in_poly(x, y, h) for h in holes)


def runs_across(pts, c, vertical):
    """The polygon's spans on the line x = c (vertical) or y = c."""
    out = []
    for p, q in zip(pts, pts[1:] + pts[:1]):
        (u1, v1), (u2, v2) = (p, q) if vertical else ((p[1], p[0]), (q[1], q[0]))
        if (u1 > c) != (u2 > c):
            out.append(v1 + (c - u1) * (v2 - v1) / (u2 - u1))
    out.sort()
    return list(zip(out[0::2], out[1::2]))


class Idx:
    def __init__(s):
        s.c = collections.defaultdict(list)

    @staticmethod
    def _cells(bb):
        for i in range(int(math.floor(bb[0] / CELL)), int(math.floor(bb[2] / CELL)) + 1):
            for j in range(int(math.floor(bb[1] / CELL)), int(math.floor(bb[3] / CELL)) + 1):
                yield (i, j)

    def add(s, bb, it):
        for k in s._cells(bb):
            s.c[k].append(it)

    def q(s, bb):
        seen, out = set(), []
        for k in s._cells(bb):
            for it in s.c.get(k, ()):
                if id(it) not in seen:
                    seen.add(id(it))
                    out.append(it)
        return out


# ---------------------------------------------------------------------------------------- parallel, vectorised
def item_bb(it, VR):
    VR = it.get("vr", VR)                  # an alt via size: its own radius
    pts = [tuple(it["via"])] if "via" in it else []
    for q in it["segs"]:
        pts += [tuple(q[0]), tuple(q[1])]
    return (min(p[0] for p in pts) - VR, min(p[1] for p in pts) - VR,
            max(p[0] for p in pts) + VR, max(p[1] for p in pts) + VR)


def conflict_ref(p, q, OK, vsep, VR):
    """two items exclude each other (the scalar reference; Conf.conflict is it vectorised, --refcheck compares).
    vsep(p, q): the two vias' least centre distance (each item's own size); VR: the spec's via radius, an
    item's "vr" (an alt via size) in its place."""
    same = p["net"] == q["net"]
    if same and (("line" in p and "line" in q and p["line"] == q["line"])
                 or ("end" in p and "end" in q and p.get("key", p["net"]) == q.get("key", q["net"]))):
        return False                       # one of them at most, by the model
    if same and "via" in p and "via" in q and math.hypot(p["via"][0] - q["via"][0], p["via"][1] - q["via"][1]) < 1e-6:
        return False                       # two ends of one net may share one via
    a1, a2 = p["_bb"], q["_bb"]
    k = OK(p["net"], q["net"])
    if max(a1[0] - a2[2], a2[0] - a1[2], a1[1] - a2[3], a2[1] - a1[3]) > k + 0.01:
        return False
    if "via" in p and "via" in q and math.hypot(p["via"][0] - q["via"][0], p["via"][1] - q["via"][1]) < vsep(p, q):
        return True
    if same:
        return False
    for u, v in ((p, q), (q, p)):
        if "via" in u:
            for A, B, hw, _l in v["segs"]:
                if psd(u["via"][0], u["via"][1], A, B) - u.get("vr", VR) - hw < k:
                    return True
    for A, B, h1, l1 in p["segs"]:
        for C, Dd, h2, l2 in q["segs"]:
            if l1 == l2 and ssd(A, B, C, Dd) - h1 - h2 < k:
                return True
    return False


_W = {}                                          # what a forked worker reads (set before the pool forks)
JOBS = max(1, min(os.cpu_count() or 1, int(os.environ.get("HW_SITESOLVE_JOBS", "0") or 0) or (os.cpu_count() or 1)))


def _call(i):
    return _W["fn"](_W["args"][i])


def fork_map(fn, args, jobs):
    """[fn(x) for x in args] over a fork pool (fn may be a closure: the workers inherit it)."""
    args = list(args)
    if jobs <= 1 or len(args) <= 1:
        return [fn(x) for x in args]
    import multiprocessing as mp
    _W["fn"], _W["args"] = fn, args
    try:
        with mp.get_context("fork").Pool(min(jobs, len(args))) as P:
            return P.map(_call, range(len(args)), chunksize=1)
    finally:
        _W.pop("fn", None)
        _W.pop("args", None)


def rss_mb():
    """peak resident memory of this process and of its (waited) children, MB"""
    import resource
    return (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
            resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024)


def _v_psd(px, py, ax, ay, bx, by):
    """psd() over arrays, the same arithmetic"""
    import numpy as np
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    with np.errstate(invalid="ignore", divide="ignore"):
        t = np.where(L2 == 0, 0.0, np.clip(((px - ax) * dx + (py - ay) * dy) / np.where(L2 == 0, 1.0, L2), 0.0, 1.0))
    return np.hypot(px - ax - t * dx, py - ay - t * dy)


def _v_ssd(ax, ay, bx, by, cx, cy, dx, dy):
    """ssd() over arrays, the same arithmetic"""
    import numpy as np

    def cross(ox, oy, px, py, qx, qy):
        return (px - ox) * (qy - oy) - (py - oy) * (qx - ox)
    with np.errstate(invalid="ignore"):
        d1, d2 = cross(cx, cy, dx, dy, ax, ay), cross(cx, cy, dx, dy, bx, by)
        d3, d4 = cross(ax, ay, bx, by, cx, cy), cross(ax, ay, bx, by, dx, dy)
        inter = ((d1 > 0) != (d2 > 0)) & ((d3 > 0) != (d4 > 0))
        m = np.minimum(np.minimum(_v_psd(ax, ay, cx, cy, dx, dy), _v_psd(bx, by, cx, cy, dx, dy)),
                       np.minimum(_v_psd(cx, cy, ax, ay, bx, by), _v_psd(dx, dy, ax, ay, bx, by)))
    return np.where(inter, 0.0, m)


class Conf:
    """the pairwise conflict relation of gen's new items, vectorised (numpy) and held for fork workers.
    conflict(a, J) is the scalar conflict() of gen, term for term: same group (one key, one line) never;
    two vias of one net on one point never; bounding boxes further apart than k + 0.01 never; vias closer
    than vsep always; else one net never; else via-to-segment or segment-to-segment (same layer) under k."""

    def __init__(s, items, OKM, VSM, netix, VR, cell=0.5, CLRM=None, VD=None, H2H=None):
        import numpy as np
        N = len(items)
        s.N, s.VR = N, VR
        s.VRA = np.array([it.get("vr", VR) for it in items], float)     # each item's via radius (alt sizes)
        s.VDA = np.array([it.get("vd", VD if VD is not None else 0.0) for it in items], float)
        s.ALT = any("vr" in it for it in items)
        if s.ALT and (CLRM is None or VD is None or H2H is None):
            raise SystemExit("sitesolve conf: alt via sizes need the pairing's clr, vd and h2h (gen 2026-12-11 on)")
        s.CLRM, s.H2H = (np.asarray(CLRM, float) if CLRM is not None else None), H2H
        S = max([len(it["segs"]) for it in items] + [1])
        s.VX = np.full(N, np.nan)
        s.VY = np.full(N, np.nan)
        s.HV = np.zeros(N, bool)
        s.NET = np.zeros(N, np.int32)
        s.GRP = np.zeros(N, np.int64)
        s.CAND = np.zeros(N, bool)
        s.AX, s.AY, s.BX, s.BY = (np.full((N, S), np.nan) for _ in range(4))
        s.H = np.full((N, S), np.nan)
        s.L = np.full((N, S), -1, np.int32)
        s.BB = np.zeros((N, 4))
        lay, grp = {}, {}
        for i, it in enumerate(items):
            assert it["id"] == i
            if "via" in it:
                s.VX[i], s.VY[i], s.HV[i] = it["via"][0], it["via"][1], True
            s.NET[i] = netix[it["net"]]
            g = ("k", it["key"]) if "end" in it else (("l", it["line"]) if "line" in it else ("i", i))
            s.GRP[i] = grp.setdefault(g, len(grp))
            s.CAND[i] = "end" in it
            for j, (A, B, hw, l) in enumerate(it["segs"]):
                s.AX[i, j], s.AY[i, j], s.BX[i, j], s.BY[i, j], s.H[i, j] = A[0], A[1], B[0], B[1], hw
                s.L[i, j] = lay.setdefault(l, len(lay))
            s.BB[i] = it["_bb"]
        s.OKM, s.VSM = np.asarray(OKM, float), np.asarray(VSM, float)
        s.KMAX = float(s.OKM.max()) if s.OKM.size else 0.2
        s.cell = cell
        cells = collections.defaultdict(list)
        lo = np.floor(s.BB[:, :2] / cell).astype(int)
        hi = np.floor(s.BB[:, 2:] / cell).astype(int)
        for i in range(N):
            for cx in range(lo[i, 0], hi[i, 0] + 1):
                for cy in range(lo[i, 1], hi[i, 1] + 1):
                    cells[(cx, cy)].append(i)
        s.cells = {k: np.asarray(v, np.int64) for k, v in cells.items()}

    def near(s, a):
        """every j whose box is within KMAX + 0.01 of a's (a superset of what conflict() reads)"""
        import numpy as np
        g = s.KMAX + 0.02
        b = s.BB[a]
        c = s.cell
        got = [s.cells[k] for k in ((cx, cy) for cx in range(int(math.floor((b[0] - g) / c)), int(math.floor((b[2] + g) / c)) + 1)
                                    for cy in range(int(math.floor((b[1] - g) / c)), int(math.floor((b[3] + g) / c)) + 1))
               if k in s.cells]
        return np.unique(np.concatenate(got)) if got else np.zeros(0, np.int64)

    def conflict(s, a, J):
        """bool array: a conflicts with each of J"""
        import numpy as np
        na, ga = s.NET[a], s.GRP[a]
        nj = s.NET[J]
        k = s.OKM[na, nj]
        b, BJ = s.BB[a], s.BB[J]
        gap = np.maximum(np.maximum(b[0] - BJ[:, 2], BJ[:, 0] - b[2]), np.maximum(b[1] - BJ[:, 3], BJ[:, 1] - b[3]))
        keep = ~(gap > k + 0.01) & (J != a)
        same = nj == na
        keep &= ~(same & (s.GRP[J] == ga))
        hv = s.HV[a]
        res = np.zeros(len(J), bool)
        if hv:
            bothv = s.HV[J]
            dvv = np.hypot(s.VX[a] - s.VX[J], s.VY[a] - s.VY[J])
            keep &= ~(same & bothv & (dvv < 1e-6))
            if s.ALT:                            # each via at its own size: max(r + r + clr, (d + d) / 2 + h2h)
                sep = np.maximum(s.VRA[a] + s.VRA[J] + s.CLRM[na, nj], (s.VDA[a] + s.VDA[J]) / 2 + s.H2H)
            else:
                sep = s.VSM[na, nj]
            res |= bothv & (dvv < sep)
        other = keep & ~same & ~res
        if other.any():
            I = J[other]
            ko = k[other]
            r2 = np.zeros(len(I), bool)
            if hv:
                for j in range(s.AX.shape[1]):
                    with np.errstate(invalid="ignore"):
                        r2 |= _v_psd(s.VX[a], s.VY[a], s.AX[I, j], s.AY[I, j], s.BX[I, j], s.BY[I, j]) - s.VRA[a] - s.H[I, j] < ko
            hvI = s.HV[I]
            for ja in range(s.AX.shape[1]):
                if s.L[a, ja] < 0:
                    continue
                ax, ay, bx, by, ha, la = s.AX[a, ja], s.AY[a, ja], s.BX[a, ja], s.BY[a, ja], s.H[a, ja], s.L[a, ja]
                with np.errstate(invalid="ignore"):
                    r2 |= hvI & (_v_psd(s.VX[I], s.VY[I], ax, ay, bx, by) - s.VRA[I] - ha < ko)
                for j in range(s.AX.shape[1]):
                    lm = s.L[I, j] == la
                    if not lm.any():
                        continue
                    with np.errstate(invalid="ignore"):
                        r2 |= lm & (_v_ssd(ax, ay, bx, by, s.AX[I, j], s.AY[I, j], s.BX[I, j], s.BY[I, j]) - ha - s.H[I, j] < ko)
            res[other] = r2
        return res & keep


def _nbrs(a, fwd):
    C = _W["conf"]
    J = C.near(a)
    if fwd:
        J = J[J > a]
    return J[C.conflict(a, J)]


def _dom_chunk(rng):
    """dominated cands in ids [lo, hi): b is dropped when a same-key a within the window has every conflict of
    b's or fewer (N(a) <= N(b)), every lane b shuts or fewer, every need b has or fewer, no longer a link, no
    45, no via-link exception and no alt via size where b has none, and (GND on) needs no stitch where b needs one --
    ties broken by the lower id."""
    import numpy as np
    lo, hi = rng
    C, info, W, R2 = _W["conf"], _W["info"], _W["win"], _W["domr"] ** 2
    span = range(max(0, lo - W), min(C.N, hi + W))
    NB = {i: _nbrs(i, False) for i in span if C.CAND[i]}

    def ge(p, q):                                   # p at least as good as q
        ip, iq = info[p], info[q]
        if ip[0] > iq[0] + 1e-12 or ip[1] > iq[1] or ip[5] > iq[5] or ip[6] > iq[6] or not ip[2] <= iq[2] \
                or not ip[3] <= iq[3]:                                       # an alt via never drops a standard one
            return False
        if ip[4] is not None and (iq[4] is None or not ip[4] >= iq[4]):    # GND: p's stitches cover q's
            return False
        Np, Nq = NB[p], NB[q]
        if len(Np) > len(Nq):
            return False
        if len(Np) == 0:
            return True
        pos = np.searchsorted(Nq, Np)
        return bool(np.all(pos < len(Nq)) and np.all(Nq[np.minimum(pos, len(Nq) - 1)] == Np))
    out = []
    for b in range(lo, hi):
        if b not in NB:
            continue
        for a in range(max(0, b - W), min(C.N, b + W + 1)):
            if a == b or a not in NB or C.GRP[a] != C.GRP[b]:
                continue
            if (C.VX[a] - C.VX[b]) ** 2 + (C.VY[a] - C.VY[b]) ** 2 > R2:
                continue
            if ge(a, b) and (a < b or not ge(b, a)):
                out.append(b)
                break
    return out


def _run_chunk(rng):
    """forward conflicts of ids [lo, hi) as runs [a, l, r]: every live j in l..r of one group conflicts with a,
    and every id in l..r not in conflict with a is a dropped (dead) item -- so x_a + sum x[l..r] <= 1 is the
    pairs' own constraint (the group's items exclude each other already)."""
    import numpy as np
    lo, hi = rng
    C, alive, acum = _W["conf"], _W["alive"], _W["acum"]
    runs, npairs = [], 0
    for a in range(lo, hi):
        if not alive[a]:
            continue
        nb = _nbrs(a, True)
        nb = nb[alive[nb]]
        if not len(nb):
            continue
        npairs += len(nb)
        brk = np.ones(len(nb), bool)
        brk[1:] = (C.GRP[nb[1:]] != C.GRP[nb[:-1]]) | (acum[nb[1:]] - acum[nb[:-1] + 1] > 0)
        st = np.flatnonzero(brk)
        en = np.append(st[1:] - 1, len(nb) - 1)
        runs.append(np.stack([np.full(len(st), a), nb[st], nb[en]], 1))
    return (np.concatenate(runs).astype(np.int32) if runs else np.zeros((0, 3), np.int32)), npairs


# ---------------------------------------------------------------------------------------- gen
def gen(a):
    import pcbnew
    sys.path.insert(0, str(HERE))
    import route as RT
    import exitlane as EL
    T0 = time.time()
    pos = [x for i, x in enumerate(a) if not x.startswith("--") and (i == 0 or not a[i - 1].startswith("--"))]
    if len(pos) != 2 or not opt(a, "--board"):
        die("gen --board COPY SPEC.json OUT.json [--pull NAME:D] [--drop NAME] [--line NAME] [--gate G]")
    spec_p, out_p = pos
    S = load_json(spec_p)
    bdir = Path(opt(a, "--board")).expanduser().resolve()
    pulls = {}
    for t in opt(a, "--pull", many=True):
        k, _, d = t.rpartition(":")
        if k not in S.get("pulls", {}):
            die(f"--pull {t}: no pull named {k!r} in the spec ({', '.join(S.get('pulls', {})) or 'none'})")
        pulls[k] = float(d)
    drops = opt(a, "--drop", many=True)
    lines = opt(a, "--line", many=True)
    for k in drops:
        if k not in S.get("drops", {}):
            die(f"--drop {k}: not in the spec's drops")
    for k in lines:
        if k not in S.get("lines", {}):
            die(f"--line {k}: not in the spec's lines")
    gate_o = opt(a, "--gate")
    WHY = [tuple(float(v) for v in w.split(",")) for w in (opt(a, "--why") or "").split(";") if w and "," in w]  # X,Y;..: what kills a site
    WHYK = set((opt(a, "--whykey") or "").split(";")) - {""}    # KEY;KEY or all: which fixed nets kill that key's sites, counted
    if gate_o and gate_o not in GATES:
        die(f"--gate takes {', '.join(GATES)}")

    RB = RT.RBoard(bdir)
    b, M = RB.b, pcbnew.ToMM
    NETS = list(S["nets"])                       # KEYS: one end-set each; its "net" names the board net (default: the key)

    def RN(k):
        return leaf((S["nets"][k] or {}).get("net", k))
    FULL = {}
    for n in b.GetNetsByName().keys():
        FULL.setdefault(leaf(str(n)), str(n))
    for k in NETS:
        if RN(k) not in FULL:
            die(f"net {RN(k)} ({k}) is not on the board")
    LINK = S.get("link", {})
    LL = LINK.get("layer", "F.Cu")
    AX = LINK.get("axis", "y")
    STYLE = LINK.get("style", "straight")

    def style_ok(st, where, exc=False):
        if st == "straight45" and not exc:
            die(f"{where}: link style \"straight45\" draws an axial run and a 45 -- two pieces, which vialink fails "
                "(via-angle) and route.py check refuses; a key link is ONE straight segment: \"straight\" (axial) "
                "or \"diag45\" (axial or a single 45, max_lateral its reach) -- or \"straight45\" with "
                "\"exception\": true, each bent site a via-link exception (a LEAD)")
        if st not in ("straight", "diag45", "straight45"):
            die(f"{where}: link style {st!r} (straight, diag45, or straight45 with \"exception\": true)")
    style_ok(STYLE, "spec link", bool(LINK.get("exception")))
    DXW = float(LINK.get("max_lateral", 0.0))
    MAXLEN = LINK.get("max_len")
    GRID = float(S.get("grid", 0.025))
    REG = S["region"]
    BOX = S.get("box") or [REG[0] - 3, REG[1] - 3, REG[2] + 3, REG[3] + 3]
    MARG = float(S.get("margin", 0.0))
    PGAP = S.get("pad_gap")                      # a via's copper to every pad, its own net's included (guide #48 (2))
    VIP = S.get("via_in_pad") or {}              # which parts' pads may hold an option's via of their own net
    VIP_REFS = re.compile(opt(a, "--via-in-pad") or VIP.get("refs", r"C\d+"))   # default: capacitors only
    VIP_TOL = float(VIP.get("centre_tol", 0.005))
    FLAT = S.get("clearance")
    MINCLR = RB.clearance or 0.0
    H2H = RB.hole_to_hole or 0.0
    HCLR = M(b.GetDesignSettings().m_HoleClearance)
    sys.path.insert(0, str(HERE.parent / "copper"))
    import vialink as VL                         # the via-link rule, its own walk and judge (route.py check's gate)
    import guide as GU
    GD = RB.gates or {}
    VL_DIAG = (GD.get("via_link") or {}).get("diag", "last resort")
    VL_FIELD = {r_ for r_, _b in GU.field_parts(b, GD, pcbnew)} | {f_["ref"] for f_ in GD.get("field_vias", [])}
    ED = S.get("edge") or {}
    EDGE_CU, EDGE_SRC = (float(ED["copper"]), "spec edge.copper") if "copper" in ED else RT.edge_min(RB)
    EDGE_H = ED.get("hole", RB.hole_edge)
    EDGE_HSRC = "spec edge.hole" if "hole" in ED else "placement.json hole_to_edge"

    cc = {}

    def cls_clr(n):
        if n not in cc:
            try:
                cc[n] = float(RB.class_clearance(FULL.get(n, n)) or 0.0) if n else 0.0
            except SystemExit:
                cc[n] = 0.0
        return cc[n]

    def clr(n, m):
        if FLAT is not None:
            return float(FLAT)
        return max(cls_clr(n), cls_clr(m), MINCLR)

    def OK(n, m):
        return clr(n, m) + MARG

    def cls_num(n, key, dflt):
        try:
            v = RB._class(FULL.get(n, n), key)
        except SystemExit:
            v = None
        return float(v) if v is not None else dflt

    VIA = S.get("via") or [cls_num(RN(NETS[0]), "via_diameter", 0.4), cls_num(RN(NETS[0]), "via_drill", 0.2)]
    VR, VD = VIA[0] / 2, VIA[1]
    LW = float(LINK.get("width") or cls_num(RN(NETS[0]), "track_width", 0.1))

    def vsep(n, m):
        return max(2 * VR + clr(n, m), VD + H2H)

    # the alternative via sizes: a covered key may site its via at one, paying its cost a use (a LEAD)
    VALT = S.get("via_alt") or []
    VALT = [VALT] if isinstance(VALT, dict) else list(VALT)
    for i_, va in enumerate(VALT):
        if not isinstance(va, dict) or "size" not in va or "drill" not in va or "cost" not in va:
            die(f"via_alt[{i_}]: {{\"size\": D, \"drill\": H, \"cost\": C[, \"keys\": [..]][, \"region\": "
                f"[x0, y0, x1, y1]][, \"only_dead\": true]}} -- got {va!r}")
        for k_ in va.get("keys") or []:
            if k_ not in (S.get("nets") or {}):
                die(f"via_alt[{i_}]: key {k_!r} is not a key of the spec")

    def alts_at(key, x, y):
        """[(index, radius, drill, cost, only_dead)] of the alt sizes that cover this key's via at (x, y)"""
        out = []
        for i_, va in enumerate(VALT):
            if va.get("keys") is not None and key not in va["keys"]:
                continue
            rg = va.get("region")
            if rg and not (rg[0] - 1e-9 <= x <= rg[2] + 1e-9 and rg[1] - 1e-9 <= y <= rg[3] + 1e-9):
                continue
            out.append((i_, round(float(va["size"]) / 2, 6), float(va["drill"]), float(va["cost"]), bool(va.get("only_dead"))))
        return out

    def inbox(x, y, g=0.6):
        return BOX[0] - g <= x <= BOX[2] + g and BOX[1] - g <= y <= BOX[3] + g

    # ------------------------------------------------------------ fixed copper
    FX = Idx()
    OPTS = S.get("options") or {}                # named booleans the solve may turn on, each at its cost
    OPTOF = {}                                   # id(fixed item) -> ("rm", (names..)) | ("add", name)
    OPTIT = collections.defaultdict(list)        # option -> its added items
    OPTRM = collections.Counter()
    RMIT = collections.defaultdict(list)         # option -> the fixed items it removes

    def sel_match(sl, kind, n, l, pts, ref=None):
        if "net" in sl and not re.fullmatch(sl["net"], n):
            return False
        if "kind" in sl and sl["kind"] != kind:
            return False
        if "layer" in sl and l is not None and sl["layer"] != l:
            return False
        if "ref" in sl and sl["ref"] != ref:
            return False
        if "at" in sl and not any(math.hypot(p[0] - sl["at"][0], p[1] - sl["at"][1]) < 0.005 for p in pts):
            return False
        if "outside" in sl:                      # not an item wholly inside this box
            bx = sl["outside"]
            if all(bx[0] <= p[0] <= bx[2] and bx[1] <= p[1] <= bx[3] for p in pts):
                return False
        if "box" in sl:
            bx = sl["box"]
            ins = [bx[0] <= p[0] <= bx[2] and bx[1] <= p[1] <= bx[3] for p in pts]
            if not (all(ins) if sl.get("all") else any(ins)):
                return False
        return True

    def tag(it, kind, pts, ref=None):
        """mark a fixed item removable by every option whose selector matches it"""
        if not OPTS:
            return it
        nm = tuple(k for k, o in OPTS.items() for sl in o.get("remove", [])
                   if sel_match(sl, kind, it[1], it[2], pts, ref))
        if nm:
            OPTOF[id(it)] = ("rm", tuple(sorted(set(nm))))
            for k in set(nm):
                OPTRM[k] += 1
                RMIT[k].append(it)
        return it

    def addseg(n, l, P, Q, hw, kind=None, ref=None):
        it = ("s", n, l, tuple(P), tuple(Q), hw)
        FX.add((min(P[0], Q[0]) - hw, min(P[1], Q[1]) - hw, max(P[0], Q[0]) + hw, max(P[1], Q[1]) + hw),
               tag(it, kind, [P, Q], ref) if kind else it)
        return it

    def addcirc(n, l, x, y, r, drill, kind=None, ref=None):
        it = ("c", n, l, x, y, r, drill)
        FX.add((x - r, y - r, x + r, y + r), tag(it, kind, [(x, y)], ref) if kind else it)
        return it

    gnd_net = (S.get("gnd") or {}).get("net", "GND")
    gnd_vias, dropped = [], []
    for t in b.GetTracks():
        n = leaf(t.GetNetname())
        if t.GetClass() == "PCB_VIA":
            x, y = M(t.GetPosition().x), M(t.GetPosition().y)
            if inbox(x, y):
                addcirc(n, None, x, y, M(t.GetWidth(pcbnew.F_Cu)) / 2, M(t.GetDrillValue()), "via")
                if n == gnd_net:
                    gnd_vias.append((x, y))
            continue
        l = b.GetLayerName(t.GetLayer())
        P, Q = (M(t.GetStart().x), M(t.GetStart().y)), (M(t.GetEnd().x), M(t.GetEnd().y))
        pts = [P, Q]
        if t.GetClass() == "PCB_ARC":
            m = t.GetMid()
            pts = [P, (M(m.x), M(m.y)), Q]
        if not any(inbox(*p) for p in pts):
            continue
        hit = None
        for k in drops:
            d = S["drops"][k]
            bx = d["box"]
            if n == d["net"] and l == d["layer"] and all(bx[0] <= p[0] <= bx[2] and bx[1] <= p[1] <= bx[3] for p in (P, Q)):
                hit = k
        if hit:
            dropped.append(dict(drop=hit, net=n, layer=l, a=[round(v, 4) for v in P], b=[round(v, 4) for v in Q]))
            continue
        for p, q in zip(pts, pts[1:]):
            addseg(n, l, p, q, M(t.GetWidth()) / 2, "track")
    for k in drops:
        got = [d for d in dropped if d["drop"] == k]
        say(f"--drop {k}: {len(got)} track(s) out: " + "; ".join(f"{d['layer']} {d['a']}-{d['b']}" for d in got))
        if not got:
            die(f"--drop {k}: no track of {S['drops'][k]['net']} on {S['drops'][k]['layer']} inside its box")
    pads = {}
    PADREF = {}                                  # id(pad item) -> (ref, pad number): the via-to-pad test of options
    PADOBJ = collections.defaultdict(list)       # (net, outer layer id) -> [(REF.NUM, pad, x, y)]: vialink's walk
    for f in b.GetFootprints():
        for p in f.Pads():
            x, y = M(p.GetPosition().x), M(p.GetPosition().y)
            pads[f"{f.GetReference()}.{p.GetNumber()}"] = (x, y, leaf(p.GetNetname()))
            for lid in (pcbnew.F_Cu, pcbnew.B_Cu):
                if p.IsOnLayer(lid):
                    PADOBJ[(leaf(p.GetNetname()), lid)].append((f"{f.GetReference()}.{p.GetNumber()}", p, x, y))
            if not inbox(x, y):
                continue
            n = leaf(p.GetNetname())
            bb = p.GetBoundingBox()
            r = [M(bb.GetX()), M(bb.GetY()), M(bb.GetRight()), M(bb.GetBottom())]
            for lid in p.GetLayerSet().CuStack():
                l = b.GetLayerName(lid)
                if p.GetShape() == pcbnew.PAD_SHAPE_CIRCLE:
                    it = addcirc(n, l, x, y, (r[2] - r[0]) / 2, 0.0, "pad", f.GetReference())
                else:
                    it = ("r", n, l, r)
                    FX.add(tuple(r), tag(it, "pad", [(x, y)], f.GetReference()))
                PADREF[id(it)] = (f.GetReference(), str(p.GetNumber()))
    for t in S.get("tracks", []):
        for P, Q in zip(t["pts"], t["pts"][1:]):
            addseg(leaf(t["net"]), t["layer"], tuple(P), tuple(Q), t.get("width", LW) / 2)
    for k, o in OPTS.items():                    # an option's own copper: there only when it is on
        for A in o.get("add", []):
            n = leaf(A["net"])
            if A["kind"] == "pad":
                for l in A["layers"]:
                    it = ("r", n, l, list(A["rect"]))
                    FX.add(tuple(A["rect"]), it)
                    OPTOF[id(it)] = ("add", k)
                    OPTIT[k].append(it)
                    PADREF[id(it)] = (A.get("ref", f"({k})"), str(A.get("pad", "pad")))   # no "ref": no via-in-pad
            elif A["kind"] == "seg":
                it = addseg(n, A["layer"], tuple(A["a"]), tuple(A["b"]), A.get("width", LW) / 2)
                OPTOF[id(it)] = ("add", k)
                OPTIT[k].append(it)
            elif A["kind"] == "via":
                it = addcirc(n, None, A["at"][0], A["at"][1], A.get("d", 2 * VR) / 2, A.get("drill", VD))
                OPTOF[id(it)] = ("add", k)
                OPTIT[k].append(it)
            else:
                die(f"option {k}: add kind {A['kind']!r} (pad, seg or via)")
    for k, o in OPTS.items():
        if o.get("remove") and not OPTRM[k]:
            say(f"option {k}: its selectors match no fixed item")
    # every net-tied polygon (and, with "zones_fixed", every filled zone of those nets) whose box meets the
    # reach of new copper (the box, every key's region and ends, every option's adds; + 1 mm) -- by its BOX,
    # not by a vertex: a polygon whose vertices all lie far off still covers the sites inside it (board1 R_LSJ
    # r244 B1k: an option's via in a +5V_IN F.Cu polygon passed).  Every outline and its holes; edges and
    # hole edges are fixed copper (tagged: a kill reads `polygon NET LAYER`).
    ROI = list(BOX)

    def roi(x, y):
        ROI[:] = [min(ROI[0], x), min(ROI[1], y), max(ROI[2], x), max(ROI[3], y)]
    for rg in [S.get("region")] + [(S["nets"][k_] or {}).get("region") for k_ in NETS] \
            + [E_.get("region") for k_ in NETS for E_ in ((S["nets"][k_] or {}).get("ends") or [])]:
        if rg:
            roi(rg[0], rg[1])
            roi(rg[2], rg[3])
    for o_ in OPTS.values():
        for A in o_.get("add", []):
            for q in [A[k_] for k_ in ("at", "a", "b") if k_ in A] + ([A["rect"][:2], A["rect"][2:]] if "rect" in A else []):
                roi(q[0], q[1])
    ROI[:] = [ROI[0] - 1.0, ROI[1] - 1.0, ROI[2] + 1.0, ROI[3] + 1.0]
    POLYS, NECK, POLYSEG = [], {}, {}
    ZFIX = re.compile(S["zones_fixed"]) if S.get("zones_fixed") else None
    psrc = []                                    # (net, layer, SHAPE_POLY_SET, stroke half width)
    for d in b.GetDrawings():
        if d.GetClass() != "PCB_SHAPE" or d.GetNetCode() <= 0 or not d.IsOnCopperLayer() \
                or d.GetShape() != pcbnew.SHAPE_T_POLY:
            continue
        psrc.append((leaf(d.GetNetname()), b.GetLayerName(d.GetLayer()), d.GetPolyShape(), M(d.GetWidth()) / 2))
    for z in b.Zones() if ZFIX else ():
        if z.GetIsRuleArea() or z.GetNetCode() <= 0 or not ZFIX.fullmatch(leaf(z.GetNetname())):
            continue
        for lid in z.GetLayerSet().CuStack():
            if z.HasFilledPolysForLayer(lid):
                psrc.append((leaf(z.GetNetname()), b.GetLayerName(lid), z.GetFilledPolysList(lid), 0.0))
    for n, l, ps, phw, oi in [(n_, l_, p_, h_, i_) for n_, l_, p_, h_ in psrc for i_ in range(p_.OutlineCount())]:
        o = ps.Outline(oi)
        pts = [(M(o.CPoint(i).x), M(o.CPoint(i).y)) for i in range(o.PointCount())]
        if not pts or max(min(q[0] for q in pts) - ROI[2], ROI[0] - max(q[0] for q in pts),
                          min(q[1] for q in pts) - ROI[3], ROI[1] - max(q[1] for q in pts)) > 0:
            continue
        holes = []
        for hi in range(ps.HoleCount(oi)):
            h = ps.Hole(oi, hi)
            holes.append([(M(h.CPoint(i).x), M(h.CPoint(i).y)) for i in range(h.PointCount())])
        for k, D in pulls.items():
            pl = S["pulls"][k]
            if pl["net"] != n or pl["layer"] != l:
                continue
            vb, dv = pl["verts"], pl["dir"]
            mv = [i for i, (x, y) in enumerate(pts) if vb[0] <= x <= vb[2] and vb[1] <= y <= vb[3]]
            if not mv:
                continue
            vertical = abs(dv[1]) >= abs(dv[0])
            us = [pts[i][0 if vertical else 1] for i in mv]
            u0, u1 = min(us), max(us)

            def neck(pp):
                best, st = (9e9, None), 0.005
                nst = int(round((u1 - u0) / st))
                for kk in range(nst + 1):
                    c = u0 + st * kk + (st / 2 if kk == 0 else (-st / 2 if kk == nst else 0))
                    rr = runs_across(pp, c, vertical)
                    if rr:
                        lo, hi = max(rr, key=lambda r: r[1] - r[0])
                        best = min(best, (round(hi - lo, 3), round(c, 3)))
                return best
            before = neck(pts)
            nrm = math.hypot(*dv)
            pts = [(x + D * dv[0] / nrm, y + D * dv[1] / nrm) if i in mv else (x, y) for i, (x, y) in enumerate(pts)]
            after = neck(pts)
            NECK[k] = dict(net=n, layer=l, d=D, moved=len(mv), span=[round(u0, 3), round(u1, 3)],
                           neck_before=before, neck_after=after)
            say(f"--pull {k}:{D}: {len(mv)} vertices of {n} {l} moved; narrowest depth over them "
                f"{before[0]} -> {after[0]} mm")
        POLYS.append((n, l, pts, holes))
        for ring in [pts] + holes:
            for P, Q in zip(ring, ring[1:] + ring[:1]):
                POLYSEG[id(addseg(n, l, P, Q, phw))] = (n, l)
    for k in pulls:
        if k not in NECK:
            die(f"--pull {k}: no polygon of {S['pulls'][k]['net']} on {S['pulls'][k]['layer']} has a vertex in verts")

    def needs_of(it, nd):
        """an option item that fails: what the site needs of the options instead (nd: a set, or None = hard)"""
        o = OPTOF.get(id(it))
        if o is None or nd is None:
            return False
        nd.add(("on", o[1]) if o[0] == "rm" else ("off", o[1]))
        return True

    def via_ok(net, x, y, nd=None, VR=VR, VD=VD):
        """(least margin over the required gap to fixed copper, ok-by-via-spacing). nd: a set that collects the
        options a site needs (an option's item that fails is a need, not a failure).  VR, VD: the via's radius
        and drill (an alt size; default the spec's via)."""
        g, vok = 9.0, True
        for it in FX.q((x - 1.0, y - 1.0, x + 1.0, y + 1.0)):
            if it[1] == net:
                if PGAP is not None and (it[0] == "r" or (it[0] == "c" and not it[6])):
                    d = rect_pt(it[3], x, y) if it[0] == "r" else math.hypot(it[3] - x, it[4] - y) - it[5]
                    if d - VR - float(PGAP) < 0 and needs_of(it, nd):
                        continue
                    g = min(g, d - VR - float(PGAP))
                continue
            k = OK(net, it[1])
            bad = False
            if it[0] == "c":
                d = math.hypot(it[3] - x, it[4] - y) - it[5]
                if it[6] and d + it[5] < it[6] / 2 + VD / 2 + H2H:
                    bad = True
            elif it[0] == "s":
                d = psd(x, y, it[3], it[4]) - it[5]
            else:
                d = rect_pt(it[3], x, y)
            if d < VD / 2 + HCLR:               # the drill to other copper (Board Setup's hole clearance)
                bad = True
            if (bad or d - VR - k < 0) and needs_of(it, nd):
                continue
            g = min(g, d - VR - k)
            vok = vok and not bad
        for n, l, pts, hs in POLYS:
            if n != net and in_polyh(x, y, pts, hs):
                g = -1.0
        return g, vok

    def via_why(net, x, y):
        """every fixed item near a site with its margin over the required gap (for --why)."""
        out = []
        for it in FX.q((x - 1.0, y - 1.0, x + 1.0, y + 1.0)):
            if it[0] == "c":
                d = math.hypot(it[3] - x, it[4] - y) - it[5]
            elif it[0] == "s":
                d = psd(x, y, it[3], it[4]) - it[5]
            else:
                d = rect_pt(it[3], x, y)
            req = (float(PGAP) if PGAP is not None else 0.0) if it[1] == net else OK(net, it[1])
            if it[1] == net and (PGAP is None or not (it[0] == "r" or (it[0] == "c" and not it[6]))):
                continue
            kl = "track" if it[0] == "s" else ("via" if it[0] == "c" and it[6] else "pad")
            out.append((round(d - VR - req, 4), it[:3] + (kl + ("(rm)" if OPTOF.get(id(it), ("",))[0] == "rm" else ""),)))
        return out

    def link_ok(net, pts, hw, layer, extra=0.0, nd=None):
        """least margin over the required gap of a polyline on a layer (extra: added to every gap; nd: as via_ok)."""
        g = 9.0
        for n, l, pp, hs in POLYS:
            if n != net and l == layer and any(in_polyh(*q, pp, hs) for q in pts):
                return -1.0
        for A, B in zip(pts, pts[1:]):
            bb = (min(A[0], B[0]) - 0.8, min(A[1], B[1]) - 0.8, max(A[0], B[0]) + 0.8, max(A[1], B[1]) + 0.8)
            for it in FX.q(bb):
                if it[1] == net:
                    continue
                k = OK(net, it[1]) - extra
                if it[0] == "c":
                    if it[2] is None or it[2] == layer:
                        e = psd(it[3], it[4], A, B) - it[5] - hw - k
                    else:
                        continue
                elif it[0] == "s":
                    if it[2] == layer:
                        e = ssd(A, B, it[3], it[4]) - it[5] - hw - k
                    else:
                        continue
                elif it[2] == layer:
                    e = rect_seg(it[3], A, B) - hw - k
                else:
                    continue
                if e < 0 and needs_of(it, nd):
                    continue
                g = min(g, e)
            if g < 0:
                return g
        return g

    # ------------------------------------------------------------ the exit lanes (exitlane.py's judge)
    LANES, balls, pre, R, LANE_LAYER = [], collections.OrderedDict(), [], None, None
    XL = S.get("exit_lanes")
    if XL:
        ents = [x for x in (EL.load_spec(RB.dir) or []) if x["ref"] == XL["ref"]]
        e = dict(ents[0]) if ents else {"ref": XL["ref"]}
        if gate_o:
            e["gate"] = gate_o
        R = EL.judge_entry(RB, e)
        LANE_LAYER = R.get("layer") or LL
        excl = {RN(k) for k in NETS} | set(XL.get("exclude_nets", []))
        xr, yr = XL.get("x") or [-1e9, 1e9], XL.get("y") or [-1e9, 1e9]
        sides = XL.get("side")
        sides = [sides] if isinstance(sides, str) else sides
        LANES = [L for L in R["lanes"] if (not sides or L["side"] in sides)
                 and xr[0] <= L["seg"][0] <= xr[1] and yr[0] <= L["seg"][1] <= yr[1]
                 and L["ball"] not in R["routed"] and leaf(L["net"]) not in excl]
        for L in LANES:
            v = balls.setdefault(L["ball"], dict(net=leaf(L["net"]), ring=L["ring"], keys=[], plan_keys=[],
                                                 x=R["balls"][L["ball"]]["x"]))
            k = list(L["key"])
            if k not in v["keys"]:
                v["keys"].append(k)
            if L.get("tag") == "plan" and k not in v["plan_keys"]:
                v["plan_keys"].append(k)
        pre = sorted({(bb, tuple(k)) for bb, k in R["blocked"] if bb in balls})
        say(f"exit gate {R['gate']} ({XL['ref']}): {len(LANES)} lanes of {len(balls)} balls outside the nets, "
            f"{len(pre)} shut by the board already; rule {R['rule'].source}")
        say("base board's shut balls (solve leaves them free, as route.py check does): " + "; ".join(
            f"{g_} {len(set(R['gate_balls'][g_]) & set(balls))}" for g_ in GATES))
    NEED = {}

    def need(L, net):
        k = (L["net"], net)
        if k not in NEED:
            NEED[k] = R["rule"].width(L["net"]) / 2 + R["rule"].clearance(L["net"], FULL.get(net, net))
        return NEED[k]

    def blocks(net, via, segs, VR=VR):
        """(ball, key) pairs shut: via = (x, y) or None, segs = [(A, B, hw, layer)]; VR: the via's radius."""
        out = set()
        for L in LANES:
            s = L["seg"]
            nd = need(L, net) - 1e-4
            if via and EL.pt_seg(via[0], via[1], s) - VR < nd:
                out.add((L["ball"], tuple(L["key"])))
                continue
            for A, B, hw, lay in segs:
                if lay == LANE_LAYER and EL.seg_seg(s, (A[0], A[1], B[0], B[1])) - hw < nd:
                    out.add((L["ball"], tuple(L["key"])))
                    break
        return sorted(out)

    # ------------------------------------------------------------ the board edge (route.py check's edge rules)
    XB = [BOX[0] - 4, BOX[1] - 4, BOX[2] + 4, BOX[3] + 4]   # every new copper's reach: box, key pads, ends, adds

    def grow(x, y, g):
        XB[:] = [min(XB[0], x - g), min(XB[1], y - g), max(XB[2], x + g), max(XB[3], y + g)]
    for key in NETS:
        d = S["nets"][key] or {}
        if d.get("pad") in pads:
            grow(*pads[d["pad"]][:2], 4)
        for E in d.get("ends") or []:
            for q in ([] if E.get("rel") else E["pts"]):
                grow(q[0], q[1], 4)
    for o in OPTS.values():
        for A in o.get("add", []):
            for q in [A[k_] for k_ in ("at", "a", "b") if k_ in A] + ([A["rect"][:2], A["rect"][2:]] if "rect" in A else []):
                grow(q[0], q[1], 1)
    EG = [(e0, e1) for e0, e1 in RB.edge_segs() if rect_seg(XB, e0, e1) <= max(EDGE_CU, float(EDGE_H or 0)) + 1.0]
    say(f"board edge: copper {EDGE_CU} mm ({EDGE_SRC}), hole "
        + (f"{EDGE_H} mm ({EDGE_HSRC})" if EDGE_H is not None else "not tested (no hole_to_edge in placement.json)")
        + f"; {len(EG)} outline segment(s) within reach")

    def edge_seg(A, B, hw):
        """a track's copper to the board edge, less the minimum (< 0: too near)"""
        return RT.edge_clearance(EG, tuple(A), tuple(B), hw) - EDGE_CU if EG else 9.0

    def edge_via(x, y, r, drill):
        """(margin, "copper"|"hole") of a via to the board edge"""
        if not EG:
            return 9.0, ""
        c = RT.edge_clearance(EG, (x, y), None, r) - EDGE_CU
        h = RT.edge_clearance(EG, (x, y), None, drill / 2) - float(EDGE_H) if EDGE_H is not None and drill else 9.0
        return (c, "copper") if c <= h else (h, "hole")

    # ------------------------------------------------------------ vialink's own test on new copper
    FMn, VV = pcbnew.FromMM, pcbnew.VECTOR2I
    OUTER = {b.GetLayerName(pcbnew.F_Cu): pcbnew.F_Cu, b.GetLayerName(pcbnew.B_Cu): pcbnew.B_Cu}

    class _Seg:                                  # a track not on the board, as vialink's walk reads one
        def __init__(s_, u):
            s_.m_Uuid, s_.u = s_, u

        def AsString(s_):
            return s_.u

    class _Pad:                                  # a pad an option adds, as vialink reads a pad
        def __init__(s_, rect):
            s_.ps = pcbnew.SHAPE_POLY_SET()
            s_.ps.NewOutline()
            for px, py in ((rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])):
                s_.ps.Append(FMn(px), FMn(py))

        def GetEffectivePolygon(s_, *a_):
            return s_.ps

        def GetOrientation(s_):
            return s_

        def AsDegrees(s_):
            return 0.0

    def vl_judge(net, x, y, r, segs, vias=(), add_pads=(), rm=frozenset(), bend_ok=False):
        """vialink.walk + judge_link on the new tracks segs [(A, B, hw, layer)] of a new via at (x, y), radius r:
        None when every link walked passes (a 45 too unless the guide's via_link diag is "never"; a field part's
        pad, the pad the via stands in, an inner layer and a run over LINK_MAX are not judged -- route.py check's
        vialink gate does not judge them), else "KIND REF.PAD".  vias: the net's other vias [(x, y, r)];
        add_pads: [(REF.NUM, layer, rect)] an option adds; rm: the pads (REF.NUM) an option takes away.
        bend_ok: a via-link EXCEPTION site (link style straight45 + "exception": true) -- its bend is not judged
        (via-angle; or via-offset with the link out of the pad's centre: the jog lies inside the via's copper, so
        vialink walks one axial piece ending off the via centre); everything else (the link out of the pad
        centre, pad gap, clearances, edge) is, as for any site."""
        vp = (FMn(x), FMn(y))
        for lname, lid in OUTER.items():
            sg = [q for q in segs if q[3] == lname]
            if not sg:
                continue
            geo = []
            for i, (A, B, hw, _l) in enumerate(sg):
                m_ = _Seg(f"s{i}")
                geo.append((m_, m_.u, (FMn(A[0]), FMn(A[1])), (FMn(B[0]), FMn(B[1])), FMn(2 * hw)))
            np_ = [(nm, p) for nm, p, px, py in PADOBJ.get((net, lid), ())
                   if nm not in rm and math.hypot(px - x, py - y) < VL.LINK_MAX + 2]
            np_ += [(nm, _Pad(rc)) for nm, l_, rc in add_pads if l_ == lname]
            host = {nm for nm, p in np_ if p.GetEffectivePolygon(lid).Contains(VV(*vp))}
            vn = [(vp, FMn(r))] + [((FMn(a_), FMn(b_)), FMn(r_)) for a_, b_, r_ in vias]
            for nm, p, chain, via_end in VL.walk(vp, FMn(r), geo, vn, np_, lid):
                if nm in host or nm.split(".")[0] in VL_FIELD:
                    continue
                j = VL.judge_link(nm, p, lid, chain, via_end, vp)
                if j is None or j[0] == "skip" or (j[0] == "via-45" and VL_DIAG != "never"):
                    continue
                if bend_ok and (j[0] == "via-angle" or (j[0] == "via-offset" and j[1].get("off_pad", 9) < 0.01)):
                    continue                     # the bend, or its jog inside the via's copper (out of the pad centre)
                return f"{j[0]} {nm}"
        return None

    # ------------------------------------------------------------ ends
    ENDS = {}
    SCLR = S.get("stub_clearance")
    for key in NETS:
        n = RN(key)
        d = S["nets"][key] or {}
        org = None
        if d.get("pad"):
            if d["pad"] not in pads:
                die(f"{key}: pad {d['pad']} is not on the board")
            org = pads[d["pad"]][:2]
            if pads[d["pad"]][2] != n:
                die(f"{n}: pad {d['pad']} is on net {pads[d['pad']][2]}")
        es = d.get("ends") or [{"pts": [[0, 0]], "rel": True}]
        ENDS[key] = []
        for E in es:
            if E.get("rel") and org is None:
                die(f"{n}: a relative end needs \"pad\"")
            sh = E.get("shift") or [0.0, 0.0]          # an end that moves with an option (a part shifted)
            P = [((org[0] + p[0], org[1] + p[1]) if E.get("rel") else (p[0], p[1])) for p in E["pts"]]
            P = [(x + sh[0], y + sh[1]) for x, y in P]
            P = [(round(x, 4), round(y, 4)) for x, y in P]
            hw, lay = E.get("width", LW) / 2, E.get("layer", LL)
            segs = [(p, q, hw, lay) for p, q in zip(P, P[1:])]
            ok = True
            if len(P) > 1:
                extra = (clr(n, n) - float(SCLR)) if SCLR is not None and FLAT is not None else 0.0
                if SCLR is not None and FLAT is None:
                    extra = max(0.0, max(MINCLR, cls_clr(n)) - float(SCLR))
                ok = link_ok(n, P, hw, lay, extra) >= 0 and min(edge_seg(p, q, hw) for p, q in zip(P, P[1:])) >= 0
            lk = {**LINK, **(d.get("link") or {}), **(E.get("link") or {})}   # per key, per end: the link's own terms
            style_ok(lk.get("style", STYLE), f"{key}: link", bool(lk.get("exception")))
            for k in (E.get("opt_on") or []) + (E.get("opt_off") or []):
                if k not in OPTS:
                    die(f"{key}: end option {k!r} is not in the spec's options")
            eneeds = {("on", (k,)) for k in E.get("opt_on") or []} | {("off", k) for k in E.get("opt_off") or []}
            ENDS[key].append(dict(x=P[-1][0], y=P[-1][1], pts=[list(p) for p in P], segs=segs, ok=ok, needs=eneeds,
                                  blocks=blocks(n, None, segs), ll=lk.get("layer", LL), ax=lk.get("axis", AX),
                                  style=lk.get("style", STYLE), dxw=float(lk.get("max_lateral", DXW)),
                                  pad=d.get("pad"),
                                  maxlen=lk.get("max_len", MAXLEN), reg=E.get("region") or d.get("region") or REG))
        say(f"{key}: ends " + ", ".join(f"({E['x']}, {E['y']}){'' if E['ok'] else ' FAILS'}"
                                        f"{' blocks ' + str(len(E['blocks'])) if E['blocks'] else ''}" for E in ENDS[key]))

    def shapes(ex, ey, x, y, AX=AX, STYLE=STYLE, DXW=DXW):
        u, v, ue, ve = (x, y, ex, ey) if AX == "y" else (y, x, ey, ex)       # v runs along the axis
        du, dv = abs(u - ue), abs(v - ve)
        out = []
        if du < 1e-9:
            if dv > 1e-9:
                out.append([(ue, ve), (u, v)])
        elif STYLE in ("diag45", "straight45") and du <= DXW + 1e-9 and abs(dv - du) < 1e-6:
            out.append([(ue, ve), (u, v)])           # ONE 45-degree segment (vialink: one piece)
        elif STYLE == "straight45" and du <= DXW + 1e-9 and dv > du + 1e-9:
            sv = 1 if v > ve else -1                 # an axial run + a 45, either order: a via-link EXCEPTION
            out.append([(ue, ve), (ue, v - sv * du), (u, v)])   # (style_ok admits it only with "exception": true)
            out.append([(ue, ve), (u, ve + sv * du), (u, v)])
        if AX != "y":
            out = [[(q[1], q[0]) for q in p] for p in out]
        return out

    def span(lo, hi, o, g):
        """grid points o + k*g within [lo, hi]"""
        k0, k1 = math.ceil((lo - o) / g - 1e-9), math.floor((hi - o) / g + 1e-9)
        return [round(o + g * k, 4) for k in range(k0, k1 + 1)]

    def needs_json(nd):
        return sorted([k, list(v) if k == "on" else v] for k, v in nd)

    def list_key(key):
        """every candidate site of one key (no ids): run in a fork worker, one key a task."""
        out, msgs = [], []
        n = RN(key)
        for ei, E in enumerate(ENDS[key]):
            if not E["ok"]:
                continue
            ex, ey = E["x"], E["y"]
            AXe, STe, DXe, MLe, LLe, REG = E["ax"], E["style"], E["dxw"], E["maxlen"], E["ll"], E["reg"]
            lat = DXe if STe in ("diag45", "straight45") else 0.0
            if AXe == "y":
                xs = span(max(REG[0], ex - lat), min(REG[2], ex + lat), ex, GRID)
                ys = span(REG[1], REG[3], ey, GRID)
            else:
                xs = span(REG[0], REG[2], ex, GRID)
                ys = span(max(REG[1], ey - lat), min(REG[3], ey + lat), ey, GRID)
            best, kill, nedge = {}, collections.Counter(), 0
            for x in xs:
                for y in ys:
                    shp = shapes(ex, ey, x, y, AXe, STe, DXe)
                    if not shp:
                        continue
                    std_ok = False
                    for ai, r_, d_, ac_, od_ in [(None, VR, VD, 0.0, False)] + alts_at(key, x, y):
                        if ai is not None and od_ and std_ok:
                            continue                 # only_dead: an alt size only where the spec's via fails
                        nd = set(E["needs"])
                        g, vok = via_ok(n, x, y, nd if OPTS else None, r_, d_)
                        why = ai is None and any(abs(x - wx) < 1e-6 and abs(y - wy) < 1e-6 for wx, wy in WHY)
                        if why:
                            msgs.append(f"WHY {key} ({x}, {y}): via margin {g:.4f}, drill/hole ok {vok}; nearest: " + "; ".join(
                                f"{it[0]} {it[1]} {it[2]} gap-req {gap:.4f}" for gap, it in sorted(via_why(n, x, y))[:4]))
                        if ai is None and (g < 0 or not vok) and (key in WHYK or "all" in WHYK) and (
                                MLe is None or abs(x - ex) + abs(y - ey) <= MLe + 1e-9):
                            ks = {f"{it[1]}/{it[2] or 'via'}/{it[3]}" for gap, it in via_why(n, x, y) if gap < 0}
                            if len({k.split("/")[0] for k in ks}) == 1:      # one net alone kills this site
                                kill.update(ks)
                        if g < 0 or not vok:
                            continue
                        if EG and edge_via(x, y, r_, d_)[0] < 0:
                            nedge += 1
                            continue
                        bk = (x, y, ai)
                        for pts in shp:
                            Ln = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(pts, pts[1:]))
                            if MLe is not None and Ln > MLe + 1e-9:
                                continue
                            if EG and min(edge_seg(p, q, LW / 2) for p, q in zip(pts, pts[1:])) < 0:
                                nedge += 1
                                continue
                            nl = set(nd)
                            if bk in best and best[bk][0] <= Ln and len(best[bk][2]) <= len(nl):
                                continue
                            if link_ok(n, pts, LW / 2, LLe, 0.0, nl if OPTS else None) < 0:
                                if ai is None and (key in WHYK or "all" in WHYK):
                                    kill["(link)"] += 1
                                if why:
                                    msgs.append(f"WHY {key} ({x}, {y}): link {pts} on {LLe} margin {link_ok(n, pts, LW / 2, LLe):.4f}")
                                continue
                            if bk in best and (len(best[bk][2]), best[bk][0]) <= (len(nl), Ln):
                                continue
                            best[bk] = (Ln, pts, nl, r_, d_, ac_)
                        if ai is None and bk in best:
                            std_ok = True
            nvl = collections.Counter()
            for bk in list(best):
                x, y, ai = bk
                pts = best[bk][1]
                w_ = vl_judge(n, x, y, best[bk][3], E["segs"] + [(p, q, LW / 2, LLe) for p, q in zip(pts, pts[1:])],
                              bend_ok=len(pts) > 2)
                if w_:
                    nvl[w_.split()[0]] += 1
                    del best[bk]
                    if any(abs(x - wx) < 1e-6 and abs(y - wy) < 1e-6 for wx, wy in WHY):
                        msgs.append(f"WHY {key} ({x}, {y}){'' if ai is None else ' alt ' + str(ai)}: vialink {w_}")
            if nedge or nvl:
                msgs.append(f"{key} end {ei}: dropped {nedge} site(s) at the board edge, "
                            f"{sum(nvl.values())} by vialink" + (f" ({dict(nvl)})" if nvl else ""))
            if kill:
                msgs.append(f"WHYKEY {key} end {ei}: {len(best)} sites; sites one net alone kills (within max_len; net/layer/kind, (rm): an option removes it): "
                    + ", ".join(f"{k} x{v}" for k, v in kill.most_common(8)))
            for (x, y, ai), (Ln, pts, nl, r_, d_, ac_) in best.items():
                lsegs = [(p, q, LW / 2, LLe) for p, q in zip(pts, pts[1:])]
                s45 = any(abs(q[0] - p[0]) > 1e-9 and abs(q[1] - p[1]) > 1e-9 for p, q in zip(pts, pts[1:]))
                bl = sorted(set(E["blocks"]) | set(blocks(n, (x, y), lsegs, r_)))
                ng = min([math.hypot(gx - x, gy - y) for gx, gy in gnd_vias] or [9e9])
                exc = len(pts) > 2                   # a bent link: only straight45 + "exception" draws one
                out.append(dict(net=n, key=key, end=ei, ex=ex, via=[x, y], link=[list(p) for p in pts],
                                  s45=s45, layer=LLe, **({"exc": True, "pad": E["pad"]} if exc else {}),
                                  **({"alt": ai, "vr": r_, "vd": d_, "acost": ac_} if ai is not None else {}),
                                  len=round(Ln, 4), segs=[[list(p), list(q), hw, l] for p, q, hw, l in E["segs"] + lsegs],
                                  blocks=[[bb, list(k)] for bb, k in bl], gnd=round(ng, 4),
                                  **({"needs": needs_json(nl)} if nl else {})))
        return out, msgs

    for nn_ in set(FULL) | {gnd_net} | {it[1] for c_ in FX.c.values() for it in c_}:
        cls_clr(nn_)                             # every class lookup made here, before the workers fork
    cands = []
    for key, (got, msgs) in zip(NETS, fork_map(list_key, NETS, JOBS)):
        for m_ in msgs:
            say(m_)
        for c_ in got:
            c_["id"] = len(cands)
            cands.append(dict(id=c_.pop("id"), **c_))
        say(f"{key}: {len(got)} candidate sites ({sum(1 for c in got if not c['blocks'])} shut no lane"
            f"{', %d at an alt via size' % sum(1 for c in got if c.get('alt') is not None) if VALT else ''})"
            f"  t={time.time() - T0:.0f}s")

    # ------------------------------------------------------------ GND stitches
    G = S.get("gnd")
    stitches, GR = [], None
    if G:
        GR = float(G.get("reach", 1.4))
        zs = [z for z in b.Zones() if not z.GetIsRuleArea()]
        pcbnew.ZONE_FILLER(b).Fill(zs)
        cu = [b.GetLayerName(l) for l in b.GetEnabledLayers().CuStack()]
        want = cu[1:-1] if G.get("layers", "inner") == "inner" else list(G["layers"])
        gz = [(z, l) for z in zs if leaf(z.GetNetname()) == G.get("net", "GND") for l in z.GetLayerSet().CuStack()
              if b.GetLayerName(l) in want]

        def in_pour(x, y):
            v = pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))
            return sorted({b.GetLayerName(l) for z, l in gz if z.HitTestFilledArea(l, v)})
        needy = [c for c in cands if c["gnd"] > GR]
        CI = Idx()
        for c in needy:
            CI.add((c["via"][0] - GR, c["via"][1] - GR, c["via"][0] + GR, c["via"][1] + GR), c)
        gb, gg = G.get("box") or BOX, float(G.get("grid", 0.05))
        for x in span(gb[0], gb[2], gb[0], gg):
            for y in span(gb[1], gb[3], gb[1], gg):
                cov = [c["id"] for c in CI.q((x, y, x, y)) if math.hypot(c["via"][0] - x, c["via"][1] - y) <= GR]
                if not cov:
                    continue
                g, vok = via_ok(G.get("net", "GND"), x, y)
                if g < 0 or not vok or (EG and edge_via(x, y, VR, VD)[0] < 0):
                    continue
                pl = in_pour(x, y)
                if not pl:
                    continue
                stitches.append(dict(id=len(cands) + len(stitches), net=G.get("net", "GND"), via=[x, y], cov=cov,
                                     pour=pl, segs=[], blocks=[[bb, list(k)] for bb, k in blocks(G.get("net", "GND"), (x, y), [])]))
        say(f"{len(stitches)} {G.get('net', 'GND')} stitch candidates for {len(needy)} sites with no "
            f"{G.get('net', 'GND')} via within {GR}  t={time.time() - T0:.0f}s")

    # ------------------------------------------------------------ movable lines
    lopts = []
    for k in lines:
        Ld = S["lines"][k]
        lw = float(Ld.get("width", LW))
        got = 0
        for c in span(Ld["at"][0], Ld["at"][1], Ld["at"][0], float(Ld.get("grid", GRID))):
            pts = [(c, Ld["span"][0]), (c, Ld["span"][1])] if Ld.get("dir", "v") == "v" else \
                  [(Ld["span"][0], c), (Ld["span"][1], c)]
            if link_ok(Ld["net"], pts, lw / 2, Ld["layer"]) < 0 or (EG and edge_seg(pts[0], pts[1], lw / 2) < 0):
                continue
            sg = [(pts[0], pts[1], lw / 2, Ld["layer"])]
            lopts.append(dict(id=len(cands) + len(stitches) + len(lopts), line=k, net=Ld["net"], at=c,
                              segs=[[list(p), list(q), hw, l] for p, q, hw, l in sg],
                              blocks=[[bb, list(kk)] for bb, kk in blocks(Ld["net"], None, sg)]))
            got += 1
        say(f"--line {k}: {got} legal positions: " + ",".join(str(o["at"]) for o in lopts if o["line"] == k))
        if not got:
            die(f"--line {k}: no legal position for {Ld['net']} on {Ld['layer']} in {Ld['at']}", 3)

    # ------------------------------------------------------------ the options: what each needs, kills or shuts
    def item_gap(it, jt):
        """copper-to-copper distance of two fixed items, None when they share no layer"""
        if it[0] != "c" and jt[0] == "c":
            it, jt = jt, it
        li, lj = it[2], jt[2]
        if li is not None and lj is not None and li != lj:
            return None
        if it[0] == "c":
            if jt[0] == "c":
                return math.hypot(it[3] - jt[3], it[4] - jt[4]) - it[5] - jt[5]
            if jt[0] == "s":
                return psd(it[3], it[4], jt[3], jt[4]) - it[5] - jt[5]
            return rect_pt(jt[3], it[3], it[4]) - it[5]
        if it[0] == "s" and jt[0] == "s":
            return ssd(it[3], it[4], jt[3], jt[4]) - it[5] - jt[5]
        if it[0] == "r" and jt[0] == "r":
            a, b2 = it[3], jt[3]
            return math.hypot(max(0.0, a[0] - b2[2], b2[0] - a[2]), max(0.0, a[1] - b2[3], b2[1] - a[3]))
        sg, rc = (it, jt) if it[0] == "s" else (jt, it)
        return rect_seg(rc[3], sg[3], sg[4]) - sg[5]

    def item_bb(it):
        if it[0] == "c":
            return (it[3] - it[5], it[4] - it[5], it[3] + it[5], it[4] + it[5])
        if it[0] == "s":
            return (min(it[3][0], it[4][0]) - it[5], min(it[3][1], it[4][1]) - it[5],
                    max(it[3][0], it[4][0]) + it[5], max(it[3][1], it[4][1]) + it[5])
        return tuple(it[3])
    def viapad(it, jt):
        """an option's via (it) against a pad of its OWN net (jt): None when legal -- the via's copper keeps pad_gap
        from the pad, or the via stands in the pad of a part via_in_pad allows, centred (its copper wholly inside
        the pad, or its centre within centre_tol of the pad's) -- else why it is not (guide's via-to-pad gap,
        14_fab's via-in-pad parts).  A same-net TRACK on a pad is its connection and is never judged here."""
        x, y, r = it[3], it[4], it[5]
        ref, num = PADREF[id(jt)]
        if jt[0] == "r":
            R_ = jt[3]
            d0 = rect_pt(R_, x, y)
            inside, cx, cy = d0 <= 1e-9, (R_[0] + R_[2]) / 2, (R_[1] + R_[3]) / 2
            whole = inside and min(x - r - R_[0], R_[2] - x - r, y - r - R_[1], R_[3] - y - r) >= -1e-6
            d = d0 - r
        else:
            dc = math.hypot(jt[3] - x, jt[4] - y)
            inside, cx, cy, whole = dc <= jt[5], jt[3], jt[4], dc + r <= jt[5] + 1e-6
            d = dc - jt[5] - r
        if not inside:
            return None if d - float(PGAP) >= -1e-9 else f"viapad {ref}.{num} (gap {d - float(PGAP):.4f})"
        if not VIP_REFS.fullmatch(ref):
            return f"viapad {ref}.{num} (in the pad; {ref} may not hold a via, via_in_pad {VIP_REFS.pattern})"
        off = math.hypot(x - cx, y - cy)
        if not whole and off > VIP_TOL + 1e-9:
            return f"viapad {ref}.{num} (in the pad, {off:.3f} off its centre and over its edge)"
        return None

    ONEG = {k: o.get("group") for k, o in OPTS.items()}
    optout = {}
    for k, o in OPTS.items():
        nd, dead, excl, bl, dby = set(), [], set(), set(), collections.Counter()
        for it in OPTIT[k]:
            bb = item_bb(it)
            vp_seen = set()
            for jt in FX.q((bb[0] - 0.8, bb[1] - 0.8, bb[2] + 0.8, bb[3] + 0.8)):
                if jt is it:
                    continue
                if jt[1] == it[1]:                # own net: only an option VIA against a PAD is judged (via-to-pad)
                    if PGAP is None or it[0] != "c" or not it[6] or id(jt) not in PADREF \
                            or PADREF[id(jt)] in vp_seen:
                        continue
                    w = viapad(it, jt)
                    if w is None:
                        continue
                    vp_seen.add(PADREF[id(jt)])  # a through pad is one item a layer: judged once
                    oj = OPTOF.get(id(jt))
                    if oj and oj[0] == "rm" and k in oj[1]:
                        continue                 # the option takes that pad away itself
                    if oj is None or (oj[0] == "add" and oj[1] == k):
                        dby[w] += 1
                        dead.append(f"{it[1]} via ({it[3]}, {it[4]}): {w}")
                    elif oj[0] == "rm":
                        nd.add(("on", oj[1]))    # legal once one of the options that remove that pad is on
                    elif ONEG.get(k) is None or ONEG.get(oj[1]) != ONEG.get(k):
                        excl.add(oj[1])
                    continue
                oj = OPTOF.get(id(jt))
                if oj and oj[0] == "add" and oj[1] == k:
                    continue
                e = item_gap(it, jt)
                if e is None or e - OK(it[1], jt[1]) >= 0:
                    continue
                if oj is None:                   # copper no option removes: the option can never be on
                    if id(jt) in POLYSEG:            # a polygon's edge (or a hole's)
                        dby["polygon %s %s" % POLYSEG[id(jt)]] += 1
                    else:
                        dby[f"{jt[1]}/{jt[2] or 'via'}/{ {'c': 'via|pad', 's': 'track', 'r': 'pad'}[jt[0]] }"] += 1
                    dead.append(f"{it[1]} {it[0]} on {it[2] or 'all'} vs {jt[1]} {jt[0]} on {jt[2] or 'all'} "
                                f"gap {e - OK(it[1], jt[1]):.3f}")
                elif oj[0] == "rm":
                    if k not in oj[1]:
                        nd.add(("on", oj[1]))
                elif ONEG.get(k) is None or ONEG.get(oj[1]) != ONEG.get(k):
                    excl.add(oj[1])
            # inside a polygon of another net on a layer the item is on (a via: every layer; a pad, a track:
            # its own) -- the edges above catch copper near an edge, not copper wholly inside
            if it[0] == "c":
                probe = [(it[3], it[4])]
            elif it[0] == "s":
                probe = [it[3], it[4], ((it[3][0] + it[4][0]) / 2, (it[3][1] + it[4][1]) / 2)]
            else:
                r_ = it[3]
                probe = [(r_[0], r_[1]), (r_[2], r_[1]), (r_[2], r_[3]), (r_[0], r_[3]), ((r_[0] + r_[2]) / 2, (r_[1] + r_[3]) / 2)]
            for pn_, pl_, pp_, ph_ in POLYS:
                if pn_ != it[1] and (it[2] is None or it[2] == pl_) and any(in_polyh(*q, pp_, ph_) for q in probe):
                    dby[f"polygon {pn_} {pl_}"] += 1
                    dead.append(f"{it[1]} {it[0]} on {it[2] or 'all'} inside the {pn_} polygon on {pl_}")
            if it[0] == "c":
                bl |= set(blocks(it[1], (it[3], it[4]), []))
            elif it[0] == "s":
                bl |= set(blocks(it[1], None, [(it[3], it[4], it[5], it[2])]))
        for it in OPTIT[k] if EG else ():      # the board edge (route.py check's edge rules)
            if it[0] == "c":
                e_, kd = edge_via(it[3], it[4], it[5], it[6])
                at_ = f"via ({it[3]}, {it[4]})"
            elif it[0] == "s":
                e_, kd, at_ = edge_seg(it[3], it[4], it[5]), "copper", f"track {list(it[3])}-{list(it[4])}"
            else:
                r_ = it[3]
                cs_ = [(r_[0], r_[1]), (r_[2], r_[1]), (r_[2], r_[3]), (r_[0], r_[3])]
                e_, kd, at_ = min(edge_seg(cs_[i], cs_[(i + 1) % 4], 0.0) for i in range(4)), "copper", f"pad {list(r_)}"
            if e_ < 0:
                w = f"edge {kd} {at_.split()[0]}"
                dby[w] += 1
                dead.append(f"{it[1]} {at_}: {w} ({e_:.3f} under {EDGE_CU if kd == 'copper' else EDGE_H})")
        ovias = [it for it in OPTIT[k] if it[0] == "c" and it[6]]
        if ovias:                                # its own vias' links, by vialink's own walk and judge
            rmp = {f"{PADREF[id(jt)][0]}.{PADREF[id(jt)][1]}" for jt in RMIT[k] if id(jt) in PADREF}
            apads = [(f"{PADREF[id(it)][0]}.{PADREF[id(it)][1]}", it[2], it[3]) for it in OPTIT[k] if it[0] == "r"]
            for it in ovias:
                sg = [(jt[3], jt[4], jt[5], jt[2]) for jt in OPTIT[k] if jt[0] == "s" and jt[1] == it[1]]
                if not sg:
                    continue
                vs = [(jt[3], jt[4], jt[5]) for jt in ovias if jt is not it and jt[1] == it[1]]
                for jt in FX.q((it[3] - 4, it[4] - 4, it[3] + 4, it[4] + 4)):
                    oj = OPTOF.get(id(jt))
                    if jt[0] == "c" and jt[6] and jt[1] == it[1] and not (oj and (oj[0] == "add" or k in oj[1])):
                        vs.append((jt[3], jt[4], jt[5]))
                w = vl_judge(it[1], it[3], it[4], it[5], sg, vs, apads, rmp)
                if w:
                    dby[f"vialink {w}"] += 1
                    dead.append(f"{it[1]} via ({it[3]}, {it[4]}): vialink {w}")
        # its tracks onto a FIXED via of their net (a join onto the board's via): that via's new links walked and
        # judged too -- a link ending off the via's centre (board1 R_LSJ r244 C63_50: a VDD_SOC 45 ended 0.19 off
        # its join via) fails route.py check's vialink gate like one onto a new via
        osg = collections.defaultdict(list)
        for jt in OPTIT[k]:
            if jt[0] == "s":
                osg[jt[1]].append((jt[3], jt[4], jt[5], jt[2]))
        if osg:
            rmp = {f"{PADREF[id(jt)][0]}.{PADREF[id(jt)][1]}" for jt in RMIT[k] if id(jt) in PADREF}
            apads = [(f"{PADREF[id(it)][0]}.{PADREF[id(it)][1]}", it[2], it[3]) for it in OPTIT[k] if it[0] == "r"]
        for n_, sg in osg.items():
            xs_ = [q[0][0] for q in sg] + [q[1][0] for q in sg]
            ys_ = [q[0][1] for q in sg] + [q[1][1] for q in sg]
            fv = []
            for jt in FX.q((min(xs_) - 1, min(ys_) - 1, max(xs_) + 1, max(ys_) + 1)):
                oj = OPTOF.get(id(jt))
                if jt[0] == "c" and jt[6] and jt[1] == n_ and not (oj and (oj[0] == "add" or k in oj[1])):
                    fv.append(jt)
            for jt in fv:
                if not any(psd(jt[3], jt[4], A, B) <= jt[5] + hw + 1e-6 for A, B, hw, _l in sg):
                    continue                     # no new track of its net touches it
                vs = [(q[3], q[4], q[5]) for q in fv if q is not jt] + \
                     [(q[3], q[4], q[5]) for q in OPTIT[k] if q[0] == "c" and q[6] and q[1] == n_]
                w = vl_judge(n_, jt[3], jt[4], jt[5], sg, vs, apads, rmp)
                if w:
                    dby[f"vialink {w}"] += 1
                    dead.append(f"{n_} board via ({jt[3]}, {jt[4]}): vialink {w}")
        for kk in o.get("drop", []):
            if kk not in NETS:
                die(f"option {k}: drop {kk!r} is not a key")
        for kk in o.get("excl", []):             # the spec's own exclusions: what copper cannot show (two parts' courtyards)
            if kk not in OPTS:
                die(f"option {k}: excl {kk!r} is not an option")
            if kk != k and (ONEG.get(k) is None or ONEG.get(kk) != ONEG.get(k)):
                excl.add(kk)
        optout[k] = dict(cost=float(o.get("cost", 0.0)), group=o.get("group"), removes=OPTRM[k], adds=len(OPTIT[k]),
                         drop=list(o.get("drop", [])), needs=needs_json(nd), excl=sorted(excl), dead=dead[:5],
                         dead_by=dict(dby.most_common()),
                         blocks=[[b_, list(kk)] for b_, kk in sorted(bl)])
    if OPTS:
        say(f"{len(OPTS)} options: {sum(1 for v in optout.values() if v['dead'])} dead (their copper hits fixed copper), "
            f"{sum(1 for v in optout.values() if v['needs'])} need another, "
            f"{sum(1 for v in optout.values() if v['excl'])} exclude another")
        for k, v in optout.items():               # what kills each dead option: the copper a rip option would have to take
            if v["dead"]:
                say(f"  DEAD {k}: " + ", ".join(f"{q} x{c}" for q, c in list(v["dead_by"].items())[:8]))

    # ------------------------------------------------------------ pairwise conflicts: the `conf` step (numpy, .venv)
    items = cands + stitches + lopts
    NETL = sorted({it["net"] for it in items} | {gnd_net})
    pairing = dict(nets=NETL, ok=[[OK(p, q) for q in NETL] for p in NETL], vsep=[[vsep(p, q) for q in NETL] for p in NETL],
                   vr=VR, vd=VD, h2h=H2H, clr=[[clr(p, q) for q in NETL] for p in NETL], dom_window=int(S.get("dom_window", 120)), dom_reach=float(S.get("dom_reach", 0.11)))
    pcb = Path(RB.pcb)
    out = dict(tool="sitesolve", args=a, spec=str(spec_p), board=str(bdir),
               board_sha1=hashlib.sha1(pcb.read_bytes()).hexdigest()[:12],
               via_alt=VALT,
               rules=dict(clearance=FLAT if FLAT is not None else "classes", margin=MARG, via=VIA, link_width=LW,
                          min_clearance=MINCLR, hole_to_hole=H2H, hole_clearance=HCLR,
                          copper_to_edge=EDGE_CU, hole_to_edge=EDGE_H, via_link_diag=VL_DIAG),
               nets=NETS, keys={k: RN(k) for k in NETS}, pad_gap=PGAP, ends={n: [dict(x=E["x"], y=E["y"], pts=E["pts"], ok=E["ok"], blocks=[[bb, list(k)] for bb, k in E["blocks"]])
                                    for E in ENDS[n]] for n in NETS},
               gate=R["gate"] if R else None, balls=balls, preblocked=[[bb, list(k)] for bb, k in pre],
               base_fail={g_: sorted(set(R["gate_balls"][g_]) & set(balls)) for g_ in GATES} if R else {},
               gnd_net=gnd_net if G else None, gnd_vias=gnd_vias, gr=GR, neck=NECK, dropped=dropped,
               cands=cands, stitches=stitches, lines=lopts, conflicts=[], pairing=pairing,
               options=optout, option_groups=S.get("option_groups") or {})
    say(f"{len(items)} items listed; peak memory {rss_mb()[0]} MB (gen), {rss_mb()[1]} MB (a listing worker)  "
        f"t={time.time() - T0:.0f}s")
    dump_json(out, out_p)
    ca = [x_ for x_ in ("--nodom", "--pairs") if x_ in a] + (["--refcheck", opt(a, "--refcheck")] if opt(a, "--refcheck") else [])
    r = subprocess.run([str(VPY), __file__, "conf", str(out_p)] + ca)
    if r.returncode:
        die(f"the conflict step failed (exit {r.returncode})", r.returncode)
    say(f"-> {out_p}  t={time.time() - T0:.0f}s")


def conf(a):
    """the conflict step of gen, in the .venv (numpy): runs, dominance, written into the candidates file."""
    import base64
    import numpy as np
    pos = [x_ for i, x_ in enumerate(a) if not x_.startswith("--") and (i == 0 or a[i - 1] != "--refcheck")]
    if len(pos) != 1:
        die("conf CANDS.json[.gz] [--nodom] [--pairs] [--refcheck N|all]")
    T0 = time.time()
    out_p = pos[0]
    D = load_json(out_p)
    PR = D["pairing"]
    cands, stitches, lopts = D["cands"], D["stitches"], D["lines"]
    items = cands + stitches + lopts
    VR = PR["vr"]
    NETL = PR["nets"]
    netix = {n: i for i, n in enumerate(NETL)}
    for it in items:
        it["_bb"] = item_bb(it, VR)
    CF = Conf(items, PR["ok"], PR["vsep"], netix, VR, CLRM=PR.get("clr"), VD=PR.get("vd"), H2H=PR.get("h2h"))
    _W["conf"] = CF
    NOD = "--nodom" in a
    covs = collections.defaultdict(set)
    for t_ in stitches:
        for cid in t_["cov"]:
            covs[cid].add(t_["id"])
    G, GR = D.get("gnd_net"), D.get("gr")
    info = {}
    for c in cands:
        info[c["id"]] = (c["len"], int(bool(c.get("s45"))), frozenset((bb, tuple(k)) for bb, k in c["blocks"]),
                         frozenset((k, tuple(v) if isinstance(v, list) else v) for k, v in c.get("needs", [])),
                         None if (not G or GR is None or c["gnd"] <= GR) else frozenset(covs[c["id"]]),
                         int(bool(c.get("exc"))), int(c.get("alt") is not None))
    _W["info"], _W["win"], _W["domr"] = info, PR["dom_window"], PR["dom_reach"]
    CH = max(64, len(items) // (JOBS * 8) + 1)
    chunks = [(lo, min(len(items), lo + CH)) for lo in range(0, len(items), CH)]
    dead = set()
    if not NOD and cands:
        for d_ in fork_map(_dom_chunk, chunks, JOBS):
            dead.update(d_)
    say(f"dominance: {len(dead)} of {len(cands)} sites dropped (a same-key site no worse in conflicts, lanes, needs, "
        f"GND and cost){' [--nodom]' if NOD else ''}  ({time.time() - T0:.0f}s)")
    alive = np.ones(len(items), bool)
    alive[sorted(dead)] = False
    _W["alive"], _W["acum"] = alive, np.concatenate([[0], np.cumsum(alive)])
    T2 = time.time()
    got = fork_map(_run_chunk, chunks, JOBS)
    RUNS = np.concatenate([g[0] for g in got]) if got else np.zeros((0, 3), np.int32)
    NPAIRS = int(sum(g[1] for g in got))
    RL = RUNS[:, 2] - RUNS[:, 1] + 1 if len(RUNS) else np.zeros(0)
    say(f"{NPAIRS} conflicting pairs among {int(alive.sum())} live items ({len(items)} listed) as {len(RUNS)} runs "
        f"({int((RL > 1).sum())} cliques: an item + an interval of one group, {int((RL == 1).sum())} single pairs)  "
        f"({time.time() - T2:.0f}s, {JOBS} jobs)")
    NREF = opt(a, "--refcheck")
    if NREF:
        import random
        okf = lambda p, q: PR["ok"][netix[p]][netix[q]]
        def vsf(p, q):
            if "vr" not in p and "vr" not in q:
                return PR["vsep"][netix[p["net"]]][netix[q["net"]]]
            return max(p.get("vr", VR) + q.get("vr", VR) + PR["clr"][netix[p["net"]]][netix[q["net"]]],
                       (p.get("vd", PR["vd"]) + q.get("vd", PR["vd"])) / 2 + PR["h2h"])
        PI = Idx()
        for it in items:
            PI.add(it["_bb"], it)
        Dq = 2 * VR + CF.KMAX + 0.01
        ids = list(range(len(items))) if NREF == "all" else random.Random(1).sample(range(len(items)), min(int(NREF), len(items)))
        bad = 0
        for i in ids:
            v = set(_nbrs(i, False).tolist())
            bb = items[i]["_bb"]
            r = {jt["id"] for jt in PI.q((bb[0] - Dq, bb[1] - Dq, bb[2] + Dq, bb[3] + Dq))
                 if jt["id"] != i and conflict_ref(items[i], jt, okf, vsf, VR)}
            if v != r:
                bad += 1
                if bad <= 5:
                    say(f"REFCHECK item {i}: vectorised-only {sorted(v - r)[:8]}, scalar-only {sorted(r - v)[:8]}")
        say(f"REFCHECK {'PASS' if not bad else 'FAIL'}: {len(ids)} items, {bad} differ from the scalar conflict()")
        if bad:
            die("the vectorised conflict relation differs from the scalar one", 3)
    if "--pairs" in a:                            # the old encoding, written out (tests, older readers)
        D["conflicts"] = [[a_, j] for a_, l_, r_ in RUNS.tolist() for j in range(l_, r_ + 1) if alive[j]]
    for it in items:
        it.pop("_bb", None)
    _W.clear()
    D.update(dead=sorted(dead), npairs=NPAIRS, nruns=len(RUNS),
             runs_b64=base64.b64encode(RUNS.astype("<i4").tobytes()).decode())
    dump_json(D, out_p)
    say(f"conf -> {out_p}  ({time.time() - T0:.0f}s); peak memory {rss_mb()[0]} MB (conf), {rss_mb()[1]} MB (a worker)")


# ---------------------------------------------------------------------------------------- solve
def conf_runs(m, D, var, x, f, s, bynet, sited, pairs=False):
    """gen's runs [a, l, r] into the model. A run says: a conflicts with every live item of one group (a key's sites,
    a line's places) whose id is in l..r -- and nothing between them is live and outside. A group holds one item
    at most, so the run's pairs are together one clique: x_a + sum(group, l..r) <= 1. Per group, a ladder
    G(l) = sum of the group's live x with id >= l, made only at the ids a run starts at or ends after (one
    linear equality a step, exact: the group's sum is 0 or 1); a run is then the clause
    (not x_a) or (not G(l)) or G(next after r). pairs=True writes every pair instead (the reference)."""
    import base64
    import numpy as np
    R = D.get("runs_b64")
    if not R:
        return 0
    RUNS = np.frombuffer(base64.b64decode(R), "<i4").reshape(-1, 3)
    grp, members = {}, collections.defaultdict(list)
    for k, cs in bynet.items():
        for c in cs:
            grp[c["id"]] = ("k", k)
            members[("k", k)].append(c["id"])
    for t in D["lines"]:
        grp[t["id"]] = ("l", t["line"])
        members[("l", t["line"])].append(t["id"])
    for k, ids in members.items():
        ids.sort()
        if k[0] == "k" and k[1] not in sited:     # a group outside the nets has no sum <= 1 yet
            m.AddAtMostOne([x[i] for i in ids])
    if pairs:
        n = 0
        for a_, l_, r_ in RUNS.tolist():
            if a_ not in var:
                continue
            for j in range(l_, r_ + 1):
                if j in var:
                    m.AddBoolOr([var[a_].Not(), var[j].Not()])
                    n += 1
        say(f"conflicts: {n} pairs from {len(RUNS)} runs (--pairs)")
        return n
    lad = collections.defaultdict(set)           # group -> the ids its ladder needs a G at
    single, used = [], []
    for a_, l_, r_ in RUNS.tolist():
        if a_ not in var:
            continue
        g = grp.get(l_)
        if g is None:                             # a stitch (its own group) or a site no longer live
            for j in range(l_, r_ + 1):
                if j in var:
                    single.append((a_, j))
            continue
        ids = members[g]
        lo = bisect.bisect_left(ids, l_)
        hi = bisect.bisect_right(ids, r_)
        if hi - lo <= 0:
            continue
        if hi - lo == 1:
            single.append((a_, ids[lo]))
            continue
        lad[g].add(lo)
        lad[g].add(hi)
        used.append((a_, g, lo, hi))
    Gv = {}
    for g, pts in lad.items():
        ids = members[g]
        pts = sorted(pts)
        nxt = None
        for p in reversed(pts):
            if p >= len(ids):
                Gv[(g, p)] = None                  # past the group's last site: 0
                nxt = (p, None)
                continue
            v = m.NewBoolVar("")
            q = nxt[0] if nxt else len(ids)
            m.Add(v == sum(var[i] for i in ids[p:q]) + (nxt[1] if nxt and nxt[1] is not None else 0))
            Gv[(g, p)] = v
            nxt = (p, v)
    for a_, b_ in single:
        m.AddBoolOr([var[a_].Not(), var[b_].Not()])
    for a_, g, lo, hi in used:
        hv = Gv[(g, hi)]
        m.AddBoolOr([var[a_].Not(), Gv[(g, lo)].Not()] + ([hv] if hv is not None else []))
    say(f"conflicts: {len(RUNS)} runs -> {len(single)} pairs + {len(used)} cliques (3-literal) over {len(Gv)} ladder steps "
        f"in {len(lad)} groups")
    return len(single) + len(used)


def solve(a):
    from ortools.sat.python import cp_model
    pos = [x for i, x in enumerate(a) if not x.startswith("--") and (i == 0 or not a[i - 1].startswith("--")
                                                                   or a[i - 1] in ("--freeany",))]
    if len(pos) != 2:
        die("solve CANDS.json OUT.json [--free B,..] [--freeany] [--gnd new|old|off] [--gate G] [--need N] "
            "[--atmost N] [--time S] [--workers N] [--cost45 W] [--costexc W] [--forbid PREFIX,..] [--freecost C]")
    T0 = time.time()
    D = load_json(pos[0])
    FREEX = set(x for x in (opt(a, "--free") or "").split(",") if x)
    FREEANY = "--freeany" in a
    GND = opt(a, "--gnd", "new")
    if GND not in ("new", "old", "off"):
        die("--gnd takes new, old or off")
    GATE = opt(a, "--gate") or D.get("gate") or "assign"
    if GATE not in GATES:
        die(f"--gate takes {', '.join(GATES)}")
    # the balls route.py check lets stay shut: those the BASE board shuts under the gate (exitlane.judge_entry,
    # its own function); anything looser is a LEAD, not a count the check agrees with
    if D.get("base_fail") is None:
        say("this candidates file has no base_fail (gen before 2026-12-10): no ball is free by default -- regenerate it")
    BASEF = set((D.get("base_fail") or {}).get(GATE, [])) & set(D["balls"])
    FREE = BASEF | FREEX
    LEADS = []
    if BASEF:
        say(f"exit gate {GATE}: {len(BASEF)} ball(s) shut on the base board stay free, as route.py check lets them: "
            + ",".join(sorted(BASEF)))
    if FREEX - BASEF:
        LEADS.append(f"--free {','.join(sorted(FREEX - BASEF))}: open on the base board, route.py check fails them shut")
    if FREEANY:
        LEADS.append("--freeany: any ball may be shut, each at --freecost -- looser than route.py check's exit gate")
    for l_ in LEADS:
        say("LEAD: " + l_)
    NEED = opt(a, "--need")
    ATMOST = opt(a, "--atmost")
    TL = float(opt(a, "--time", 600))
    m = cp_model.CpModel()
    ZERO = m.NewConstant(0)
    C, ST, LO = D["cands"], D["stitches"], D["lines"]
    DEAD = set(D.get("dead") or [])
    C = [c for c in C if c["id"] not in DEAD]   # dominated sites: a live one no worse stands for each
    GR = D.get("gr")
    if GND != "off" and GR is None:
        GND = "off"
    x = {c["id"]: m.NewBoolVar(f"c{c['id']}") for c in C}
    s = {t["id"]: m.NewBoolVar(f"s{t['id']}") for t in ST} if GND == "new" else {}
    f = {t["id"]: m.NewBoolVar(f"l{t['id']}") for t in LO}
    byline = collections.defaultdict(list)
    for t in LO:
        byline[t["line"]].append(f[t["id"]])
    for ys in byline.values():
        m.AddExactlyOne(ys)
    var = {**x, **s, **f}
    OP = D.get("options") or {}                  # the spec's options: one BoolVar each
    FORBID = [p_ for p_ in (opt(a, "--forbid") or "").split(",") if p_]
    o = {}
    for k, v in OP.items():
        o[k] = m.NewBoolVar(f"o_{k}")
        if v.get("dead") or any(k.startswith(p_) for p_ in FORBID):
            m.Add(o[k] == 0)
        var[f"o:{k}"] = o[k]
    for g_, mode in (D.get("option_groups") or {}).items():
        vs = [o[k] for k, v in OP.items() if v.get("group") == g_]
        if vs:
            if mode == "one":
                m.AddExactlyOne(vs)
            else:
                m.AddAtMostOne(vs)

    def need(lit, nd):
        """lit -> every need: ["on", [names]] one of them on; ["off", name] it off"""
        for kind, v in nd:
            if kind == "on":
                m.AddBoolOr([lit.Not()] + [o[q] for q in v if q in o])
            elif v in o:
                m.AddImplication(lit, o[v].Not())
    for k, v in OP.items():
        need(o[k], v.get("needs", []))
        for q in v.get("excl", []):
            if q in o:
                m.AddBoolOr([o[k].Not(), o[q].Not()])
    for c in C:
        if c.get("needs"):
            need(x[c["id"]], c["needs"])
    bynet = collections.defaultdict(list)
    for c in C:
        bynet[c.get("key", c["net"])].append(c)
    sited = {}
    for n in D["nets"]:
        sited[n] = m.NewBoolVar(f"n_{n}")
        m.Add(sum(x[c["id"]] for c in bynet[n]) == sited[n])
    for i, j in D["conflicts"]:
        if i in var and j in var:
            m.AddBoolOr([var[i].Not(), var[j].Not()])
    NCL = conf_runs(m, D, var, x, f, s, bynet, sited, "--pairs" in a)
    if GND != "off":
        cov = collections.defaultdict(list)
        for t in ST:
            for cid in t["cov"]:
                cov[cid].append(t["id"])
        for c in C:
            if c["gnd"] <= GR:
                continue
            if GND == "old":
                m.Add(x[c["id"]] == 0)
            else:
                m.AddBoolOr([x[c["id"]].Not()] + [s[t] for t in cov[c["id"]]])
    # the exit gate
    balls = D["balls"]
    fv = {}
    for bl in balls:
        fv[bl] = True if bl in FREE else (m.NewBoolVar(f"free_{bl}") if FREEANY else False)
    blk = collections.defaultdict(list)
    for it in C + ST + LO + [dict(id=f"o:{k}", blocks=v.get("blocks", [])) for k, v in OP.items()]:
        for bb, k in it.get("blocks", []):
            if bb in balls:
                blk[(bb, tuple(k))].append(it["id"])
    for bb, k in D["preblocked"]:
        blk[(bb, tuple(k))].append("pre")

    def must_be_free(bl, k):
        """lane k of ball bl free unless the ball is freed."""
        for i in blk[(bl, k)]:
            if i == "pre":
                if fv[bl] is False:
                    m.Add(ZERO == 1)          # shut by the board and not freed: infeasible
                else:
                    m.Add(fv[bl] == 1)
                continue
            if i not in var:
                continue
            if fv[bl] is False:
                m.Add(var[i] == 0)
            else:
                m.AddImplication(var[i], fv[bl])

    mv, keyuse = {}, collections.defaultdict(list)
    for bl, v in balls.items():
        if fv[bl] is True:
            continue
        keys = [tuple(k) for k in v["keys"]]
        if v["ring"] == 1 or GATE == "strict":
            for k in keys:
                must_be_free(bl, k)
            continue
        if GATE == "plan":
            for k in map(tuple, v.get("plan_keys", [])):
                must_be_free(bl, k)
        opts = []
        for k in keys:
            y = m.NewBoolVar(f"m_{bl}_{k}")
            mv[(bl, k)] = y
            opts.append(y)
            keyuse[k].append(y)
            for i in blk[(bl, k)]:
                if i == "pre":
                    m.Add(y == 0)
                elif i in var:
                    m.AddBoolOr([y.Not(), var[i].Not()])
        if fv[bl] is False:
            m.AddExactlyOne(opts)
        else:
            m.Add(sum(opts) + fv[bl] >= 1)
            m.Add(sum(opts) <= 1)
    for k, ys in keyuse.items():
        m.AddAtMostOne(ys)
    nf = [fv[bl] for bl in balls if not isinstance(fv[bl], bool)]
    LEN = sum(int(round(c["len"] * 100)) * x[c["id"]] for c in C)
    W45 = int(opt(a, "--cost45") or 0)          # a 45-degree link's cost, in 0.01 mm of link (guide #48 (3): last resort)
    N45 = sum(x[c["id"]] for c in C if c.get("s45"))
    WEXC = int(opt(a, "--costexc") or 1000)     # a via-link exception site's cost, in 0.01 mm of link, on top of its 45
    NEXC = sum(x[c["id"]] for c in C if c.get("exc"))
    sat = dict(sited)                            # a key is met when sited, or dropped by an option that is on
    for n in D["nets"]:
        dr = [o[k] for k, v in OP.items() if n in v.get("drop", [])]
        if dr:
            sat[n] = m.NewBoolVar(f"sat_{n}")
            m.AddMaxEquality(sat[n], [sited[n]] + dr)
    if NEED is not None:
        m.Add(sum(sat.values()) >= int(NEED))
    if ATMOST is not None:
        m.Add(sum(sat.values()) <= int(ATMOST))
    ACOST = sum(int(round(c["acost"] * 100)) * x[c["id"]] for c in C if c.get("alt") is not None)
    if OP or any(c.get("alt") is not None for c in C):   # keys met first, then options, alt vias, freed balls by cost
        WS, FC = 10**14, float(opt(a, "--freecost", 20))
        OCOST = sum(int(round(v["cost"] * 100)) * o[k] for k, v in OP.items()) + int(round(FC * 100)) * sum(nf) + ACOST
        m.Maximize(sum(sat.values()) * WS - OCOST * 10**7 - sum(s.values()) * 10**5 - W45 * N45 - WEXC * NEXC - LEN)
    else:
        WS = 10**9
        m.Maximize(sum(sited.values()) * 10**9 - sum(nf) * 10**7 - sum(s.values()) * 10**5 - W45 * N45 - WEXC * NEXC - LEN)
    sv = cp_model.CpSolver()
    sv.parameters.max_time_in_seconds = TL
    sv.parameters.num_workers = int(opt(a, "--workers", 2))
    st = sv.Solve(m)
    name = sv.StatusName(st)
    status = "FEASIBLE-at-limit" if st == cp_model.FEASIBLE else name
    res = dict(tool="sitesolve", status=status, cands=str(pos[0]), terms=a[2:], free=sorted(FREE), freeany=FREEANY,
               base_free=sorted(BASEF), lead=LEADS,
               gnd=GND, gate=GATE, need=NEED, t=round(time.time() - T0, 1), N=len(D["nets"]), peak_mb=rss_mb()[0],
               forbid=FORBID, bound_nets=math.ceil(sv.BestObjectiveBound() / WS - 1e-6) if st in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None)
    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        nets = {}
        for c in C:
            if sv.Value(x[c["id"]]):
                nets[c.get("key", c["net"])] = dict(net=c["net"], end=c["end"], via=c["via"], link=c["link"],
                                                    layer=c.get("layer"), s45=c.get("s45", False), end_x=c["ex"],
                                                    **({"exc": True} if c.get("exc") else {}),
                                                    **({"via_size": [round(2 * c["vr"], 4), c["vd"]], "via_alt": c["alt"]}
                                                       if c.get("alt") is not None else {}),
                                                    len=c["len"], gnd_mm=c["gnd"],
                                      blocks=c["blocks"])
        res.update(sited=len(nets), failed=[n for n in D["nets"] if n not in nets], nets=nets,
                   objective=round(sv.ObjectiveValue()),
                   gnd_stitch=[dict(via=t["via"], pour=t["pour"]) for t in ST if t["id"] in s and sv.Value(s[t["id"]])],
                   freed=sorted(bl for bl in balls if fv[bl] is True or (not isinstance(fv[bl], bool) and sv.Value(fv[bl]))),
                   lead_balls=sorted(bl for bl in balls if bl not in BASEF and (fv[bl] is True or (
                       not isinstance(fv[bl], bool) and sv.Value(fv[bl])))),
                   lines={t["line"]: t["at"] for t in LO if sv.Value(f[t["id"]])},
                   match={bl: list(k) for (bl, k), y in mv.items() if sv.Value(y)},
                   link_mm=round(sum(v["len"] for v in nets.values()), 3))
        exs = [dict(key=c.get("key", c["net"]), net=c["net"], pad=c.get("pad"), via=c["via"], link=c["link"])
               for c in C if c.get("exc") and sv.Value(x[c["id"]])]
        res["exceptions"] = exs
        if exs:
            LEADS.append(f"{len(exs)} via-link exception(s): bent links (straight45) that route.py check fails "
                         "unless each is in routing/vialink_exceptions.json")
            say(f"LEAD: {len(exs)} via-link exception(s)")
            for e_ in exs:
                say(f"  exception {e_['key']} {e_['pad']} via {e_['via']} link {e_['link']}")
        alts = [dict(key=c.get("key", c["net"]), net=c["net"], via=c["via"], size=[round(2 * c["vr"], 4), c["vd"]],
                     alt=c["alt"], cost=c["acost"]) for c in C if c.get("alt") is not None and sv.Value(x[c["id"]])]
        res["via_alt"] = alts
        if alts:
            LEADS.append(f"{len(alts)} alt via(s): a via at a via_alt size, not the spec's via -- the board's via "
                         "rules (14_fab.md, the net class) must allow each before it is laid")
            say(f"LEAD: {len(alts)} alt via(s)")
            for e_ in alts:
                say(f"  alt via {e_['key']} ({e_['net']}) at {e_['via']} size {e_['size']}")
        if OP:
            on = {k: OP[k]["cost"] for k in OP if sv.Value(o[k])}
            res.update(options=on, option_cost=round(sum(on.values()), 3),
                       dropped=sorted(n for n in D["nets"] if n not in nets and n in sat and sv.Value(sat[n])),
                       met=sum(sv.Value(v) for v in sat.values()))
    else:
        res.update(sited=None, failed=None)
    with open(pos[1], "w") as fo:
        json.dump(res, fo, indent=1)
    if OP and res.get("options") is not None:
        say(f"options on ({len(res['options'])}, cost {res['option_cost']}): {', '.join(sorted(res['options']))}; "
            f"dropped {res['dropped']}")
    say(f"{status} sited {res['sited']}/{res['N']} (bound {res['bound_nets']}) failed {res['failed']} "
        f"freed {res.get('freed')} stitches {len(res.get('gnd_stitch') or [])} lines {res.get('lines')} t={res['t']}s")
    if LEADS:
        say(f"LEAD, not a count route.py check agrees with ({'; '.join(LEADS)}); balls shut beyond the base board's: "
            f"{res.get('lead_balls')}")
    say(f"sites -> {pos[1]}; peak memory {rss_mb()[0]} MB")
    return res


# ---------------------------------------------------------------------------------------- run / table
GEN_OPTS = ("--pull", "--drop", "--line", "--gate", "--via-in-pad")


def split_terms(terms):
    """gen terms and solve terms from one list."""
    g, s, i = [], [], 0
    while i < len(terms):
        t = terms[i]
        if t in GEN_OPTS:
            g += terms[i:i + 2]
            if t == "--gate":
                s += terms[i:i + 2]
            i += 2
        elif t == "--freeany":
            s.append(t)
            i += 1
        else:
            s += terms[i:i + 2]
            i += 2
    return g, s


def cache_name(spec, board, gterms):
    pcb = next(p for p in sorted(Path(board).glob("*.kicad_pcb")) if not p.name.startswith(("_autosave-", "~")))
    h = hashlib.sha1()
    h.update(Path(spec).read_bytes())
    h.update(pcb.read_bytes())
    h.update(" ".join(gterms).encode())
    h.update(Path(__file__).read_bytes())
    return f"cands_{h.hexdigest()[:12]}.json.gz"


def run(a):
    board, out = opt(a, "--board"), opt(a, "--out")
    pos = [x for i, x in enumerate(a) if not x.startswith("--") and (i == 0 or not a[i - 1].startswith("--")
                                                                   or a[i - 1] == "--freeany")]
    if not board or not out or len(pos) != 1:
        die("run --board COPY SPEC.json --out DIR [terms]")
    spec = pos[0]
    rest = [x for i, x in enumerate(a) if x not in (spec,) and x not in ("--board", "--out")
            and not (i and a[i - 1] in ("--board", "--out"))]
    gterms, sterms = split_terms(rest)
    Path(out).mkdir(parents=True, exist_ok=True)
    cf = Path(out) / cache_name(spec, Path(board).expanduser(), gterms)
    if not cf.exists():
        r = subprocess.run([str(KPY), __file__, "gen", "--board", board, spec, str(cf)] + gterms)
        if r.returncode:
            sys.exit(r.returncode)
    else:
        say(f"candidates cached: {cf}")
    so = Path(out) / ("s_" + (hashlib.sha1(" ".join(gterms + sterms).encode()).hexdigest()[:10]) + ".json")
    r = subprocess.run([str(VPY), __file__, "solve", str(cf), str(so)] + sterms)
    sys.exit(r.returncode)


def table(a):
    sys.path.insert(0, str(TOOLS))
    import par
    board, out = opt(a, "--board"), opt(a, "--out")
    pos = [x for i, x in enumerate(a) if not x.startswith("--") and (i == 0 or not a[i - 1].startswith("--"))]
    if not board or not out or len(pos) != 2:
        die("table --board COPY SPEC.json ROWS.json --out DIR [--jobs N]")
    spec, rows_p = pos
    rows = load_json(rows_p)
    jobs = int(opt(a, "--jobs", 4))
    O = Path(out)
    O.mkdir(parents=True, exist_ok=True)
    gens = {}
    for r in rows:
        g = list(r.get("gen", []))
        gens.setdefault(" ".join(g), (g, O / cache_name(spec, Path(board).expanduser(), g)))
    todo = [(g, cf) for g, cf in gens.values() if not cf.exists()]
    say(f"table: {len(rows)} rows, {len(gens)} candidate sets ({len(todo)} to generate), {jobs} jobs")
    res = par.cmap([[str(KPY), __file__, "gen", "--board", board, spec, str(cf)] + g for g, cf in todo], jobs=jobs)
    for (g, cf), (rc, sec, txt) in zip(todo, res):
        (O / (cf.name + ".log")).write_text(txt or "")
        if rc:
            say(f"gen {' '.join(g) or '(base)'} FAILED rc {rc}: {(txt or '').strip().splitlines()[-1:]}")
    cmds, outs = [], []
    for i, r in enumerate(rows):
        cf = gens[" ".join(r.get("gen", []))][1]
        so = O / f"s_{i:03d}.json"
        outs.append(so)
        cmds.append([str(VPY), __file__, "solve", str(cf), str(so), "--workers", "1"] + list(r.get("solve", [])))
    res = par.cmap(cmds, jobs=jobs)
    lines = ["terms\tsited/N\tfailing nets\tcost\tstatus\tsolve file"]
    for r, so, (rc, sec, txt) in zip(rows, outs, res):
        try:
            v = json.loads(so.read_text())
            st, sn, fl = v["status"], f"{v['sited']}/{v['N']}" if v["sited"] is not None else f"-/{v['N']}", \
                ", ".join(v["failed"] or []) if v["failed"] is not None else "-"
        except Exception:
            st, sn, fl = f"ERROR rc {rc}", "-", "-"
        terms = r.get("label") or " ".join(r.get("gen", []) + r.get("solve", [])) or "base"
        lines.append(f"{terms}\t{sn}\t{fl}\t{r.get('cost', '')}\t{st}\t{so.name}")
    (O / "table.tsv").write_text("\n".join(lines) + "\n")
    say("\n".join(lines))
    say(f"-> {O / 'table.tsv'}")


def main():
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, rest = a[0], a[1:]
    if cmd == "--table":
        cmd = "table"
    if cmd == "gen":
        gen(rest)
    elif cmd == "conf":
        conf(rest)
    elif cmd == "solve":
        res = solve(rest)
        return 0 if res["status"] in ("OPTIMAL", "INFEASIBLE", "FEASIBLE-at-limit") else 1
    elif cmd == "run":
        run(rest)
    elif cmd == "table":
        table(rest)
    else:
        die(f"unknown command {cmd!r}: gen, solve, run or table")
    return 0


if __name__ == "__main__":
    sys.exit(main())
