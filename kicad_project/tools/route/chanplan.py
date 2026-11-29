#!/usr/bin/env python3
"""A bus between two BGAs, planned as topology before any copper: CP-SAT over route choices.

    python3 tools/route/chanplan.py INPUT.json --out DIR [--time 120] [--workers 0] [--seed 1]
                                   [--variant NAME] [--max-iter 50]

Settles, exactly on its model, what a router would spend hours finding out: each line's run layer,
its two via sites, the lane order per layer, the bit swaps and a delay lower bound.  It returns a
plan, or the proven cheapest set of named terms that must move together for one to exist.

THE MODEL (v1).  Part `a` is west of part `b`; the bus runs along +x between their field edges.
Each net picks exactly ONE route choice:
  * direct: the pad layer all the way, 0 vias (only when `"direct": true` and both pads share a layer);
  * (run layer L, site at a, site at b): pad -> site on the pad layer, site -> site on L, site -> pad;
    a site is skipped (no via) at an end whose pad layer is L;
  * (L1, site a, mid site, L2, site b): three vias, only with `mid_sites` and a via term (below).
A choice's constants: its via count; a delay LOWER bound -- octilinear length of each piece (through
its field-edge exit points) times its layer's ps/mm, plus each via's ps, plus the net's package delay (any 45-degree route is at least the
octilinear distance, and tuning only adds); the (station, layer) pairs it crosses, with its width
units there; and an ORDER KEY (a y, in mm) at each station it crosses.  Stations are the two field
edges (`parts.*.edge`) and every `cuts[].x`.  A piece that starts inside field a crosses edge a at
its start point's `exit` key (a site's `exit.a`, a net end's `exit`; default the point's own y);
one that ends inside field b likewise at edge b; between known points the key is interpolated.
Constraints:
  * one choice per net; each site used by at most one net; `min_via_spacing`; and `conflicts`: each
    entry a list of 2 or more site ids of which at most one is used (a pair, or a group: every route
    through one grid node of a layer, a via cell with every route that passes it);
  * swap groups: AllDifferent over the group's slots (a slot = a ball at b with its own sites);
    a net off its home slot needs the group's term;
  * capacity per (station, layer): sum of width units + the `blocks` of every used site <= cap
    (optionally only over keys inside the station's `y` window), and per `mouths` row of a station
    ({"y": [y0, y1], "cap": {L: n}}: a lane into a field) the width units keyed inside it;
    a cut with `"part"` moves with that part in a variant;
  * NO same-layer order inversion: two nets on layer L keep one order from station s to s+1 whenever
    both run on L continuously across that strip (two curves cannot swap without crossing), and at a
    station where both keys are REAL -- a field edge, or a station at a piece's own end -- that order
    is their keys' order.  Elsewhere a key is only the straight line's y and claims nothing: a line
    may bend around another's via end in the channel (the LB does not price that bend).  Equal keys
    claim nothing;
  * delay windows on the lower bounds: LB_n <= D_ref + pm, LB_n <= abs_max, LB_ref <= D_ref <= ref_max
    (D_ref is the ref's real delay, which tuning may raise; optional `tune_max` caps that);
  * at most `max_vias` vias, unless the choice requires the via term.
The baseline minimises a PREFERENCE when one is given: a net's `cost` ({"layer": {L: k}, "site":
{id: k}, "slot": {slot: k}, "via3": k}) plus each used site's own `cost` -- e.g. 1 for every layer,
cell or bit a line would leave from today's copper, so the plan is the one nearest the board
(result: `cost`, and `cost_proven_least` only when the solve proved it least).  Feasibility is
solved first and the nearest plan from it as a hint, so a preference never costs the plan itself.
Terms are named relaxations with a cost (`terms`); a layer, a site, a choice kind, a window `relax`
row or a slot move `requires` one.  `granted` terms are free; every other one is OFF at the baseline.

THE LOOP.  A solve is checked: each `checks` row of type `escape` runs escape_bound.flow_bound (the
planar max-flow bound) on the plan's sources at one (part, layer) with the fixed obstacles plus the
plan's vias at that part; type `command` runs a command on plan.json (exit 0 pass, 1 fail with a
JSON {"nogood": [{"net", "site", "layer"?}, ...]} last line).  A failure becomes a no-good cut
(at most k-1 of those k assignments), deletion-minimised for escape checks, then the model is
solved again.  Every cut is valid for every plan (more sources or obstacles never raise the bound).

OUTPUT (DIR/result.json always; DIR/plan.json with a plan).  EXIT CODES:
  0  PLAN: a plan at the baseline (granted terms only) that passed every check
  1  input error
  2  RELAXED: the baseline is PROVEN infeasible; the cheapest set of terms is PROVEN (result.json:
     `relaxation`, cheapest first; `core`: terms the infeasibility proof leaned on)
  3  NO RELAXATION: infeasible even with every term on (proven)
  4  UNKNOWN: a time limit ended a solve before an answer or a proof -- NEVER read as infeasible
  5  RELAXED, NOT PROVEN CHEAPEST: baseline proven infeasible, a relaxation found, its optimality not
  6  CHECK LOOP LIMIT: --max-iter solves and the checks still cut the plan
With `variants` (e.g. a part's offset, solved per value) the exit is the best over the variants:
0 if any has a plan; else 4/6 if any is undecided; else 2 or 3 if all are proven; else 5.

Input format: see test_chanplan.py (`base()`) for a complete small example; README.md, section
"chanplan.py -- the topology of a bus between two BGAs, proven before routing".
"""
import argparse
import copy
import json
import math
import os
import sys
import time
from pathlib import Path

from ortools.sat.python import cp_model

HERE = Path(__file__).resolve().parent
UM = 1000          # keys in micrometres
CPS = 100          # delays in centi-picoseconds
EXIT = {"PLAN": 0, "RELAXED": 2, "NO_RELAXATION": 3, "UNKNOWN": 4, "RELAXED_UNPROVEN": 5, "LOOP_LIMIT": 6}


class InputError(Exception):
    pass


def octi(p, q):
    dx, dy = abs(p[0] - q[0]), abs(p[1] - q[1])
    return max(dx, dy) + (math.sqrt(2) - 1) * min(dx, dy)


# ---------------------------------------------------------------- input, variants

def apply_variant(S, v):
    """A variant: {"name", "shift": {part: [dx, dy]}, "requires": term, "set": {top-level key: value}}.
    A shift moves that part's pads, edge, field, its sites and its swap slots."""
    S = copy.deepcopy(S)
    for part, (dx, dy) in (v.get("shift") or {}).items():
        P = S["parts"][part]
        if "edge" in P:
            P["edge"] += dx
        if "field" in P:
            x0, y0, x1, y1 = P["field"]
            P["field"] = [x0 + dx, y0 + dy, x1 + dx, y1 + dy]
        for s in S.get("sites", {}).values():
            if s.get("part") == part:
                s["xy"] = [s["xy"][0] + dx, s["xy"][1] + dy]
                if "exit" in s and part in s["exit"]:
                    s["exit"][part] += dy
        for n in S["nets"].values():
            e = n.get(part)
            if e and "pad" in e:
                e["pad"] = [e["pad"][0] + dx, e["pad"][1] + dy]
                if "exit" in e:
                    e["exit"] += dy
        for g in S.get("swap_groups", {}).values():
            if g.get("part", "b") == part:
                for sl in g["slots"].values():
                    sl["pad"] = [sl["pad"][0] + dx, sl["pad"][1] + dy]
                    if "exit" in sl:
                        sl["exit"] += dy
        for c in S.get("checks", []):
            if c.get("part") == part:
                c["obstacles"] = [[x + dx, y + dy] for x, y in c.get("obstacles", [])]
                if "lattice" in c:
                    c["lattice"] = [[x + dx, y + dy] for x, y in c["lattice"]]
        for c in S.get("cuts", []):                # a cut that belongs to the part moves with it
            if c.get("part") == part:
                c["x"] += dx
                if "y" in c:
                    c["y"] = [c["y"][0] + dy, c["y"][1] + dy]
        for st in [P] + [c for c in S.get("cuts", []) if c.get("part") == part]:
            for mo in st.get("mouths", []):
                mo["y"] = [mo["y"][0] + dy, mo["y"][1] + dy]
    for k, val in (v.get("set") or {}).items():
        S[k] = val
    return S


class Term:
    def __init__(self, S):
        self.T = S.get("terms", {})

    def info(self, name):
        if name in self.T:
            return self.T[name]
        fam = name.split(":", 1)[0]
        if fam in self.T:
            return self.T[fam]
        raise InputError(f"term {name!r} is required but not defined in `terms`")

    def cost(self, name):
        i = self.info(name)
        return 0 if i.get("granted") else int(i.get("cost", 1))

    def granted(self, name):
        return bool(self.info(name).get("granted"))


# ---------------------------------------------------------------- choices

class Choice:
    __slots__ = ("net", "kind", "layers", "sites", "vl", "slot", "vias", "lb", "req", "keys", "cont", "real",
                 "pieces", "pref")

    def as_json(self, S):
        return {"kind": self.kind, "layers": self.layers, "sites": self.sites,
                "site_layers": {s: list(v) for s, v in self.vl.items()}, "slot": self.slot,
                "vias": self.vias, "delay_lb_ps": round(self.lb / CPS, 2), "requires": sorted(self.req),
                "cost": self.pref,
                "pieces": [[L, [round(v, 4) for v in p], [round(v, 4) for v in q]] for L, p, q in self.pieces]}


def via_ps(S, l1, l2):
    if l1 == l2:
        return 0.0
    V = S.get("via_ps", {})
    for k in (f"{l1}/{l2}", f"{l2}/{l1}"):
        if k in V:
            return float(V[k])
    L = S["layers"]
    if "z" in L[l1] and "z" in L[l2] and "via_ps_mm" in S:
        return abs(L[l1]["z"] - L[l2]["z"]) * float(S["via_ps_mm"])
    raise InputError(f"no via delay for {l1}/{l2}: give via_ps or layers' z with via_ps_mm")


def build_choices(S, terms):
    """Every net's choices, with their constants."""
    sites = S.get("sites", {})
    parts = S["parts"]
    ea, eb = parts["a"].get("edge"), parts["b"].get("edge")
    stations = [("a", ea, parts["a"])] if ea is not None else []
    stations += [(c["name"], c["x"], c) for c in S.get("cuts", [])]
    if eb is not None:
        stations.append(("b", eb, parts["b"]))
    stations.sort(key=lambda t: t[1])
    maxv = int(S.get("max_vias", 2))
    vterm = S.get("via_term")
    slot_of = {}
    for gname, g in S.get("swap_groups", {}).items():
        for n in g["nets"]:
            slot_of[n] = gname

    def site_ok(sid, L, req):
        s = sites[sid]
        ly = s.get("layers")
        if ly is None:
            return True
        if isinstance(ly, list):
            return L in ly
        if L not in ly:
            return False
        if ly[L]:
            req.add(ly[L])
        return True

    def keyline(p0, p1):
        """The channel line of a piece p0 -> p1 (points with x, y, exit-keys)."""
        (xa, ya, exa), (xb, yb, exb) = (p0, p1) if p0[0] <= p1[0] else (p1, p0)
        if ea is not None and xa < ea < xb:
            xa, ya = ea, (exa.get("a", ya) if exa else ya)
        if eb is not None and xa < eb < xb:
            xb, yb = eb, (exb.get("b", yb) if exb else yb)
        return xa, ya, xb, yb

    edges = {si for si, (_, _, st) in enumerate(stations) if st is parts["a"] or st is parts["b"]}

    def keys_of(pieces):
        """Keys at every station a piece crosses; REAL ones where its place is fixed: a field edge
        (its exit key) or a station at the piece's own end point.  Elsewhere a line may bend."""
        keys, cont, real = {}, set(), set()
        for L, p0, p1 in pieces:
            xa, ya, xb, yb = keyline(p0, p1)
            ends = (p0[0], p1[0])
            on = []
            for si, (nm, x, _) in enumerate(stations):
                if xa - 1e-6 <= x <= xb + 1e-6:
                    t = 0.0 if xb - xa < 1e-9 else (x - xa) / (xb - xa)
                    keys[(si, L)] = int(round((ya + t * (yb - ya)) * UM))
                    on.append(si)
                    if si in edges or min(abs(x - e) for e in ends) < 1e-6:
                        real.add((si, L))
            for a_, b_ in zip(on, on[1:]):
                if b_ == a_ + 1:
                    cont.add((a_, L))
        return keys, cont, real

    def pt(xy, ex):
        return (xy[0], xy[1], ex)

    def plen(p0, p1):
        """Octilinear length of a piece through its field-edge points: a piece that leaves a field
        at an `exit` key passes (edge, key) -- a lower bound that sees the in-field leg."""
        (x0, y0), (x1, y1) = p0[:2], p1[:2]
        xa, ya, xb, yb = keyline(p0, p1)
        a, b = ((x0, y0), (x1, y1)) if x0 <= x1 else ((x1, y1), (x0, y0))
        return octi(a, (xa, ya)) + octi((xa, ya), (xb, yb)) + octi((xb, yb), b)

    allc = {}
    for net, n in S["nets"].items():
        A, B = n["a"], n.get("b")
        la, lb_ = parts["a"]["pad_layer"], parts["b"]["pad_layer"]
        pkg = float(n.get("pkg_ps", 0.0))
        nreq = set(n.get("requires", []))
        # b ends: a fixed end, or every slot of the swap group
        if net in slot_of:
            g = S["swap_groups"][slot_of[net]]
            home = n.get("home") or (B or {}).get("slot")
            if home not in g["slots"]:
                raise InputError(f"{net}: home slot {home!r} is not in swap group {slot_of[net]}")
            ends = [(sl, g["slots"][sl], set() if sl == home else {g["requires"]} if g.get("requires") else set())
                    for sl in g["slots"]]
        else:
            if not B:
                raise InputError(f"{net}: no b end and in no swap group")
            ends = [(None, B, set())]
        layers = n.get("layers") or [L for L in S["layers"] if L not in (la, lb_)]
        lay_req = n.get("layer_requires", {})
        out = []
        pa = pt(A["pad"], {"a": A["exit"]} if "exit" in A else None)

        def mk(kind, Ls, vl, slot, lbps, req, pieces):
            c = Choice()
            c.net, c.kind, c.layers, c.slot = net, kind, Ls, slot
            c.vl = dict(vl)
            c.sites, c.vias = list(c.vl), len(c.vl)
            vias = c.vias
            c.lb, c.req, c.pieces = int(round(lbps * CPS)), set(req), [(L, p0[:2], p1[:2]) for L, p0, p1 in pieces]
            c.keys, c.cont, c.real = keys_of(pieces)
            pc = n.get("cost") or {}
            c.pref = int(sum((pc.get("layer") or {}).get(L, 0) for L in Ls)
                         + sum((pc.get("site") or {}).get(s, 0) + int(sites[s].get("cost", 0)) for s in c.vl)
                         + ((pc.get("slot") or {}).get(slot, 0) if slot is not None else 0)
                         + (pc.get("via3", 0) if kind == "via3" else 0))
            if vias > maxv:
                if not vterm:
                    return
                c.req.add(f"{vterm}:{net}")
            out.append(c)

        for slot, E, sreq in ends:
            pb = pt(E["pad"], {"b": E["exit"]} if "exit" in E else None)
            if n.get("direct") and E.get("direct", True) and la == lb_:     # a slot may refuse it
                d = plen(pa, pb) * S["layers"][la]["ps_mm"]
                mk("direct", [la], [], slot, d + pkg, nreq | sreq, [(la, pa, pb)])
            for L in layers:
                lreq = set(nreq | sreq)
                if S["layers"][L].get("requires"):
                    lreq.add(S["layers"][L]["requires"])
                if lay_req.get(L):
                    lreq.add(lay_req[L])
                sa_list = [None] if L == la else A.get("sites", [])
                sb_list = [None] if L == lb_ else E.get("sites", [])
                for sa in sa_list:
                    ra = set(lreq)
                    if sa is not None and not site_ok(sa, L, ra):
                        continue
                    if sa is not None and sites[sa].get("requires"):
                        ra.add(sites[sa]["requires"])
                    for sb in sb_list:
                        rb = set(ra)
                        if sb is not None and not site_ok(sb, L, rb):
                            continue
                        if sb is not None and sites[sb].get("requires"):
                            rb.add(sites[sb]["requires"])
                        qa = pa if sa is None else pt(sites[sa]["xy"], sites[sa].get("exit"))
                        qb = pb if sb is None else pt(sites[sb]["xy"], sites[sb].get("exit"))
                        d = pkg + octi(A["pad"], qa) * S["layers"][la]["ps_mm"]
                        d += via_ps(S, la, L) + plen(qa, qb) * S["layers"][L]["ps_mm"]
                        d += via_ps(S, L, lb_) + octi(qb, E["pad"]) * S["layers"][lb_]["ps_mm"]
                        pieces = []
                        if sa is not None:
                            pieces.append((la, pa, qa))
                        pieces.append((L, qa, qb))
                        if sb is not None:
                            pieces.append((lb_, qb, pb))
                        vl = ([(sa, (la, L))] if sa else []) + ([(sb, (L, lb_))] if sb else [])
                        mk("run", [L], vl, slot, d, rb, pieces)
                        for m in n.get("mid_sites", []):
                            for L2 in layers:
                                if L2 == L:
                                    continue
                                rm = set(rb)
                                if S["layers"][L2].get("requires"):
                                    rm.add(S["layers"][L2]["requires"])
                                if not (site_ok(m, L, rm) and site_ok(m, L2, rm)):
                                    continue
                                if sb is not None and not site_ok(sb, L2, rm):
                                    continue
                                qm = pt(sites[m]["xy"], sites[m].get("exit"))
                                d3 = pkg + octi(A["pad"], qa) * S["layers"][la]["ps_mm"] + via_ps(S, la, L)
                                d3 += plen(qa, qm) * S["layers"][L]["ps_mm"] + via_ps(S, L, L2)
                                d3 += plen(qm, qb) * S["layers"][L2]["ps_mm"] + via_ps(S, L2, lb_)
                                d3 += octi(qb, E["pad"]) * S["layers"][lb_]["ps_mm"]
                                pcs = ([(la, pa, qa)] if sa else []) + [(L, qa, qm), (L2, qm, qb)] + \
                                      ([(lb_, qb, pb)] if sb else [])
                                vl3 = ([(sa, (la, L))] if sa else []) + [(m, (L, L2))] + \
                                      ([(sb, (L2, lb_))] if sb else [])
                                mk("via3", [L, L2], vl3, slot, d3, rm, pcs)
        if not out:
            raise InputError(f"{net}: no route choice at all (sites, layers, max_vias)")
        allc[net] = out
    return allc, stations


# ---------------------------------------------------------------- the CP-SAT model

class Model:
    def __init__(self, S, terms, allc, stations):
        self.S, self.terms, self.allc, self.stations = S, terms, allc, stations
        m = self.m = cp_model.CpModel()
        self.x = {net: [m.NewBoolVar(f"x[{net},{i}]") for i in range(len(cs))] for net, cs in allc.items()}
        for net in allc:
            m.AddExactlyOne(self.x[net])
        names = sorted({t for cs in allc.values() for c in cs for t in c.req}
                       | {r["requires"] for w in S.get("windows", []) for r in w.get("relax", [])}
                       | ({S["variant_requires"]} if S.get("variant_requires") else set()))
        self.r = {t: m.NewBoolVar(f"term[{t}]") for t in names}
        for t in names:
            terms.info(t)
        if S.get("variant_requires"):
            m.Add(self.r[S["variant_requires"]] == 1)
        for net, cs in allc.items():
            for c, xv in zip(cs, self.x[net]):
                for t in c.req:
                    m.AddImplication(xv, self.r[t])
        self._sites()
        self._swaps()
        self._capacity()
        self._order()
        self._delays()

    def lits(self, pred):
        return [(xv, c) for net, cs in self.allc.items() for c, xv in zip(cs, self.x[net]) if pred(net, c)]

    def _sites(self):
        S, m = self.S, self.m
        use = {}
        for net, cs in self.allc.items():
            for c, xv in zip(cs, self.x[net]):
                for s in c.sites:
                    use.setdefault(s, []).append(xv)
        self.use = use
        for s, xs in use.items():
            if len(xs) > 1:
                m.AddAtMostOne(xs)
        pairs = {tuple(sorted(set(p))) for p in S.get("conflicts", []) if len(set(p)) > 1}
        mvs = S.get("min_via_spacing")
        if mvs:
            ids = sorted(use)
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    pa, pb = S["sites"][a]["xy"], S["sites"][b]["xy"]
                    if math.hypot(pa[0] - pb[0], pa[1] - pb[1]) < mvs - 1e-9:
                        pairs.add((a, b))
        for grp in pairs:                      # a pair, or a group: at most one of its sites is used
            xs = [xv for sid in grp if sid in use for xv in use[sid]]
            if len({sid for sid in grp if sid in use}) > 1:
                m.Add(sum(xs) <= 1)

    def _swaps(self):
        m = self.m
        for gname, g in self.S.get("swap_groups", {}).items():
            idx = {sl: i for i, sl in enumerate(g["slots"])}
            vs = []
            for net in g["nets"]:
                v = m.NewIntVar(0, len(idx) - 1, f"slot[{net}]")
                m.Add(v == sum(idx[c.slot] * xv for c, xv in zip(self.allc[net], self.x[net])))
                vs.append(v)
            m.AddAllDifferent(vs)

    def _capacity(self):
        S, m = self.S, self.m
        width = {net: int(S["nets"][net].get("width", 1)) for net in S["nets"]}
        for si, (nm, x, st) in enumerate(self.stations):
            wins = [(st.get("y"), st.get("cap") or {})] + [(mo["y"], mo["cap"]) for mo in st.get("mouths", [])]
            for yw, caps in wins:
                for L, cap in caps.items():
                    self._cap_row(si, nm, L, cap, yw, width)

    def _cap_row(self, si, nm, L, cap, yw, width):
        """One capacity row: the width units of every net crossing (station, layer) inside the y
        window, plus the blocks of every used site there (in the station's own row only, never in
        a mouth's)."""
        S, m = self.S, self.m
        terms = []
        for net, cs in self.allc.items():
            for c, xv in zip(cs, self.x[net]):
                k = c.keys.get((si, L))
                if k is None or (yw and not (yw[0] * UM <= k <= yw[1] * UM)):
                    continue
                terms.append(width[net] * xv)
        if yw is None or yw == (self.stations[si][2].get("y")):
            for s, xs in self.use.items():
                b = (S["sites"][s].get("blocks") or {}).get(nm, {}).get(L, 0)
                if b:
                    terms += [b * xv for xv in xs]
        if terms:
            m.Add(sum(terms) <= int(cap))

    def _order(self):
        """No same-layer inversion: an order literal per (pair, layer, station), equal along every
        stretch both nets run continuously on that layer, and equal to the keys' order where BOTH
        keys are real (a field edge, a station at a line's own end).  Between real stations a line
        may bend around another's via end, so its interpolated key there claims nothing: a pair with
        fewer than two shared real stations on a layer gets no literal at all."""
        m = self.m
        on, cont, key = {}, {}, {}
        for net, cs in self.allc.items():
            for c, xv in zip(cs, self.x[net]):
                for sk, k in c.keys.items():
                    on.setdefault((net, sk), []).append(xv)
                    if sk in c.real:
                        key.setdefault((net, sk), []).append((k, xv))
                for ck in c.cont:
                    cont.setdefault((net, ck), []).append(xv)

        def boolof(store, name, xs):
            if len(xs) == 1:
                return xs[0]
            b = m.NewBoolVar(name)
            m.Add(b == sum(xs))
            return b

        onb = {k: boolof(on, f"on{k}", v) for k, v in on.items()}
        contb = {k: boolof(cont, f"ct{k}", v) for k, v in cont.items()}
        realb = {k: boolof(key, f"re{k}", [xv for _, xv in v]) for k, v in key.items()}
        kv = {}                                 # one key variable per (net, station-layer): the pair rows stay short

        def keyvar(net, sk):
            if (net, sk) not in kv:
                ks = key[(net, sk)]
                if len({k for k, _ in ks}) == 1:
                    kv[(net, sk)] = ks[0][0]
                else:
                    v = m.NewIntVar(min(0, min(k for k, _ in ks)), max(0, max(k for k, _ in ks)), f"key{net}{sk}")
                    m.Add(v == sum(k * xv for k, xv in ks))
                    kv[(net, sk)] = v
            return kv[(net, sk)]
        rst, by_L = {}, {}
        for (net, (si, L)) in key:
            rst.setdefault((net, L), set()).add(si)
        for (net, (si, L)) in on:
            by_L.setdefault(L, set()).add(net)
        self.order_lits = {}
        for L, ns in by_L.items():
            ns = sorted(ns)
            for i, a in enumerate(ns):
                ra = rst.get((a, L), set())
                for b in ns[i + 1:]:
                    J = ra & rst.get((b, L), set())
                    if len(J) < 2:
                        continue
                    for si in range(min(J), max(J) + 1):
                        sk = (si, L)
                        if (a, sk) not in on or (b, sk) not in on:
                            continue
                        o = m.NewBoolVar(f"ord[{a},{b},{sk}]")      # 1: a's key >= b's key
                        self.order_lits[(a, b, sk)] = o
                        if si not in J:
                            continue
                        ka, kb = key[(a, sk)], key[(b, sk)]
                        amin, amax = min(k for k, _ in ka), max(k for k, _ in ka)
                        bmin, bmax = min(k for k, _ in kb), max(k for k, _ in kb)
                        en = [realb[(a, sk)], realb[(b, sk)]]
                        if amin > bmax:
                            m.Add(o == 1).OnlyEnforceIf(en)
                        elif amax < bmin:
                            m.Add(o == 0).OnlyEnforceIf(en)
                        else:
                            ea, eb = keyvar(a, sk), keyvar(b, sk)
                            m.Add(ea - eb >= 0).OnlyEnforceIf([o] + en)
                            m.Add(eb - ea >= 0).OnlyEnforceIf([o.Not()] + en)
        for (a, b, (si, L)), o in self.order_lits.items():
            nxt = self.order_lits.get((a, b, (si + 1, L)))
            ca, cb = contb.get((a, (si, L))), contb.get((b, (si, L)))
            if nxt is not None and ca is not None and cb is not None:
                m.Add(o == nxt).OnlyEnforceIf([ca, cb])

    def _delays(self):
        S, m = self.S, self.m
        self.d = {}
        for net, cs in self.allc.items():
            lo, hi = min(c.lb for c in cs), max(c.lb for c in cs)
            v = m.NewIntVar(lo, hi, f"d[{net}]")
            m.Add(v == sum(c.lb * xv for c, xv in zip(cs, self.x[net])))
            self.d[net] = v
        BIG = 10 ** 7
        for wi, w in enumerate(S.get("windows", [])):
            rows = [(None, w)] + [(r["requires"], {**w, **r}) for r in w.get("relax", [])]
            for k, (t, row) in enumerate(rows):
                later = [self.r[r2] for r2, _ in rows[k + 1:]]
                en = ([self.r[t]] if t else []) + [l.Not() for l in later]
                ref = row.get("ref")
                if isinstance(ref, str):
                    D = m.NewIntVar(0, BIG, f"D[{wi},{k}]")
                    m.Add(D >= self.d[ref]).OnlyEnforceIf(*en)
                    if row.get("ref_max") is not None:
                        m.Add(D <= int(round(row["ref_max"] * CPS))).OnlyEnforceIf(*en)
                    if row.get("tune_max") is not None:
                        m.Add(D <= self.d[ref] + int(round(row["tune_max"] * CPS))).OnlyEnforceIf(*en)
                elif ref is not None:
                    D = int(round(float(ref) * CPS))
                else:
                    D = None
                for n in row["nets"]:
                    if D is not None and row.get("pm") is not None:
                        m.Add(self.d[n] <= D + int(round(row["pm"] * CPS))).OnlyEnforceIf(*en)
                        if row.get("tune_max") is not None:
                            m.Add(D - int(round(row["pm"] * CPS)) <= self.d[n] + int(round(row["tune_max"] * CPS))).OnlyEnforceIf(*en)
                    if row.get("abs_max") is not None:
                        m.Add(self.d[n] <= int(round(row["abs_max"] * CPS))).OnlyEnforceIf(*en)

    def nogood(self, feats):
        """feats: [(net, site, layer|None)] -- at most k-1 of them together."""
        xs = []
        for net, site, L in feats:
            for c, xv in zip(self.allc[net], self.x[net]):
                if site in c.sites and (L is None or uses_layer_at(c, site, L)):
                    xs.append(xv)
        self.m.Add(sum(xs) <= len(feats) - 1)

    def solve(self, assumptions, time_s, workers, seed, objective=None):
        m = self.m
        m.ClearAssumptions()
        m.ClearObjective()
        if assumptions:
            m.AddAssumptions(assumptions)
        if objective is not None:
            m.Minimize(objective)
        sv = cp_model.CpSolver()
        sv.parameters.max_time_in_seconds = time_s
        sv.parameters.num_workers = workers
        sv.parameters.random_seed = seed
        t0 = time.time()
        st = sv.Solve(m)
        return sv, st, time.time() - t0


def uses_layer_at(c, site, L):
    """Does choice c enter or leave layer L through via site?"""
    return L in c.vl.get(site, ())


# ---------------------------------------------------------------- checks

def plan_of(M, sv):
    return {net: M.allc[net][[sv.Value(xv) for xv in M.x[net]].index(1)] for net in M.allc}


def check_escape(M, plan, ck):
    """One (part, layer) escape: the plan's sources there against escape_bound.flow_bound."""
    sys.path.insert(0, str(HERE))
    import escape_bound as EB
    S = M.S
    part, L = ck["part"], ck["layer"]
    srcs, obst = {}, {}
    for net, c in plan.items():
        for s in c.sites:
            if S["sites"][s].get("part") != part:
                continue
            p = tuple(round(v, 4) for v in S["sites"][s]["xy"])
            if uses_layer_at(c, s, L):
                srcs[p] = (net, s)
            else:
                obst[p] = (net, s)
    if not srcs:
        return None
    fixed = {tuple(round(v, 4) for v in o) for o in ck.get("obstacles", [])}
    w, cl = ck["width"], ck["clearance"]
    r_own = ck.get("pad", 0.4) / 2 + cl + w / 2
    r_other = (ck.get("drill", 0.2) / 2 + ck.get("hole_clearance", cl) + w / 2) if ck.get("nfp") else r_own
    F = ck.get("field") or S["parts"][part].get("field")
    side = ck.get("exit", "any")
    if side == "any" or not F:
        ex = None
    else:
        x0, y0, x1, y1 = F
        mg = ck.get("exit_margin", 0.5)
        ex = {"east": lambda x, y: x > x1 - mg, "west": lambda x, y: x < x0 + mg,
              "south": lambda x, y: y > y1 - mg, "north": lambda x, y: y < y0 + mg}[side]

    def short(src_keys, obs_keys):
        pts = set(fixed) | set(src_keys) | set(obs_keys)
        lat = {p: p for p in pts}
        fl, _, _ = EB.flow_bound(lat, pts, {p: srcs[p][0] for p in src_keys}, w, cl, r_own, r_other, (), ex)
        return fl < len(src_keys)

    sk, ok_ = list(srcs), list(obst)
    if not short(sk, ok_):
        return None
    for p in list(ok_):                     # deletion: the fewest plan vias that still prove it short
        t = [q for q in ok_ if q != p]
        if short(sk, t):
            ok_ = t
    for p in list(sk):
        t = [q for q in sk if q != p]
        if t and short(t, ok_):
            sk = t
    return [(srcs[p][0], srcs[p][1], L) for p in sk] + [(obst[p][0], obst[p][1], None) for p in ok_]


def check_command(M, plan, ck, out):
    import subprocess
    pj = Path(out) / "plan.check.json"
    pj.write_text(json.dumps(plan_json(M, plan, None), indent=1))
    cmd = [a.replace("{plan}", str(pj)) for a in ck["cmd"]]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode == 0:
        return None
    if r.returncode != 1:
        raise InputError(f"check command {cmd} exited {r.returncode}: {r.stderr[-400:]}")
    ng = json.loads(r.stdout.strip().splitlines()[-1])["nogood"]
    return [(f["net"], f["site"], f.get("layer")) for f in ng]


def run_checks(M, plan, out):
    for ck in M.S.get("checks", []):
        if ck["type"] == "escape":
            ng = check_escape(M, plan, ck)
        elif ck["type"] == "command":
            ng = check_command(M, plan, ck, out)
        else:
            raise InputError(f"unknown check type {ck['type']!r}")
        if ng:
            return ck.get("name", f"{ck['type']}:{ck.get('part')}:{ck.get('layer')}"), ng
    return None, None


def plan_json(M, plan, sv):
    S = M.S
    o = {"nets": {}, "order": {}}
    for net, c in sorted(plan.items()):
        o["nets"][net] = c.as_json(S)
        o["nets"][net]["site_xy"] = {s: S["sites"][s]["xy"] for s in c.sites}
    for si, (nm, x, _) in enumerate(M.stations):
        per = {}
        for net, c in plan.items():
            for (s2, L), k in c.keys.items():
                if s2 == si:
                    per.setdefault(L, []).append((k, net))
        o["order"][nm] = {L: [n for _, n in sorted(v)] for L, v in sorted(per.items())}
    return o


# ---------------------------------------------------------------- one variant

def solve_variant(S, a, out, log):
    terms = Term(S)
    allc, stations = build_choices(S, terms)
    M = Model(S, terms, allc, stations)
    nch = sum(len(v) for v in allc.values())
    log(f"  model: {len(allc)} nets, {nch} choices, {len(M.r)} terms, {len(M.order_lits)} order literals, "
        f"{len(stations)} stations")
    base_off = [t for t in M.r if not terms.granted(t)]
    res = {"model": {"nets": len(allc), "choices": nch, "order_literals": len(M.order_lits)}, "cuts": []}

    def loop(assume, objective, phase):
        for it in range(a.max_iter):
            sv, st, dt = M.solve(assume, a.time, a.workers, a.seed, objective)
            name = sv.StatusName(st)
            log(f"  {phase} solve {it}: {name} in {dt:.1f} s")
            if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                return sv, st, None
            plan = plan_of(M, sv)
            ckname, ng = run_checks(M, plan, out)
            if not ng:
                return sv, st, plan
            log(f"    check {ckname} failed: no-good over {len(ng)} assignment(s)")
            res["cuts"].append({"check": ckname, "nogood": ng})
            M.nogood(ng)
        return None, "LOOP_LIMIT", None

    pobj = [c.pref * xv for net, cs in allc.items() for c, xv in zip(cs, M.x[net]) if c.pref]
    # feasibility first (an objective can keep CP-SAT from any first plan inside --time); then,
    # from that plan as a hint, the plan nearest the preference
    sv, st, plan = loop([M.r[t].Not() for t in base_off], None, "baseline")
    if plan is not None and pobj:
        for net, cs in allc.items():
            for c, xv in zip(cs, M.x[net]):
                M.m.AddHint(xv, 1 if c is plan[net] else 0)
        sv2, st2, plan2 = loop([M.r[t].Not() for t in base_off], sum(pobj), "nearest")
        M.m.ClearHints()
        if plan2 is not None:
            sv, st, plan = sv2, st2, plan2
        else:
            st = None                                  # the feasibility plan stands; its cost unproven
    if st == "LOOP_LIMIT":
        res["status"] = "LOOP_LIMIT"
        return res
    if plan is not None:
        res["status"] = "PLAN"
        res["terms_used"] = sorted(t for t in M.r if sv.Value(M.r[t]))
        if pobj:                                     # the plan nearest the caller's preference
            res["cost"] = int(sum(c.pref for c in plan.values()))
            res["cost_proven_least"] = st == cp_model.OPTIMAL
        res["plan"] = plan_json(M, plan, sv)
        return res
    if st != cp_model.INFEASIBLE:
        res["status"] = "UNKNOWN"
        res["why"] = f"baseline solve ended {sv.StatusName(st)} at --time {a.time}: not a proof"
        return res
    core = [M.r[t].Not() for t in base_off]
    idx = sv.SufficientAssumptionsForInfeasibility()
    lit2t = {M.r[t].Not().Index(): t for t in base_off}
    res["core"] = sorted({lit2t.get(i, str(i)) for i in idx})
    if not idx and base_off:
        res["core_note"] = "the solver returned no assumption subset (infeasible without any term restriction?)"
    obj = sum(terms.cost(t) * M.r[t] for t in M.r)
    sv, st, plan = loop([], obj, "relax")
    if st == "LOOP_LIMIT":
        res["status"] = "LOOP_LIMIT"
        return res
    if plan is None:
        if st == cp_model.INFEASIBLE:
            res["status"] = "NO_RELAXATION"
        else:
            res["status"] = "UNKNOWN"
            res["why"] = f"baseline INFEASIBLE (proven); the relaxation solve ended {sv.StatusName(st)}"
        return res
    used = sorted((t for t in M.r if sv.Value(M.r[t]) and not terms.granted(t)), key=lambda t: (terms.cost(t), t))
    res["relaxation"] = [{"term": t, "cost": terms.cost(t)} for t in used]
    res["relaxation_cost"] = sum(terms.cost(t) for t in used)
    res["status"] = "RELAXED" if st == cp_model.OPTIMAL else "RELAXED_UNPROVEN"
    res["plan"] = plan_json(M, plan, sv)
    return res


def overall(statuses):
    if "PLAN" in statuses:
        return "PLAN"
    for s in ("UNKNOWN", "LOOP_LIMIT"):
        if s in statuses:
            return s
    if "RELAXED_UNPROVEN" in statuses:
        return "RELAXED_UNPROVEN"
    return "RELAXED" if "RELAXED" in statuses else "NO_RELAXATION"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--out", required=True)
    ap.add_argument("--time", type=float, default=120.0, help="seconds per solve")
    ap.add_argument("--workers", type=int, default=0, help="0: every core")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--variant", action="append", help="solve only these variants (by name)")
    ap.add_argument("--max-iter", type=int, default=50, help="solve-check-cut rounds per phase")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    if a.workers <= 0:
        a.workers = os.cpu_count() or 8
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    log = (lambda s: None) if a.quiet else (lambda s: print(s, flush=True))
    try:
        S0 = json.loads(Path(a.input).read_text())
        variants = S0.get("variants") or [{"name": "base"}]
        if a.variant:
            variants = [v for v in variants if v["name"] in a.variant]
            if not variants:
                raise InputError(f"no variant named {a.variant}")
        R = {"input": str(a.input), "time": a.time, "workers": a.workers, "seed": a.seed, "variants": {}}
        for v in variants:
            S = apply_variant(S0, v)
            if v.get("requires"):
                S["variant_requires"] = v["requires"]
            log(f"variant {v['name']}:")
            t0 = time.time()
            r = solve_variant(S, a, out, log)
            r["seconds"] = round(time.time() - t0, 1)
            R["variants"][v["name"]] = r
            log(f"  -> {r['status']}" + (f" {[x['term'] for x in r.get('relaxation', [])]}" if "relaxation" in r else ""))
    except InputError as e:
        print(f"chanplan: input error: {e}", file=sys.stderr)
        return 1
    st = overall([r["status"] for r in R["variants"].values()])
    R["status"] = st
    best = [(n, r) for n, r in R["variants"].items() if r["status"] == "PLAN"] or \
           sorted([(n, r) for n, r in R["variants"].items() if "relaxation" in r], key=lambda t: t[1]["relaxation_cost"])
    if best:
        R["best_variant"] = best[0][0]
        (out / "plan.json").write_text(json.dumps({"variant": best[0][0], **best[0][1]["plan"]}, indent=1))
    (out / "result.json").write_text(json.dumps(R, indent=1, default=list))
    print(f"chanplan: {st}" + (f" (variant {R.get('best_variant')})" if best else ""))
    return EXIT[st]


if __name__ == "__main__":
    sys.exit(main())
