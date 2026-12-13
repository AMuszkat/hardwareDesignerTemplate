#!/usr/bin/env python3
"""Routing for a board, one gated group at a time (see <board>/ROUTING_PLAN.md).

    tools/kpy tools/route/route.py status --board board1 [--nets]
    tools/kpy tools/route/route.py check  --board board1 routing/R1_power.json
    tools/kpy tools/route/route.py apply  --board board1 routing/R1_power.json
    tools/kpy tools/route/route.py rip    --board board1 R1
    tools/kpy tools/route/route.py render --board board1 [--out DIR]
    tools/kpy tools/route/route.py angles --board board1 [--nets]
    tools/kpy tools/route/route.py edge   --board board1
    tools/kpy tools/route/route.py audit  --board board1              # every rule of the guide, on the board as it is
    tools/kpy tools/route/route.py rules  --board board1              # what the guide's table switches on

  status  what is routed and what is open: per net class, per group, and the
          groups already applied (from their manifests).  Read-only.
  check   write the plan into a SCRATCH COPY of the board and judge it with
          KiCad's own DRC (schematic parity on).  Any violation not already in
          the baseline fails the plan.  Then every rule of the board's
          general_routing_guide.md that DRC cannot express, every pour's
          island count (a pour the plan splits fails), every pour island
          holding a pad or via cut off from its net (pournet), and every
          breach of the class clearance by copper running out of an area a
          .kicad_dru rule relaxes (areaclear.py: DRC judges such a segment
          by the area's number over its whole length), and every review
          finding (handoff/findings.json) that holds before and fails with
          the plan -- a pour neck DRC passes.  Read-only.
  apply   check, then write to the real board (KiCad closed, backup first),
          read back, and record every UUID in <board>/routing/<group>.applied.json
          so the group can be ripped out again.
  rip     delete exactly the copper a group applied, by UUID.  KiCad closed.
  render  colour PNGs of the whole board (top, bottom, inner layers).
  angles  audit the copper already on the board: every joint 0 or 45 degrees.
  edge    audit the copper already on the board against the copper-to-edge
          minimum (the guide's "copper to edge", else Board Setup's).
  audit   every rule of the guide on the copper already laid: DRC, angles,
          edge, copper shape, via links, ground beside, non-functional pads,
          area clear (areaclear.py), pour islands, pournet.  One PASS/FAIL line each; exit 1 on a failure.  The
          group report quotes it.
  rules   print the rules the guide's table switches on, each with its source.

THE GATE IS KICAD'S DRC, NOT ARITHMETIC OF MINE.  A hand-written clearance
check that uses the track's own net class misses that KiCad enforces the
STRICTER of the two nets' clearances (a Default track beside a Power pad needs
the Power clearance).  So `check` writes the plan into a copy and asks KiCad.

THE RULES are in <board>/general_routing_guide.md: prose for the reader and
one table the tools read (tools/route/guide.py).  A rule absent from the table
is not run; `route.py rules` prints what is.  In brief, what the table can
switch on: joints 0/45, copper to edge, via to pad gap and the 45-degree link,
copper shape, class width, thermals, plane layers, no-via classes, class
layers, keep-outs, a via field (a BGA), ground beside, frozen copper.

A plan may carry, besides tracks/vias/zones:
  rips      [{"net", "layer", "pts": [[x, y], [x, y]], "width"?}]   segments to remove first
  ripvias   [{"net", "at": [x, y]}]                                  vias to remove first
  polyrips  [{"net", "layer", "at": [x0, y0]}]                      net-tied polygons to remove (first vertex)
  polys     [{"net", "layer", "pts": [[x, y], ...]}]                 net-tied copper polygons to add
  nfpvias   [{"net", "at": [x, y]}]                                  vias ON THE BOARD that take "remove unconnected
                                                                     layers" IN PLACE (their UUID, and so the manifest
                                                                     of the group that laid them, is kept)
  thermals  true                                                     type the guide's thermal policy, then refill
  opens     [{"net", "why"}]                                         nets the plan leaves open on purpose (below)
`apply` lays them in that order, in one save, and the manifest records what
was added (by UUID) and what was removed (a rip is undone from the backup).

NON-FUNCTIONAL PADS.  Where the fab removes the unconnected inner pads of the
vias inside named courtyards (14_fab), <board>/routing/prelayout.json names
them: "nfp_vias": {"refs": ["U1", "U300"], "why": "<the handoff line>"}.  Then
`check` refuses a plan that leaves a via inside such a courtyard without
KiCad's "remove unconnected layers" (a plan via carries "nfp": true), `apply`
reads the flag back from the saved file, and `audit` fails on every such via
on the board (the "nfp" line).  DRC never sees it: the inner via-to-via rule
allows the pads.  Without the key the rule is not run, and `audit` says so.

EXIT LANES.  A BGA's ring-1 / ring-2 balls leave on its own outer layer (straight out, between two
ring-1 lands) before their tracks exist, so DRC sees no via, pad or stub standing in a lane, and an
escape count on the vias calls the lane free.  <board>/routing/prelayout.json names the parts:
"exit_lanes": [{"ref": "U1", "plan": "<its bga_fanout.py plan>", "side"?, "gate"?, "why"}]
(exitlane.py's docstring).  Then `check` judges every entry whose courtyard (+1 mm) the plan's copper
or rips come near, on the board before and with the plan, and refuses a ball the plan leaves without
the lane it had (RULE exitlane:); `audit` prints an `exitlane` line.  Without the key, "not run".

A NET THE PLAN OPENS.  `check` counts every net's open connections (its pads in n pieces of copper
are n - 1, by KiCad's connectivity) on the board before the plan and with it: a net joined before
(0) and open with the plan fails (RULE opens:) -- the total "open connections A -> B" hides a net a
plan's rips open behind the 60 it closes (board1 R_LSJ joint1: PMIC_EN, joined on L1, open after).
A net the plan means to leave open is named in "opens", each with its reason: printed every run,
never failed; one declared and not opened is printed to be deleted.

A DECLARED VIA LINK IS STILL JUDGED ON ITS SHAPE.  vialink.py lifts a site declared in
routing/vialink_exceptions.json whatever its shape; the declaration grants the ONCE-BENT link
(10_layout #48 (3)): two pieces, one axial and one at 45 degrees, in either order, out of the
pad's centre line and into the via's centre, pad centre to via centre at most 3.0 mm straight.
`check` re-walks every declared multi-piece (via-angle) link and fails one this plan makes that
is any other shape (RULE vialink: declared ... is not the once-bent link).

A STALE PLAN IS REFUSED BEFORE ANY GATE (origin.py; exit 5).  A planner writes
<plan>.origin.json beside its plan: the spec's hash and the board file's.
`check` and `apply` refuse a plan whose spec has changed, whose board has
changed by anything but route.py's own recorded applies and rips, whose copper
is not what the planner wrote, or that a later run retired (<plan>.stale.json)
-- naming each, and what changed in the spec.  `--accept-stale WHAT` (spec,
board, plan, retired, comma separated, or all) applies it all the same.  A plan
with no origin record (hand-written, another tool's, an older one) gets one
line saying it was not tested.  Every apply and rip appends the board's hash
before and after to <board>/routing/board_steps.jsonl.
"""

import argparse
from collections import defaultdict
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "place"))
import place as P  # noqa: E402  (die, quiet_stderr, Board, board_dir_arg)

die, quiet_stderr, Board = P.die, P.quiet_stderr, P.Board
boardsel = P.boardsel
sys.path.insert(0, str(ROOT / "tools" / "route"))
sys.path.insert(0, str(ROOT / "tools" / "copper"))
import guide                                                # noqa: E402
import exitlane as EL                                       # noqa: E402
import checks as CK                                         # noqa: E402  (tools/route: the findings' rules, measured)
import origin                                               # noqa: E402  (tools/route: a plan's origin record)
import areaclear as AC                                      # noqa: E402  (tools/route: clearance past a relaxed area)
import drccache                                             # noqa: E402  (tools/place)
import budget                                               # noqa: E402  (tools/route: a group's effort budget)


def group_of(plan_path, plan):
    g = plan.get("group")
    if not g:
        die(f"{plan_path}: the plan has no \"group\"")
    return g


def manifest_path(board_dir, group):
    return board_dir / "routing" / f"{group}.applied.json"


# ---------------------------------------------------------------------------
# what a plan REMOVED: recorded whole at apply, laid again by rip
# ---------------------------------------------------------------------------

def _sexpr(pn, item):
    io = pn.PCB_IO_KICAD_SEXPR()
    io.Format(item)
    return io.GetStringOutput(True)


def _norm(sx):
    return " ".join(str(sx).replace("(", " ( ").replace(")", " ) ").split())


def item_record(pn, it):
    """A removed track, arc, via or net-tied polygon, recorded whole for the manifest: the fields a
    reader (and the already-gone match) wants -- uuid, net, layer(s), xy, width / size and drill, the
    via's type and flags (remove unconnected layers, tenting) -- and KiCad's own s-expression of the
    item, from which `rip` lays it again exactly (every padstack flag KiCad 10 has: tenting,
    covering, plugging, capping, filling, backdrill; a field-by-field rebuild would drop some)."""
    mm = pn.ToMM
    xy = lambda v: [round(mm(v.x), 6), round(mm(v.y), 6)]          # noqa: E731
    r = {"uuid": it.m_Uuid.AsString(), "net": it.GetNetname()}
    t = it.Type()
    if t == pn.PCB_VIA_T:
        top, bot = it.TopLayer(), it.BottomLayer()
        try:
            size = it.GetWidth(top)
        except TypeError:
            size = it.GetWidth()
        r.update(kind="via", at=xy(it.GetPosition()), size=round(mm(size), 6), drill=round(mm(it.GetDrillValue()), 6),
                 layers=[it.GetBoard().GetLayerName(top) if it.GetBoard() else str(top),
                         it.GetBoard().GetLayerName(bot) if it.GetBoard() else str(bot)],
                 via_type=int(it.GetViaType()), remove_unconnected=bool(it.GetRemoveUnconnected()),
                 tenting={"front": int(it.GetFrontTentingMode()), "back": int(it.GetBackTentingMode())})
    elif t == pn.PCB_ARC_T:
        r.update(kind="arc", layer=it.GetLayerName(), pts=[xy(it.GetStart()), xy(it.GetEnd())],
                 mid=xy(it.GetMid()), width=round(mm(it.GetWidth()), 6))
    elif t == pn.PCB_TRACE_T:
        r.update(kind="track", layer=it.GetLayerName(), pts=[xy(it.GetStart()), xy(it.GetEnd())],
                 width=round(mm(it.GetWidth()), 6))
    else:
        poly = it.GetPolyShape()
        r.update(kind="poly", layer=it.GetLayerName(),
                 pts=[xy(poly.CVertex(i)) for i in range(poly.VertexCount())])
    r["sexpr"] = _sexpr(pn, it)
    return r


def rec_matches(rec, kind, r):
    """does a removal record (item_record, or an older plan's own entry) name the item a plan's rip
    entry names: the same net, layer and place (0.01 mm), as rip_plan matches the board"""
    net = rec.get("net", "")
    if not (net == r["net"] or short(net) == r["net"] or net == short(r["net"])):
        return False
    near = lambda p, q: abs(p[0] - q[0]) < 0.01 and abs(p[1] - q[1]) < 0.01      # noqa: E731
    if kind == "via":
        return rec.get("kind") == "via" and near(rec["at"], r["at"])
    if rec.get("layer") != r["layer"]:
        return False
    if kind == "track":
        if rec.get("kind") not in ("track", "arc"):
            return False
        a, b = sorted(map(tuple, rec["pts"])), sorted(map(tuple, r["pts"]))
        return near(a[0], b[0]) and near(a[1], b[1])
    return rec.get("kind") == "poly" and near(rec["at"] if "at" in rec else rec["pts"][0], r["at"])


def prior_removed(board_dir, group):
    """[(record, source)] of what earlier applies of `group` removed and no rip restored: the live
    manifest (an `apply --force`, or a check of a group already applied), then the last ripped one.
    A manifest written before removals were recorded gives its plan's own rip entries instead
    (kind, net, place; no s-expression, so nothing to rebuild them from)."""
    rd = Path(board_dir) / "routing"
    out = []
    for man in (rd / f"{group}.applied.json", rd / f"{group}.applied.json.ripped"):
        if not group or not man.exists():
            continue
        try:
            j = json.loads(man.read_text())
        except ValueError:
            continue
        if "removed_items" in j:
            back = set(j.get("restored") or [])
            out += [(rec, man.name) for rec in j["removed_items"] if rec.get("uuid") not in back]
            continue
        if not any((j.get("removed") or {}).values()) or not j.get("plan"):
            continue
        pf = Path(j["plan"])
        cands = [c for base in (pf, ROOT / pf, Path(board_dir) / pf, rd / pf.name) for c in
                 (base.with_name(base.stem + ".ripped.json"), base)]
        pf = next((c for c in cands if c.exists()), None)
        if pf is None:
            continue
        try:
            old = json.loads(pf.read_text())
        except ValueError:
            continue
        src = f"{man.name}, an older manifest: its plan {pf.name}"
        out += [(dict(kind="track", net=e["net"], layer=e["layer"], pts=e["pts"], unrecorded=True), src)
                for e in old.get("rips", [])]
        out += [(dict(kind="via", net=e["net"], at=e["at"], unrecorded=True), src) for e in old.get("ripvias", [])]
        out += [(dict(kind="poly", net=e["net"], layer=e["layer"], at=e["at"], unrecorded=True), src)
                for e in old.get("polyrips", [])]
    return out


def restore_items(B, recs):
    """Lay each removal record again on the in-memory board B from its s-expression (KiCad's own
    parser, the clipboard's path: the same UUID, geometry and flags), its net set on B by name.
    Returns (restored uuids, notes, keep): `keep` holds the parsed boards alive until B is saved."""
    pn = B.pn
    io = pn.PCB_IO_KICAD_SEXPR()
    have = {str(i.m_Uuid.AsString()) for i in list(B.b.GetTracks()) + list(B.b.GetDrawings())}
    done, notes, keep = [], [], []
    for r in recs:
        what = f"{r.get('kind', '?')} {short(r.get('net', ''))} at {r.get('at') or (r.get('pts') or ['?'])[0]}"
        if not r.get("sexpr"):
            notes.append(f"{what}: no record to rebuild it from (gone before an apply that recorded it)")
            continue
        if r.get("uuid") in have:
            notes.append(f"{what}: already on the board (uuid {r['uuid'][:8]}), left as it is")
            continue
        net = B.b.FindNet(r["net"]) if r.get("net") else None
        if r.get("net") and net is None:
            notes.append(f"{what}: its net {r['net']!r} is not on the board any more; not restored")
            continue
        pb = pn.Cast_to_BOARD(io.Parse(f"(kicad_pcb (version {pn.SEXPR_BOARD_FILE_VERSION}) (generator route) "
                                       f"{r['sexpr']})"))
        keep.append(pb)
        items = list(pb.GetTracks()) + list(pb.GetDrawings())
        if len(items) != 1:
            notes.append(f"{what}: its record parsed to {len(items)} items; not restored")
            continue
        it = items[0]
        pb.Remove(it)
        B.b.Add(it)
        if net is not None:
            it.SetNet(net)
        if _norm(_sexpr(pn, it)) != _norm(r["sexpr"]):
            notes.append(f"{what}: laid again, but KiCad writes it differently from its record -- compare by hand")
        done.append(str(it.m_Uuid.AsString()))
    return done, notes, keep


def stale_gate(a, B, verb):
    """Is the plan still what its origin record says, on the spec and the board it was planned
    for (origin.judge)?  Before any gate: a DRC verdict on a plan routed from another spec is a
    verdict on the wrong copper.  Prints one line each for plan, spec and board -- both the spec
    and the board are named whether or not they are the reason -- and exits 5 on anything
    `--accept-stale` does not name.  A plan with no record passes with one line."""
    accept = {w.strip() for w in (getattr(a, "accept_stale", "") or "").split(",") if w.strip()}
    if "all" in accept:
        accept = set(origin.WHAT)
    if accept - set(origin.WHAT):
        die(f"--accept-stale: {sorted(accept - set(origin.WHAT))} is not one of {', '.join(origin.WHAT)}, all")
    v = origin.judge(a.plan, a.board, B.pcb)
    left = [w for w in origin.WHAT if w in v["stale"] and w not in accept]
    taken = [w for w in origin.WHAT if w in v["stale"] and w in accept]
    if v["origin"] is None and not v["stale"]:
        print("\n".join(v["lines"]))
        return
    name = Path(a.plan).name
    print(f"STALE PLAN {name}" if v["stale"] else f"origin of {name}:")
    print("\n".join(v["lines"]))
    if v["origin"] and v["stale"]:
        print(f"   planned {v['origin'].get('planned', '?')} by: {v['origin'].get('by', '?')}")
    if taken:
        print(f"   --accept-stale {','.join(taken)}: {verb} all the same, on your word")
    if left:
        print(f"   nothing {verb}. Run the planner again on the spec (it replaces the plan), or pass "
              f"--accept-stale {','.join(left + taken)} to have this file {verb} as it is")
        sys.exit(5)


# ---------------------------------------------------------------------------
# the board, with the routing bits place.Board does not model
# ---------------------------------------------------------------------------

class RBoard(Board):
    def __init__(self, board_dir):
        super().__init__(board_dir)
        pn = self.pn
        self.layer_id = {}
        self.netnames = sorted(str(n) for n in self.b.GetNetsByName().keys() if str(n))
        self._classes = None
        self.gates = load_gates(board_dir)

    def net(self, name):
        n = self.b.FindNet(str(name))
        if n is None:
            die(f"net not on the board: {name!r} (route.py status --nets lists them)")
        return n

    def netclass(self, name):
        return self.net(name).GetNetClassName() or "Default"

    def netclasses(self, name):
        """The net's classes as a list: KiCad reports a net assigned to two
        classes as "Power,HV", which is the name of neither."""
        return [c.strip() for c in self.netclass(name).split(",") if c.strip()] or ["Default"]

    def _class(self, name, key):
        """A class number from the .kicad_pro (pcbnew's NETCLASS object is opaque
        through SWIG, so the classes are read from the project file)."""
        if self._classes is None:
            pro = next(self.dir.glob("*.kicad_pro"), None)
            j = json.loads(pro.read_text()) if pro else {}
            self._classes = {c.get("name"): c for c in j.get("net_settings", {}).get("classes", [])}
        c = next((self._classes[n] for n in self.netclasses(name) if n in self._classes),
                 None) or self._classes.get("Default") or {}
        return c.get(key)

    def class_width(self, name):
        return self._class(name, "track_width")

    def rule_widths(self, name, layer):
        """The track widths the board's custom rules give a net on a layer: every
        `(constraint track_width ... (opt W))` whose `(layer ...)` takes this layer (outer /
        inner / a name) and whose condition names one of the net's classes as
        `A.NetClass == 'X'` (board_setup.py's own form -- 14_fab's per-layer widths, 50 ohm at
        0.178 on the outer layers where the class carries layer 3's 0.1016)."""
        if not hasattr(self, "_rules"):
            import re as _re
            self._rules = []
            dru = next(self.dir.glob("*.kicad_dru"), None)
            text = dru.read_text() if dru else ""
            for blk in _re.split(r"\n(?=\(rule )", text):
                m = _re.search(r"\(constraint track_width[^\n]*\(opt ([0-9.]+)mm\)", blk)
                if not m:
                    continue
                lay = _re.search(r"\(layer \"?([^\")]+)\"?\)", blk)
                cls = set(_re.findall(r"A\.NetClass == '([^']+)'", blk))
                self._rules.append((lay.group(1) if lay else None, cls, float(m.group(1))))
        outer = layer in ("F.Cu", "B.Cu")
        out = set()
        for lay, cls, w in self._rules:
            if lay not in (None, layer) and not (lay == "outer" and outer) and not (lay == "inner" and not outer):
                continue
            if cls & set(self.netclasses(name)):
                out.add(round(w, 4))
        return out

    def class_clearance(self, name):
        return self._class(name, "clearance")

    def layer(self, name):
        """A layer id by name (KiCad's canonical name or the board's own)."""
        if name not in self.layer_id:
            lid = self.b.GetLayerID(name)
            if lid < 0 or not self.b.IsLayerEnabled(lid):
                die(f"layer {name!r} is not on this board")
            self.layer_id[name] = lid
        return self.layer_id[name]

    def copper_layers(self):
        """Canonical names (F.Cu, In1.Cu, ... B.Cu) -- a board may rename its layers."""
        return [self.pn.BOARD.GetStandardLayerName(l) for l in self.b.GetEnabledLayers().CuStack()]

    def canon(self, name):
        """A layer named either way (canonical or the board's own) -> canonical."""
        return self.pn.BOARD.GetStandardLayerName(self.layer(name))

    def field(self, ref):
        """(x0, y0, x1, y1) of a footprint's pad field (pad centres), and the
        lattice of diagonal centres of its pad grid -- where a dog-bone via sits."""
        f = self.fps.get(ref)
        if not f:
            return None, []
        pads = [(self.mm(p.GetPosition().x), self.mm(p.GetPosition().y)) for p in f.Pads()]
        xs, ys = sorted({round(x, 3) for x, _ in pads}), sorted({round(y, 3) for _, y in pads})
        box = (min(xs), min(ys), max(xs), max(ys))
        lattice = [((xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2)
                   for i in range(len(xs) - 1) for j in range(len(ys) - 1)]
        return box, lattice

    def keepout_rect(self, k):
        """A guide keep-out as absolute board mm.  "rect" is board-relative
        (the outline's top-left is 0, 0; null = open on that side), like
        placement.json; "from_placement" names a placement.json keep-out."""
        r = k.get("rect")
        if r is None and k.get("from_placement"):
            r = next((q["rect"] for q in self.cfg.get("keepouts", []) if q["name"] == k["from_placement"]), None)
            if r is None:
                die(f"guide keep-out {k.get('name')!r}: no placement.json keep-out named "
                    f"{k['from_placement']!r}")
        if r is None:
            die(f"guide keep-out {k.get('name')!r} has neither \"rect\" nor \"from_placement\"")
        o = self.outline
        return (o[0] + r[0] if r[0] is not None else -1e9, o[1] + r[1] if r[1] is not None else -1e9,
                o[0] + r[2] if r[2] is not None else 1e9, o[1] + r[3] if r[3] is not None else 1e9)

    # -- writing ----------------------------------------------------------
    def add_track(self, net, layer, width, a, b):
        pn = self.pn
        t = pn.PCB_TRACK(self.b)
        t.SetStart(pn.VECTOR2I(pn.FromMM(a[0]), pn.FromMM(a[1])))
        t.SetEnd(pn.VECTOR2I(pn.FromMM(b[0]), pn.FromMM(b[1])))
        t.SetWidth(pn.FromMM(width))
        t.SetLayer(self.layer(layer))
        t.SetNet(self.net(net))
        self.b.Add(t)
        return t

    def add_via(self, net, at, pad, drill, top="F.Cu", bottom="B.Cu", nfp=False):
        pn = self.pn
        v = pn.PCB_VIA(self.b)
        v.SetPosition(pn.VECTOR2I(pn.FromMM(at[0]), pn.FromMM(at[1])))
        v.SetWidth(pn.FromMM(pad))
        v.SetDrill(pn.FromMM(drill))
        v.SetLayerPair(self.layer(top), self.layer(bottom))
        if nfp:
            # "nfp": the fab removes this via's unconnected INNER pads (non-functional pads,
            # 14_fab) -- KiCad's "remove unconnected layers", the start and end layers kept;
            # DRC then measures an inner-layer track to the hole, not to a pad
            v.Padstack().SetUnconnectedLayerMode(pn.UNCONNECTED_LAYER_MODE_REMOVE_EXCEPT_START_AND_END)
        v.SetNet(self.net(net))
        self.b.Add(v)
        return v

    def add_zone(self, net, layer, poly, pad_connection=None, min_width=None, priority=None, clearance=None,
                 holes=None, thermal_gap=None, spoke_width=None):
        pn = self.pn
        z = pn.ZONE(self.b)
        z.SetLayer(self.layer(layer))
        z.SetNet(self.net(net))
        if min_width is not None:
            # KiCad's default minimum fill width (0.25 mm) is wider than the bridges
            # a fine-pitch BGA field leaves between antipads, so a pour under one
            # fragments unless this comes down to the fab's minimum.
            z.SetMinThickness(pn.FromMM(min_width))
        # A zone's OWN clearance, or KiCad's default 0.5 mm applies: antipads that
        # wide round every via leave no fill between neighbouring vias and strand
        # caps on islands of their own.  Default: the net's class clearance.
        if clearance is None:
            clearance = self.class_clearance(net) or 0.2
        z.SetLocalClearance(pn.FromMM(clearance))
        if priority is not None:
            z.SetAssignedPriority(int(priority))    # higher wins where two pours overlap
        if pad_connection:
            # "tht_thermal": reliefs on through-hole pads, solid on SMD
            z.SetPadConnection({"solid": pn.ZONE_CONNECTION_FULL,
                                "thermal": pn.ZONE_CONNECTION_THERMAL,
                                "tht_thermal": pn.ZONE_CONNECTION_THT_THERMAL,
                                "none": pn.ZONE_CONNECTION_NONE}[pad_connection])
        if thermal_gap is not None:
            z.SetThermalReliefGap(pn.FromMM(thermal_gap))
        if spoke_width is not None:
            z.SetThermalReliefSpokeWidth(pn.FromMM(spoke_width))
        pts = pn.VECTOR_VECTOR2I()
        for x, y in poly:
            pts.append(pn.VECTOR2I(pn.FromMM(x), pn.FromMM(y)))
        z.AddPolygon(pts)
        # holes: polygons cut out of the outline (a BGA's ball field, standoff keep-outs)
        for hole in holes or []:
            ol = z.Outline()
            h = ol.NewHole(0)
            for x, y in hole:
                ol.Append(pn.FromMM(x), pn.FromMM(y), 0, h)
        z.SetIsFilled(False)
        self.b.Add(z)
        return z

    def fill_zones(self):
        """Fill every zone on this board.  Without it a pour is an outline: DRC
        sees no copper, the open count does not move, and a GUI review shows a
        board that is not the one that was checked.  Connectivity is built first:
        the filler reads it to know which inner-layer pads of a "remove unconnected
        layers" via exist, and a plan's new track to such a via left only the bare
        hole cleared -- DRC (which rebuilds it) then sees the pad inside the pour
        (board1 R_U1Wlay8: 7 false clearance hits, 0 after a connected refill)."""
        self.b.BuildConnectivity()
        with P.quiet_stderr():
            filler = self.pn.ZONE_FILLER(self.b)
            filler.Fill(self.b.Zones())

    def rip_plan(self, plan):
        """The plan's rips, ripvias and polyrips, removed from the in-memory board.
        Returns {"rips": n, "ripvias": n, "polyrips": n}.  Each removed item is recorded whole
        in self.removed_items (item_record: its fields and KiCad's own s-expression), for the
        manifest, so `rip` can lay it again.  A listed item that is not on the board is DONE
        when an earlier apply of this group recorded removing it and no rip restored it
        (prior_removed; its record is carried on, with a note) -- else it stops the plan,
        naming it (it was written against another board)."""
        import poly as POLY
        mm = self.pn.ToMM
        n = {"rips": 0, "ripvias": 0, "polyrips": 0}
        self.removed_items, self.rip_notes = [], []
        prior = None

        def gone(kind, r, what):
            nonlocal prior
            if prior is None:
                prior = prior_removed(self.dir, plan.get("group", ""))
            hit = next(((rec, src) for rec, src in prior if rec_matches(rec, kind, r)), None)
            if hit is None:
                return False
            rec, src = hit
            self.removed_items.append(rec)
            note = (f"note: plan rips {what} that is already gone -- an earlier apply of {plan.get('group')} "
                    f"removed it ({src}) and no rip restored it: taken as done"
                    + ("" if rec.get("sexpr") else "; that record cannot rebuild it (an older manifest), so a rip "
                       "of this group will not restore it either"))
            self.rip_notes.append(note)
            print(note)
            return True

        def nearest(kind, net):
            pts = []
            for t in self.b.GetTracks():
                if (t.Type() == self.pn.PCB_VIA_T) != (kind == "via"):
                    continue
                if t.GetNetname() == net or short(t.GetNetname()) == net:
                    pts.append((mm(t.GetPosition().x), mm(t.GetPosition().y)) if kind == "via"
                               else (mm(t.GetStart().x), mm(t.GetStart().y)))
            return pts
        for r in plan.get("rips", []):
            (x1, y1), (x2, y2) = r["pts"]
            want = sorted([(x1, y1), (x2, y2)])
            hit = None
            for t in self.b.GetTracks():
                if t.Type() == self.pn.PCB_VIA_T or t.GetLayerName() != r["layer"]:
                    continue
                if t.GetNetname() != r["net"] and short(t.GetNetname()) != r["net"]:
                    continue
                if "width" in r and abs(mm(t.GetWidth()) - r["width"]) > 0.001:
                    continue
                a_, e_ = t.GetStart(), t.GetEnd()
                have = sorted([(mm(a_.x), mm(a_.y)), (mm(e_.x), mm(e_.y))])
                if all(abs(have[i][j] - want[i][j]) < 0.01 for i in range(2) for j in range(2)):
                    hit = t
                    break
            if hit is None:
                what = f"a {r['net']} segment on {r['layer']} at {r['pts']}"
                if gone("track", r, what):
                    continue
                die(f"plan rips {what} that is not on the board, and no earlier apply of "
                    f"{plan.get('group')} records removing it")
            self.removed_items.append(item_record(self.pn, hit))
            self.b.RemoveNative(hit)
            n["rips"] += 1
        for r in plan.get("ripvias", []):
            hit = next((t for t in self.b.GetTracks() if t.Type() == self.pn.PCB_VIA_T
                        and (t.GetNetname() == r["net"] or short(t.GetNetname()) == r["net"])
                        and abs(mm(t.GetPosition().x) - r["at"][0]) < 0.01 and abs(mm(t.GetPosition().y) - r["at"][1]) < 0.01), None)
            if hit is None:
                what = f"a {r['net']} via at {r['at']}"
                if gone("via", r, what):
                    continue
                near = sorted(nearest("via", r["net"]), key=lambda q: math.hypot(q[0] - r["at"][0], q[1] - r["at"][1]))
                die(f"plan rips {what} that is not on the board, and no earlier apply of {plan.get('group')} "
                    f"records removing it"
                    + (f" (the nearest {short(r['net'])} via is at ({near[0][0]:.3f}, {near[0][1]:.3f}), "
                       f"{math.hypot(near[0][0] - r['at'][0], near[0][1] - r['at'][1]):.3f} mm off)" if near
                       else f" ({short(r['net'])} has no via on the board)"))
            self.removed_items.append(item_record(self.pn, hit))
            self.b.RemoveNative(hit)
            n["ripvias"] += 1
        for r in plan.get("polyrips", []):
            hit = POLY.match(self.b, self.pn, r)
            if hit is None:
                what = f"a {r['net']} polygon on {r['layer']} at {r['at']}"
                if gone("poly", r, what):
                    continue
                die(f"plan rips {what} that is not on the board, and no earlier apply of "
                    f"{plan.get('group')} records removing it")
            self.removed_items.append(item_record(self.pn, hit))
            self.b.RemoveNative(hit)
            n["polyrips"] += 1
        return n

    def retype_plan(self, plan):
        """The plan's "nfpvias": each names a via ON THE BOARD (net and position, as
        "ripvias" does) that takes KiCad's "remove unconnected layers" in place -- the
        fab's non-functional pad removal (14_fab), start and end layers kept.  The via
        keeps its UUID, so the manifest of the group that laid it still names it and
        `rip` of that group still removes exactly its copper; ripping the via and laying
        it again would move it into this plan's manifest.  Returns the vias named (one
        already typed is named too: the plan states the board's state, it does not
        depend on it)."""
        mm = self.pn.ToMM
        out = []
        vias = [t for t in self.b.GetTracks() if t.Type() == self.pn.PCB_VIA_T] if plan.get("nfpvias") else []
        for r in plan.get("nfpvias", []):
            hit = [t for t in vias if (t.GetNetname() == r["net"] or short(t.GetNetname()) == r["net"])
                   and abs(mm(t.GetPosition().x) - r["at"][0]) < 0.01 and abs(mm(t.GetPosition().y) - r["at"][1]) < 0.01]
            if len(hit) != 1:
                die(f"plan types a {r['net']} via at {r['at']} for \"remove unconnected layers\" (nfpvias) and "
                    f"{'it is not on the board' if not hit else f'{len(hit)} vias of that net stand there'}")
            hit[0].Padstack().SetUnconnectedLayerMode(self.pn.UNCONNECTED_LAYER_MODE_REMOVE_EXCEPT_START_AND_END)
            out.append(hit[0])
        return out

    def write_plan(self, plan):
        """Everything the plan declares, onto this in-memory board, in order:
        rips, the vias re-typed in place ("nfpvias"), then polygons, tracks, vias and
        zones, then the thermal policy, then a refill.  Returns the items added (and
        the removal counts, and the vias re-typed)."""
        import poly as POLY
        made = {"tracks": [], "vias": [], "zones": [], "polys": []}
        made["removed"] = self.rip_plan(plan)
        made["retyped"] = self.retype_plan(plan)
        for q in plan.get("polys", []):
            made["polys"].append(POLY.add(self.b, self.pn, q))
        for t in plan.get("tracks", []):
            pts = t["pts"]
            for a, b in zip(pts, pts[1:]):
                made["tracks"].append(self.add_track(t["net"], t.get("layer", "F.Cu"),
                                                     t["width"], a, b))
        for v in plan.get("vias", []):
            made["vias"].append(self.add_via(v["net"], v["at"], v.get("pad", 0.6),
                                             v.get("drill", 0.3),
                                             v.get("top", "F.Cu"), v.get("bottom", "B.Cu"),
                                             nfp=bool(v.get("nfp"))))
        for z in plan.get("zones", []):
            made["zones"].append(self.add_zone(z["net"], z["layer"], z["poly"],
                                               pad_connection=z.get("pad_connection"),
                                               min_width=z.get("min_width"), priority=z.get("priority"),
                                               clearance=z.get("clearance"), holes=z.get("holes"),
                                               thermal_gap=z.get("thermal_gap"), spoke_width=z.get("spoke_width")))
        if plan.get("thermals"):
            import thermals as TH
            if not self.gates.get("thermals"):
                die("the plan says \"thermals\": true but the guide has no 'thermals' row")
            TH.apply(self.b, self.pn, self.gates)
        if made["zones"] or made["polys"] or made["removed"]["rips"] or plan.get("thermals") or any(True for _ in self.b.Zones()):
            self.fill_zones()
        return made

    def save(self, path=None):
        """Save, then READ THE FILE BACK and compare every track's and via's net
        with what this board was told.  Returns the differences, as text.

        ⚠ pcbnew re-nets copper on the way to disk: a track or via that touches
        a pad of ANOTHER net, with no pad of its own net in the same piece of
        copper, is silently given the pad's net.  The short is then not a short
        any more -- DRC sees one net, the open count looks right, and the plan's
        GND stub is a +3V3 stub.  The only place it shows is here."""
        want = {t.m_Uuid.AsString(): (t.GetNetname(), t.GetLayerName(),
                                      self.mm(t.GetPosition().x), self.mm(t.GetPosition().y),
                                      "via" if t.Type() == self.pn.PCB_VIA_T else "track")
                for t in self.b.GetTracks()}
        with quiet_stderr():
            ok = self.pn.SaveBoard(str(path or self.pcb), self.b)
        if not ok:
            die("SaveBoard failed", 4)
        with quiet_stderr():
            chk = self.pn.LoadBoard(str(path or self.pcb))
        moved = []
        for t in chk.GetTracks():
            w = want.get(t.m_Uuid.AsString())
            if w and w[0] != t.GetNetname():
                moved.append(f"{w[4]} on {w[1]} at ({w[2]:.3f}, {w[3]:.3f}) was {short(w[0]) or 'no net'} "
                             f"and is saved as {short(t.GetNetname()) or 'no net'}: it touches copper "
                             f"of that net (a SHORT that KiCad hides by renaming)")
        return moved

    def edge_segs(self):
        """The board outline as segments in mm, cut-outs included -- from KiCad's
        own outline builder (arcs and circles sampled, polygons closed)."""
        rings = self.rings
        if not rings:
            o = self.outline
            rings = [[(o[0], o[1]), (o[2], o[1]), (o[2], o[3]), (o[0], o[3])]]
        return [(a, b) for pts in rings for a, b in zip(pts, pts[1:] + pts[:1])]


# ---------------------------------------------------------------------------
# DRC, through place.py's gate (schematic parity on)
# ---------------------------------------------------------------------------

def drc_report(pcb, cache=True):
    """The board's DRC report.  A board's own file is cached by content (tools/place/drccache.py:
    the same board state never runs kicad-cli twice); a scratch copy is run with cache=False."""
    return drc_done(drccache.start(pcb, cache=cache))


def drc_done(run):
    rep, msg = run.result()
    if rep is None:
        die(f"kicad-cli pcb drc failed: {msg.strip()[-300:]}", 4)
    return rep


def viol_keys(rep):
    keys = []
    for v in rep.get("violations", []):
        items = tuple(sorted(i.get("description", "") for i in v.get("items", [])))
        keys.append((v["type"], v.get("description", ""), items))
    return keys


SHORT_TYPES = ("shorting_items", "tracks_crossing")


def drc_shorts(rep):
    """[(type, its items)] for every DRC violation that joins two nets.  Never accepted by a plan, never
    inherited from the board a plan is built on, and a gate of its own in the audit -- whose `drc` row
    fails anyway while a board is half routed, so a new short there reads as one more failure.
    TRAP (board1 NORTHGAP r192, 2026-11-25): a transplant laid an AUD_BCLK via on R1's DRAM_DATA9_B
    stub; the next check took that board as its base and passed, apply and audit too."""
    return [(v["type"], "; ".join(sorted(i.get("description", "") for i in v.get("items", []))))
            for v in rep.get("violations", []) if v["type"] in SHORT_TYPES]


def open_count(rep):
    return len(rep.get("unconnected_items", []))


def open_conn(b):
    """The board's unrouted connections by KiCad's own connectivity (pcbnew).  DRC's report lists
    unconnected items only up to a cap (499 on board 1, 1264 open), so a count from it stops moving
    on a big board: 22 nets closed end to end read '0 closed'."""
    import pcbnew
    if isinstance(b, (str, Path)):
        b = pcbnew.LoadBoard(str(b))
    b.BuildConnectivity()
    return b.GetConnectivity().GetUnconnectedCount(False)


def net_opens(b):
    """{net name: open connections} by KiCad's connectivity: a net whose pads lie in n separate pieces
    of copper is n - 1 open (GetConnectedItems returns a pad's whole piece).  Nets with fewer than
    two pads are left out.  The per-net count the total of open_conn hides: board1 R_LSJ joint1
    closed 62 and opened PMIC_EN, and "282 -> 220" read as progress."""
    import pcbnew
    if isinstance(b, (str, Path)):
        b = pcbnew.LoadBoard(str(b))
    b.BuildConnectivity()
    c = b.GetConnectivity()
    by = defaultdict(list)
    for f in b.GetFootprints():
        for p in f.Pads():
            if p.GetNetCode() > 0:
                by[p.GetNetCode()].append(p)
    out = {}
    for pads in by.values():
        if len(pads) < 2:
            continue
        seen, n = set(), 0
        for p in pads:
            if p.m_Uuid.AsString() in seen:
                continue
            n += 1
            seen.add(p.m_Uuid.AsString())
            seen.update(x.m_Uuid.AsString() for x in c.GetConnectedItems(p) if x.Type() == pcbnew.PCB_PAD_T)
        out[pads[0].GetNetname()] = n - 1
    return out


def opens_gate(plan, before, after):
    """(notes, failures): every net joined before the plan (0 open) and open with it fails, unless
    the plan names it in "opens" with its reason -- then it is printed, every run."""
    decl = {}
    for e in plan.get("opens", []):
        if not isinstance(e, dict) or not e.get("net") or not (e.get("why") or "").strip():
            die(f'plan: "opens" entries are {{"net": NAME, "why": REASON}}, each with its reason: {e!r}')
        decl[e["net"]] = e["why"]
    def declared(net):
        return next((w for k, w in decl.items() if k == net or k == short(net)), None)
    opened = sorted(n for n, k in after.items() if k > 0 and before.get(n, 0) == 0)
    worse = sorted(n for n, k in after.items() if before.get(n, 0) > 0 and k > before[n])
    notes = [f"opens: {sum(1 for k in before.values() if k)} net(s) open before, {sum(1 for k in after.values() if k)} "
             f"with this plan; {len(opened)} joined before and open with it"
             + (f", {len(worse)} open before and more open with it ({', '.join(short(n) for n in worse[:6])})" if worse else "")]
    bad = []
    for n in opened:
        w = declared(n)
        if w is None:
            bad.append(f"opens: the plan opens {short(n)} ({after[n]} open), joined before it -- name it in the plan's "
                       f"\"opens\" with the reason, or join it")
        else:
            notes.append(f"OPENS {short(n)} ({after[n]} open), declared: {w}")
    for k in decl:
        if not any(k == n or k == short(n) for n in opened):
            notes.append(f"opens: {k} declared but not opened by this plan -- delete it from the plan")
    return notes, bad


# ---------------------------------------------------------------------------
# rule gates
# ---------------------------------------------------------------------------

def load_gates(board_dir):
    """The rules of <board>/general_routing_guide.md (tools/route/guide.py).
    No guide, or an empty table: KiCad's DRC alone judges a plan."""
    return guide.load(board_dir)


def short(net):
    """The leaf of a hierarchical net name: '/Power/+3V3' -> '+3V3'."""
    return net.rsplit("/", 1)[-1]


def _seg_hits_rect(a, b, r):
    """Does segment a-b touch the rectangle r = (x0, y0, x1, y1)?"""
    if any(r[0] <= p[0] <= r[2] and r[1] <= p[1] <= r[3] for p in (a, b)):
        return True
    n = max(2, int(math.dist(a, b) / 0.05))
    return any(r[0] <= a[0] + (b[0] - a[0]) * k / n <= r[2] and r[1] <= a[1] + (b[1] - a[1]) * k / n <= r[3]
               for k in range(n + 1))


def via_clear_sites(B, plan=None):
    """The guide's "via clear of class": vias (the plan's, else the board's) whose centre lies
    nearer a class track's centreline than the rule's minimum -- the via's inner-layer antipad
    opening the reference plane under that class's tracks.  DRC cannot see it: the antipad is
    on another layer, and the two nets never touch.  [(rule, via net, (x, y), track net, d)]"""
    rules = B.gates.get("via_clear", [])
    if not rules:
        return []
    pn, mm = B.pn, B.pn.ToMM
    segs = defaultdict(list)                   # class -> [(net, a, b)]
    def add(net, a, b):
        for c in B.netclasses(net):
            segs[c].append((net, a, b))
    for t in B.b.GetTracks():
        if t.Type() == pn.PCB_TRACE_T:
            add(t.GetNetname(), (mm(t.GetStart().x), mm(t.GetStart().y)), (mm(t.GetEnd().x), mm(t.GetEnd().y)))
    vias = []
    if plan is None:
        vias = [(t.GetNetname(), (mm(t.GetPosition().x), mm(t.GetPosition().y)))
                for t in B.b.GetTracks() if t.Type() == pn.PCB_VIA_T]
    else:
        for t in plan.get("tracks", []):
            for a, b in zip(t["pts"], t["pts"][1:]):
                add(t["net"], tuple(a), tuple(b))
        vias = [(v["net"], tuple(v["at"])) for v in plan.get("vias", [])]

    def dseg(p, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = dx * dx + dy * dy
        u = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
        return math.dist(p, (a[0] + u * dx, a[1] + u * dy))
    out = []
    for r in rules:
        for net, at in vias:
            if short(net) in r["except"] or r["class"] in B.netclasses(net):
                continue
            near = [(dseg(at, a, b), n) for n, a, b in segs.get(r["class"], []) if n != net]
            if near:
                d, n = min(near)
                if d < r["min"] - 1e-6:
                    out.append((r, net, at, n, d))
    return out


def rule_gates(B, plan):
    """The rules KiCad's DRC cannot express, from the guide. Returns failures."""
    G = B.gates
    bad = []
    necks = {(n["net"], round(float(n["width"]), 4)) for n in plan.get("necks", [])}
    planes = {B.canon(q["layer"]): q for q in G.get("plane_layers", [])}
    cvias = {q["class"]: q for q in G.get("class_vias", [])}
    clays = {q["class"]: dict(q, layers=[B.canon(n) for n in q["layers"]]) for q in G.get("class_layers", [])}
    keeps = [(k, B.keepout_rect(k)) for k in G.get("keepouts", [])]
    fields = []
    for fv in G.get("field_vias", []):
        box, lattice = B.field(fv["ref"])
        if box is None:
            bad.append(f"field-via: {fv['ref']} is not on the board ({fv['source']})")
            continue
        fields.append((fv, box, lattice))
    # A `bga field` courtyard: the guide makes the fab's escape rule the rule inside it (a neck-down
    # between the balls, 14_fab's per-courtyard class), so a track there narrower than its class is
    # that neck, not a width failure; wider than the class still fails, and DRC holds the minimum.
    # board1 R1a, 2026-11-23: 12 DDR_DIFF escapes at 0.1016 inside U500 (14_fab BGA_ESCAPE_U500)
    # failed "class wants 0.142" with 0 new DRC.
    bga_cy = [(ref, tuple(B.mm(v) for v in box)) for ref, box in guide.field_parts(B.b, G, B.pn)
              if any(f["ref"] == ref for f in G.get("bga_fields", []))]

    def bga_at(x, y, tol=0.0):
        """The bga field whose courtyard holds (x, y), grown by tol (a neck that ends ON the edge,
        where the class width resumes, ends within its own width of it)."""
        return next((ref for ref, (x0, y0, x1, y1) in bga_cy
                     if x0 - tol <= x <= x1 + tol and y0 - tol <= y <= y1 + tol), None)

    def field_at(x, y, margin=None):
        for fv, box, lat in fields:
            m = float(fv.get("margin", 0.4)) if margin is None else margin
            if box[0] - m <= x <= box[2] + m and box[1] - m <= y <= box[3] + m:
                return fv, box, lat
        return None

    for t in plan.get("tracks", []):
        net, lay, w = t["net"], B.canon(t.get("layer", "F.Cu")), round(float(t["width"]), 4)
        clss = B.netclasses(net)
        cls = ", ".join(clss)
        if lay in planes:
            bad.append(f"plane: {net} has a track on {lay}, the {planes[lay]['net']} plane "
                       f"({planes[lay]['source']})")
        cl = next((clays[c] for c in clss if c in clays), None)
        if cl and short(net) not in cl.get("except", []) and lay not in cl["layers"]:
            bad.append(f"class-layer: {net} is {cls} class and stays on {', '.join(cl['layers'])}, "
                       f"not {lay} ({cl['source']})")
        segs = list(zip(t["pts"], t["pts"][1:])) or [(t["pts"][0], t["pts"][0])]
        for k, rect in keeps:
            if not set(clss) & set(k.get("forbid_classes", [])) or \
                    (k.get("layers") and lay not in [B.canon(n) for n in k["layers"]]):
                continue
            if any(_seg_hits_rect(tuple(a), tuple(b), rect) for a, b in segs):
                bad.append(f"keepout: {cls} net {net} enters {k['name']!r} on {lay} ({k['source']})")
        inside = next((f for f in (field_at(x, y) for x, y in t["pts"]) if f), None)
        if inside and inside[0].get("widths"):
            # inside a field the field's own range governs: a track that starts in
            # the field and runs out keeps its width to the end of the lane rather
            # than widening at an arbitrary point
            lo, hi = (float(v) for v in inside[0]["widths"])
            if not (lo - 1e-6 <= w <= hi + 1e-6) and (net, w) not in necks:
                bad.append(f"width: {net} track {w} mm is inside {inside[0]['ref']}'s field, which "
                           f"takes {lo}-{hi} mm ({inside[0]['source']}; declare it in \"necks\" "
                           f"with a reason if deliberate)")
        elif "class_width" in G:
            want = B.class_width(net)
            bga_neck = want and w < want and all(bga_at(x, y, w) for x, y in t["pts"])   # the whole piece inside
            if want and abs(w - want) > 1e-6 and (net, w) not in necks and w not in B.rule_widths(net, lay) \
                    and not bga_neck:
                bad.append(f"width: {net} track {w} mm, class {cls} wants {want} mm "
                           f"({G['class_width']['source']}; declare it in \"necks\" with a reason "
                           f"if deliberate)")

    for r, net, at, n, d in via_clear_sites(B, plan):
        bad.append(f"via-clear: {short(net)} via at ({at[0]:.3f}, {at[1]:.3f}) is {d:.3f} mm from "
                   f"{short(n)} ({r['class']}), under {r['min']} mm ({r['source']})")

    # vias per net for the capped classes: the board's own plus the plan's
    if cvias:
        count = defaultdict(int)
        for t in B.b.GetTracks():
            if t.Type() == B.pn.PCB_VIA_T and t.GetNetname():
                count[t.GetNetname()] += 1
        on_board = dict(count)
        for v in plan.get("vias", []):
            count[v["net"]] += 1
        for net in sorted({v["net"] for v in plan.get("vias", [])}):
            rule = next((cvias[c] for c in B.netclasses(net) if c in cvias), None)
            if not rule:
                continue
            cap = int(rule.get("except", {}).get(short(net), rule.get("max_vias", 0)))
            if count[net] > cap:
                bad.append(f"class-via: {net} ({rule['class']} class) may have "
                           f"{'no via' if cap == 0 else f'at most {cap} via(s)'} on the board; this "
                           f"plan makes {count[net]} ({on_board.get(net, 0)} already placed) "
                           f"({rule['source']})")

    for v in plan.get("vias", []):
        net = v["net"]
        x, y = v["at"]
        pad, drill = round(float(v.get("pad", 0.6)), 4), round(float(v.get("drill", 0.3)), 4)
        f = field_at(x, y, 0.0)
        if f:
            fv, _box, lattice = f
            want = (round(float(fv["pad"]), 4), round(float(fv["drill"]), 4))
            if (pad, drill) != want:
                bad.append(f"field-via: via on {net} at ({x}, {y}) is inside {fv['ref']}'s field and "
                           f"is {pad}/{drill}, must be {want[0]}/{want[1]} ({fv['source']})")
            if fv.get("on_lattice") and lattice and min(math.dist((x, y), q) for q in lattice) > 0.05:
                near = min(lattice, key=lambda q: math.dist((x, y), q))
                bad.append(f"field-via: via on {net} at ({x}, {y}) is not on a diagonal centre of "
                           f"{fv['ref']}'s pad grid (nearest {near[0]:.3f}, {near[1]:.3f}) ({fv['source']})")
        else:
            for fv, _box, _lat in fields:
                if fv.get("outside_refused", True) and \
                        (pad, drill) == (round(float(fv["pad"]), 4), round(float(fv["drill"]), 4)):
                    bad.append(f"field-via: a {pad}/{drill} via on {net} at ({x}, {y}) is OUTSIDE "
                               f"{fv['ref']}'s field, the only place that via is allowed ({fv['source']})")

    for z in plan.get("zones", []):
        q = planes.get(B.canon(z["layer"]))
        if q and short(z["net"]) != short(q["net"]):
            bad.append(f"plane: a zone on {z['layer']} must be {q['net']}, not {z['net']} ({q['source']})")
    return bad



# ---------------------------------------------------------------------------
# non-functional pads: the vias that must drop their unconnected inner pads
# ---------------------------------------------------------------------------

NFP_SPEC = "routing/prelayout.json"


def nfp_rule(B):
    """The footprints inside whose courtyard every via carries KiCad's "remove unconnected
    layers" -- the fab's non-functional pad removal, where the handoff's fab page asks for it.
    From <board>/routing/prelayout.json: "nfp_vias": {"refs": ["U1", "U300"], "why": "<the
    handoff line>"}.  None when the board does not name any: the rule is then not run.

    No gate tested the flag (board1 RV22.4: 3 vias of a hand-merged plan; RV59.1: all 259 of
    two courtyards, laid by a merged plan whose vias had no "nfp") and KiCad's DRC cannot: the
    pads that stay are legal copper, they only thin the planes' webs and make the order's
    "remove non-functional pads" say something the board does not."""
    p = B.dir / NFP_SPEC
    r = json.loads(p.read_text()).get("nfp_vias") if p.exists() else None
    if not r:
        return None
    refs = r.get("refs") or []
    if not refs or not isinstance(refs, list):
        die(f"{NFP_SPEC}: \"nfp_vias\" takes {{\"refs\": [\"U1\", ...], \"why\": \"<the handoff line>\"}}")
    areas = []
    for ref in refs:
        fp = B.b.FindFootprintByReference(ref)
        if fp is None:
            die(f"{NFP_SPEC}: \"nfp_vias\" names {ref}, which is not on the board")
        polys = [q for q in (fp.GetCourtyard(B.pn.F_CrtYd), fp.GetCourtyard(B.pn.B_CrtYd)) if q.OutlineCount()]
        if not polys:
            die(f"{NFP_SPEC}: \"nfp_vias\" names {ref}, whose footprint has no courtyard")
        areas.append((ref, polys))
    return {"refs": refs, "areas": areas, "source": r.get("why") or f"{NFP_SPEC} (no source given)"}


def nfp_lacking(B, rule):
    """The vias on B's board whose centre lies inside one of the rule's courtyards and that
    keep their unconnected inner pads: [(ref, net, x, y, uuid)], in the board's order."""
    out = []
    for t in B.b.GetTracks():
        if t.Type() != B.pn.PCB_VIA_T or t.GetRemoveUnconnected():
            continue
        p = t.GetPosition()
        ref = next((ref for ref, polys in rule["areas"] if any(q.Contains(p) for q in polys)), None)
        if ref:
            out.append((ref, t.GetNetname(), B.mm(p.x), B.mm(p.y), str(t.m_Uuid.AsString())))
    return out


def exitlane_spec(B):
    """prelayout.json "exit_lanes" (exitlane.py), each ref on the board, or None."""
    try:
        e = EL.load_spec(B.dir)
    except EL.Usage as ex:
        die(str(ex))
    for x in e or []:
        if B.b.FindFootprintByReference(x["ref"]) is None:
            die(f"{EL.SPEC}: \"exit_lanes\" names {x['ref']}, which is not on the board")
    return e


def nfp_text(lack, n=4):
    """'259 (U1 225, U300 34): GND (26.500, 19.000), ...' -- the count, per part, the first few."""
    per = defaultdict(int)
    for ref, *_ in lack:
        per[ref] += 1
    return (f"{len(lack)} ({', '.join(f'{r} {k}' for r, k in per.items())}): "
            + ", ".join(f"{short(net)} ({x:.3f}, {y:.3f})" for _r, net, x, y, _u in lack[:n])
            + (" ..." if len(lack) > n else ""))


# ---------------------------------------------------------------------------
# copper to board edge
# ---------------------------------------------------------------------------

def edge_min(B):
    """(minimum, where it came from): the guide's "copper to edge", else Board Setup."""
    e = B.gates.get("edge")
    if e:
        return float(e["min"]), e["source"]
    return B.edge_clr, "Board Setup copper-to-edge (the guide has no 'copper to edge' row)"


def _pt_seg(p, a, b):
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)


def _seg_seg(a, b, c, d):
    """Distance between two segments that do not cross (copper never crosses the outline)."""
    return min(_pt_seg(a, c, d), _pt_seg(b, c, d), _pt_seg(c, a, b), _pt_seg(d, a, b))


def edge_clearance(edges, a, b=None, half=0.0):
    """Copper-to-edge of a segment a-b (or a point) of half-width `half`."""
    b = b or a
    return min(_seg_seg(a, b, e0, e1) for e0, e1 in edges) - half


def edge_gate(B, plan):
    """New copper closer than the "edge" gate's minimum to the outline, unless the
    plan declares it in "edge_ok".  Not run without an "edge" gate: KiCad's DRC
    already enforces Board Setup's copper-to-edge, and the gate exists for a
    stricter number (the fab's minimum plus its outline tolerance)."""
    if "edge" not in B.gates:
        return []
    EDGE_MIN, src = edge_min(B)
    edges = B.edge_segs()
    ok = {(e["net"], e.get("layer")): float(e["min"]) for e in plan.get("edge_ok", [])}
    bad = []

    def allowed(net, layer):
        return ok.get((net, layer), ok.get((net, None), EDGE_MIN))

    for t in plan.get("tracks", []):
        hw = float(t["width"]) / 2
        pts = t["pts"] if len(t["pts"]) > 1 else t["pts"] * 2
        worst = min(edge_clearance(edges, tuple(p), tuple(q), hw) for p, q in zip(pts, pts[1:]))
        if worst < allowed(t["net"], t.get("layer", "F.Cu")) - 1e-6:
            bad.append(f"edge: {short(t['net'])} on {t.get('layer', 'F.Cu')} comes {worst:.3f} mm from the "
                       f"board edge (>= {EDGE_MIN}: {src})")
    for v in plan.get("vias", []):
        c = edge_clearance(edges, tuple(v["at"]), None, float(v.get("pad", 0.6)) / 2)
        if c < allowed(v["net"], "via") - 1e-6:
            bad.append(f"edge: via on {short(v['net'])} at {tuple(v['at'])} is {c:.3f} mm from the board edge")
    for z in plan.get("zones", []):
        poly = [tuple(p) for p in z["poly"]]
        c = min(edge_clearance(edges, p) for p in poly)
        if c < allowed(z["net"], z["layer"]) - 1e-6:
            bad.append(f"edge: {short(z['net'])} zone on {z['layer']} has its outline {c:.3f} mm from the board edge")
    return bad


# ---------------------------------------------------------------------------
# the angle gate -- tracks turn by 45 degrees only (the guide's "joints" row)
# ---------------------------------------------------------------------------

ANGLE_TOL = 0.5          # degrees


def angle_gate(board, pn, collect=None):
    """Every joint between two track segments is 0 or 45 degrees; a right-angle
    turn is two 45-degree joints with a diagonal between them at least one track
    width long; no arcs.  Entries into a pad or a via are free (the pad edge is
    not a joint); pours are polygons and exempt.  Every layer, every class.

    A JOINT is a point where two or more segments of one net on one layer share
    an end, or where one segment's end lands on another's interior (a tee), and
    which is neither inside a pad of that net nor on one of its vias.  At a
    junction of three or more the AXES must be 0 or 45 degrees apart: a 45-degree
    branch is the compliant tee, and its other pair is then necessarily 135.

    Returns (joints_checked, [violation dict]).  Runs on a pcbnew BOARD, so the
    same code judges a plan on its scratch copy and the copper already laid.
    `collect`, a list, receives the segment uuids of every joint checked."""
    mm = pn.ToMM
    segs, viol = [], []
    for t in board.GetTracks():
        if t.Type() == pn.PCB_VIA_T:
            continue
        if t.Type() == pn.PCB_ARC_T:
            viol.append(dict(kind="arc", net=t.GetNetname(), layer=t.GetLayerName(),
                             at=(mm(t.GetStart().x), mm(t.GetStart().y)), uuids=[t.m_Uuid.AsString()],
                             why="an arc: the angle gate allows none"))
            continue
        a, b = t.GetStart(), t.GetEnd()
        if (a.x, a.y) == (b.x, b.y):
            continue
        segs.append(dict(net=t.GetNetCode(), name=t.GetNetname(), layer=t.GetLayer(),
                         lname=t.GetLayerName(), a=(a.x, a.y), b=(b.x, b.y), w=t.GetWidth(),
                         uuid=t.m_Uuid.AsString()))
    pads, vias = defaultdict(list), defaultdict(list)
    for f in board.GetFootprints():
        for p in f.Pads():
            pads[p.GetNetCode()].append(p)
    for t in board.GetTracks():
        if t.Type() == pn.PCB_VIA_T:
            vias[t.GetNetCode()].append((t.GetPosition().x, t.GetPosition().y,
                                         t.GetBoundingBox().GetWidth() // 2))

    def free(net, layer, pt):
        for vx, vy, r in vias[net]:
            if (vx - pt[0]) ** 2 + (vy - pt[1]) ** 2 <= r * r:
                return True
        v = pn.VECTOR2I(int(pt[0]), int(pt[1]))
        return any(p.IsOnLayer(layer) and p.HitTest(v) for p in pads[net])

    SNAP = 2000                                    # 2 um: two ends this close are one node
    nodes = defaultdict(list)
    for i, s_ in enumerate(segs):
        for end in ("a", "b"):
            x, y = s_[end]
            nodes[(s_["net"], s_["layer"], round(x / SNAP), round(y / SNAP))].append((i, end))

    def out(i, end):                               # unit vector leaving the node along segment i
        s_ = segs[i]
        p, q = (s_["a"], s_["b"]) if end == "a" else (s_["b"], s_["a"])
        d = math.hypot(q[0] - p[0], q[1] - p[1])
        return ((q[0] - p[0]) / d, (q[1] - p[1]) / d)

    def turn(u, v):                                # 0 = straight on, 90 = right angle
        dot = max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1]))
        return 180.0 - math.degrees(math.acos(dot))

    def near(x, ok):
        return any(abs(x - k) <= ANGLE_TOL for k in ok)

    checked = 0
    turn_at = {}                                   # (seg, end) -> signed 45-degree turn, for the diagonal rule
    for key, ends in nodes.items():
        net, layer = key[0], key[1]
        pt = segs[ends[0][0]][ends[0][1]]
        if len(ends) >= 2:
            if free(net, layer, pt):
                continue
            checked += 1
            if collect is not None:
                collect.append([segs[i]["uuid"] for i, _e in ends])
            ok = (0.0, 45.0) if len(ends) == 2 else (0.0, 45.0, 135.0)
            for m in range(len(ends)):
                for n in range(m + 1, len(ends)):
                    u, v = out(*ends[m]), out(*ends[n])
                    tn = turn(u, v)
                    if not near(tn, ok):
                        viol.append(dict(kind="corner" if len(ends) == 2 else "junction",
                                         net=segs[ends[m][0]]["name"], layer=segs[ends[m][0]]["lname"],
                                         at=(mm(pt[0]), mm(pt[1])), angle=round(tn, 1),
                                         uuids=[segs[ends[m][0]]["uuid"], segs[ends[n][0]]["uuid"]],
                                         why=f"a {tn:.0f}-degree joint"))
                    elif len(ends) == 2 and near(tn, (45.0,)):
                        # each segment remembers which way its NEIGHBOUR leaves the joint
                        turn_at[ends[m]], turn_at[ends[n]] = v, u
        else:                                       # a lone end: does it land on another segment?
            i, end = ends[0]
            for j, o in enumerate(segs):
                if j == i or o["net"] != net or o["layer"] != layer:
                    continue
                ax, ay = o["a"]
                bx, by = o["b"]
                L2 = (bx - ax) ** 2 + (by - ay) ** 2
                tt = ((pt[0] - ax) * (bx - ax) + (pt[1] - ay) * (by - ay)) / L2
                if not 0.0 < tt < 1.0:
                    continue
                d = math.hypot(ax + tt * (bx - ax) - pt[0], ay + tt * (by - ay) - pt[1])
                if d > SNAP or math.hypot(pt[0] - ax, pt[1] - ay) < SNAP or math.hypot(pt[0] - bx, pt[1] - by) < SNAP:
                    continue
                if free(net, layer, pt):
                    break
                checked += 1
                if collect is not None:
                    collect.append([segs[i]["uuid"], o["uuid"]])
                u = out(i, end)
                ov = ((bx - ax) / math.sqrt(L2), (by - ay) / math.sqrt(L2))
                tn = turn(u, ov)
                if not near(tn, (0.0, 45.0, 135.0, 180.0)):
                    viol.append(dict(kind="tee", net=segs[i]["name"], layer=segs[i]["lname"],
                                     at=(mm(pt[0]), mm(pt[1])), angle=round(tn, 1),
                                     uuids=[segs[i]["uuid"], o["uuid"]],
                                     why=f"a tee at {min(tn, 180 - tn):.0f} degrees to the track it joins"))
                break
    # the diagonal of a right-angle turn is at least one track width long
    for i, s_ in enumerate(segs):
        na, nb = turn_at.get((i, "a")), turn_at.get((i, "b"))
        if na is None or nb is None:
            continue
        # Walk a -> b along this segment: the copper arrives at `a` along -na,
        # runs along d, and leaves `b` along nb.  Two turns of the SAME sense make
        # a right angle (and this is its diagonal); opposite senses are an S-jog.
        # Computed in the segment's own direction, so the answer does not depend
        # on the order the segments happen to be stored in.
        d = out(i, "a")
        c1 = (-na[0]) * d[1] - (-na[1]) * d[0]
        c2 = d[0] * nb[1] - d[1] * nb[0]
        if c1 * c2 > 0:
            ln = math.hypot(s_["b"][0] - s_["a"][0], s_["b"][1] - s_["a"][1])
            if ln < s_["w"] - 1000:
                viol.append(dict(kind="short", net=s_["name"], layer=s_["lname"],
                                 at=(mm(s_["a"][0]), mm(s_["a"][1])), angle=90.0, uuids=[s_["uuid"]],
                                 why=f"the diagonal of a right-angle turn is {mm(ln):.3f} mm, "
                                     f"under one track width ({mm(s_['w']):.3f})"))
    return checked, viol


def group_of_uuid(board_dir):
    own = {}
    for m in sorted((Path(board_dir) / "routing").glob("*.applied.json")):
        j = json.loads(m.read_text())
        for u in j.get("tracks", []) + j.get("vias", []) + j.get("zones", []):
            own[u] = j["group"]
    return own


def cmd_angles(a):
    """Audit the copper already on the board against the angle rule, group by group."""
    B = RBoard(a.board)
    seen = []
    checked, viol = angle_gate(B.b, B.pn, collect=seen)
    own = group_of_uuid(a.board)
    njoint = defaultdict(int)
    for us in seen:
        njoint["+".join(sorted({own.get(u, "unowned") for u in us}))] += 1
    per = defaultdict(list)
    for v in viol:
        gs = sorted({own.get(u, "unowned") for u in v["uuids"]})
        per["+".join(gs)].append(v)
    nseg = defaultdict(int)
    for t in B.b.GetTracks():
        if t.Type() != B.pn.PCB_VIA_T:
            nseg[own.get(t.m_Uuid.AsString(), "unowned")] += 1
    print(f"angles: {checked} joints checked on {sum(nseg.values())} segments; {len(viol)} not at 0 or 45 degrees")
    for g in sorted(set(nseg) | set(njoint)):
        print(f"   {g:12s} {nseg.get(g, 0):4d} segments {njoint.get(g, 0):4d} joints "
              f"{len(per.get(g, [])):4d} not at 0 / 45")
    for g, vs in sorted(per.items()):
        kinds = defaultdict(int)
        for v in vs:
            kinds[v["kind"]] += 1
        print(f"   {g}: " + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())))
        if a.nets:                                 # --nets: list them
            for v in vs:
                print(f"        {v['kind']:8s} {short(v['net']):22s} {v['layer']:7s} "
                      f"({v['at'][0]:.3f}, {v['at'][1]:.3f})  {v['why']}")
    if "angles" not in B.gates:
        print("ANGLES not gated: the guide has no 'joints' row, so this is a report, "
              "not a rule (a rule comes from the handoff, never from a habit)")
        return 0
    print("ANGLES", "PASS" if not viol else "FAIL")
    return 0 if not viol else 1

# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_edge(a):
    """Every track, via and zone outline on the board closer than the minimum to Edge.Cuts."""
    B = RBoard(a.board)
    EDGE_MIN, src = edge_min(B)
    edges = B.edge_segs()
    own = group_of_uuid(B.dir)
    rows = []
    for t in B.b.GetTracks():
        g = own.get(t.m_Uuid.AsString(), "unowned")
        if t.Type() == B.pn.PCB_VIA_T:
            p = (B.pn.ToMM(t.GetPosition().x), B.pn.ToMM(t.GetPosition().y))
            c = edge_clearance(edges, p, None, B.pn.ToMM(t.GetWidth(B.pn.F_Cu)) / 2)
            if c < EDGE_MIN - 1e-6:
                rows.append((c, g, short(t.GetNetname()), "via", f"at ({p[0]:.2f}, {p[1]:.2f})"))
        else:
            p = (B.pn.ToMM(t.GetStart().x), B.pn.ToMM(t.GetStart().y))
            q = (B.pn.ToMM(t.GetEnd().x), B.pn.ToMM(t.GetEnd().y))
            c = edge_clearance(edges, p, q, B.pn.ToMM(t.GetWidth()) / 2)
            if c < EDGE_MIN - 1e-6:
                rows.append((c, g, short(t.GetNetname()), t.GetLayerName(),
                             f"({p[0]:.2f}, {p[1]:.2f})-({q[0]:.2f}, {q[1]:.2f}), {math.dist(p, q):.1f} mm"))
    for z in B.b.Zones():
        if z.GetIsRuleArea():
            continue                               # a keep-out is not copper
        ol = z.Outline()
        pts = [(B.pn.ToMM(ol.Outline(k).CPoint(i).x), B.pn.ToMM(ol.Outline(k).CPoint(i).y))
               for k in range(ol.OutlineCount()) for i in range(ol.Outline(k).PointCount())]
        c = min(edge_clearance(edges, p) for p in pts)
        if c < EDGE_MIN - 1e-6:
            rows.append((c, own.get(z.m_Uuid.AsString(), "unowned"), short(z.GetNetname()),
                         z.GetLayerName(), "zone outline"))
    rows.sort()
    print(f"copper to board edge: {len(rows)} item(s) under {EDGE_MIN} mm ({src})")
    for c, g, n, lay, where in rows:
        print(f"   {c:6.3f} mm  {g:8s} {n:12s} {lay:7s} {where}")
    print("EDGE PASS" if not rows else "EDGE FAIL")
    return 0 if not rows else 1


def cmd_status(a):
    B = RBoard(a.board)
    if a.nets:
        for n in B.netnames:
            print(f"  {B.netclass(n):10s} {n}")
        return 0
    rep = drc_report(B.pcb)
    tracks = [t for t in B.b.GetTracks()]
    vias = [t for t in tracks if t.GetClass() == "PCB_VIA"]
    seg = [t for t in tracks if t.GetClass() != "PCB_VIA"]
    print(f"copper: {len(seg)} track segments, {len(vias)} vias, {len(list(B.b.Zones()))} zones, "
          f"{sum(t.GetLength() for t in seg) / 1e6:.1f} mm")
    print(f"open connections: {open_conn(B.b)} (KiCad's connectivity; DRC's unconnected list shows "
          f"{open_count(rep)}, capped at its report limit)")
    d = {}
    for t in seg:
        d.setdefault(B.netclass(t.GetNetname()) if t.GetNetname() else "?", [0, 0.0])
        e = d[B.netclass(t.GetNetname()) if t.GetNetname() else "?"]
        e[0] += 1
        e[1] += t.GetLength() / 1e6
    for cls, (n, mm) in sorted(d.items()):
        print(f"   {cls:10s} {n:4d} seg {mm:7.1f} mm")
    man = sorted((a.board / "routing").glob("*.applied.json"))
    print(f"groups applied: {len(man)}")
    for m in man:
        j = json.loads(m.read_text())
        print(f"   {j['group']:6s} {j['applied']}  {len(j['tracks'])} seg, {len(j['vias'])} vias, "
              f"{len(j.get('zones', []))} zones   open {j.get('open_before')} -> {j.get('open_after')}")
    return 0


def pour_report(Bx, board):
    """pour.py's report as data, in-process (it refills Bx's zones in memory and never saves):
    {"pours": {"NET on LAYER": {"islands", "untied", "zones"}}, "cutoff": [...], "judged": n, "text": stdout}.
    A net's zones on one layer are one copper set; "cutoff" lists every island holding a pad or
    via that KiCad's connectivity does not join to the rest of its net."""
    if not [z for z in Bx.b.Zones() if not z.GetIsRuleArea() and z.GetNetCode()]:
        return {"pours": {}, "cutoff": [], "judged": 0, "text": ""}
    import argparse as _ap
    import contextlib
    import io
    import pour as POUR
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        r = POUR.report(Bx, _ap.Namespace(board=board, tries=[], over=[], field=None, step=0.05))
    r["text"] = buf.getvalue()
    return r


VERDICT = [None]          # the last check's verdict line, for the group's ledger (budget.py)


def cmd_check(a, quiet=False, gate=True):
    B = RBoard(a.board)
    if gate:
        stale_gate(a, B, "checked")
    plan = json.loads(Path(a.plan).read_text())
    group = group_of(a.plan, plan)
    for k in plan:
        if k not in ("group", "why", "tracks", "vias", "zones", "necks", "accept", "edge_ok",
                     "rips", "ripvias", "polyrips", "polys", "nfpvias", "thermals", "marks", "guides", "opens"):
            die(f"plan: unknown key {k!r}")
    # the baseline: from the cache, else kicad-cli started NOW, running while the scratch is built
    base_run = drccache.start(B.pcb)
    bad = rule_gates(B, plan) + edge_gate(B, plan)

    with tempfile.TemporaryDirectory() as td:
        scratch = Path(td) / B.pcb.name
        shutil.copy2(B.pcb, scratch)
        for extra in ("*.kicad_pro", "*.kicad_sch", "*.kicad_dru", "fp-lib-table", "sym-lib-table"):
            for f in B.dir.glob(extra):
                shutil.copy2(f, Path(td) / f.name)
        if (B.dir / "lib").exists():
            shutil.copytree(B.dir / "lib", Path(td) / "lib", dirs_exist_ok=True)
        S = RBoard(B.dir)
        man = manifest_path(a.board, group)
        if getattr(a, "force", False) and man.exists():
            # judged as `apply --force` will lay it: in place of the group's own copper
            old = json.loads(man.read_text())
            gone = set(old.get("tracks", []) + old.get("vias", []) + old.get("zones", []) + old.get("polys", []))
            for item in list(S.b.GetTracks()) + list(S.b.Zones()) + list(S.b.GetDrawings()):
                if str(item.m_Uuid.AsString()) in gone:
                    S.b.RemoveNative(item)
        made = S.write_plan(plan)
        bad += ["short: " + m for m in S.save(scratch)]
        import pcbnew as _pn
        with quiet_stderr():
            b0 = _pn.LoadBoard(str(Path(B.pcb).resolve()))
        ocs = (open_conn(b0), open_conn(S.b))
        o_notes, o_bad = opens_gate(plan, net_opens(b0), net_opens(S.b))
        bad += o_bad
        copper_notes, cbad = copper_gates(B, S)
        bad += cbad
        # copper that runs out of a relaxed DRC area: KiCad holds a segment that touches the area to the
        # area's number over its whole length, past the edge too (board1 R3ab: 0.1035 past U1_FIRST_MM)
        ac0, ac_info = AC.run(B)
        if ac_info.get("names"):
            ac1, _ = AC.run(S)
            k0 = {AC.key(r) for r in ac0}
            ac_new = [r for r in ac1 if AC.key(r) not in k0]
            copper_notes.append(f"area clear: {len(ac0)} breach(es) past {', '.join(ac_info['names'])} before, "
                                f"{len(ac1)} with this plan ({len(ac_new)} new) (areaclear.py)")
            bad += ["area clear: " + AC.text(r) for r in ac_new]
        nfp = nfp_rule(B)
        if nfp:
            # a via this plan leaves inside a named courtyard with its unconnected inner pads: one it
            # lays without "nfp": true.  Those already on the board are the audit's, counted here
            n0 = nfp_lacking(B, nfp)
            n1 = nfp_lacking(S, dict(nfp, areas=nfp_rule(S)["areas"]))
            old = {u for *_x, u in n0}
            new_nfp = [v for v in n1 if v[4] not in old]
            copper_notes.append(f"nfp: {len(n0)} via(s) inside the courtyards of {', '.join(nfp['refs'])} keep their "
                                f"unconnected inner pads before, {len(n1)} with this plan ({len(new_nfp)} new) ({nfp['source']})")
            bad += [f"nfp: the plan's {short(net)} via at ({x:.3f}, {y:.3f}) is inside {ref}'s courtyard and has no "
                    f"\"nfp\": true -- it would keep a pad on every layer ({nfp['source']})" for ref, net, x, y, _u in new_nfp]
        lanes = exitlane_spec(B)
        for e in lanes or []:
            # a via, pad or stub this plan stands in a BGA ball's unrouted exit lane: DRC cannot see it
            # (no track yet) and an escape count on the vias calls the lane free (board1 RV60.1 / RV60.5)
            if not EL.plan_touches(B, e["ref"], plan):
                continue
            try:
                r0, r1 = EL.judge_entry(B, e), EL.judge_entry(S, e)
            except EL.Usage as ex:
                die(f"{EL.SPEC}: exit_lanes {e['ref']}: {ex}")
            g = r1["gate"]
            new = sorted(set(r1["gate_balls"][g]) - set(r0["gate_balls"][g]))
            copper_notes.append(f"exitlane {e['ref']}: {len(r0['gate_balls'][g])} ball(s) without an exit lane "
                                f"(--gate {g}) before, {len(r1['gate_balls'][g])} with this plan ({len(new)} new)"
                                + (f" ({e['why']})" if e.get("why") else ""))
            for it in r1["gate_items"][g]:
                ls = [h for h in it["lanes"] if h["lane"]["ball"] in new]
                if ls:
                    bad.append(f"exitlane: {EL.item_text(it['item'])} on {r1['layer']} blocks {e['ref']} "
                               + "; ".join(EL.lane_text(h) for h in ls[:4]) + (" ..." if len(ls) > 4 else "")
                               + " (exitlane.py)")
        # a pour this plan splits: DRC passes a pour in pieces, and the audit found it only
        # after apply (board2 R5: vias' antipads cut J1's +5V pins off on a 6 mm2 island)
        p0, p1 = pour_report(B, a.board), pour_report(S, a.board)
        i0 = {k: v["untied"] for k, v in p0["pours"].items()}
        for k_, v_ in sorted(p1["pours"].items()):
            n_ = v_["untied"]
            if n_ > i0.get(k_, 0):
                bad.append(f"pour: {k_} has {n_} untied island(s) with this plan ({i0.get(k_, 0)} before): "
                           f"a piece beside the largest holding no via or through-hole pin of its net (pour.py)")
        # an island holding a pad or via that KiCad's connectivity joins to nothing else of its net
        # (board1 R6a_real: C22.1's via on a 0.3 mm2 NVCC_DRAM island; DRC's unconnected list is capped)
        c0 = {(c["pour"], tuple(sorted(c["items"]))) for c in p0["cutoff"]}
        for c in p1["cutoff"]:
            if (c["pour"], tuple(sorted(c["items"]))) not in c0:
                bad.append(f"pournet: {c['pour']} island {c['area']:.2f} mm2 at ({c['at'][0]:.1f}, {c['at'][1]:.1f}) "
                           f"holds {', '.join(c['items'][:6])} and is cut off from the rest of its net"
                           + (f" (reaches only {', '.join(c['beyond'][:4])})" if c["beyond"] else "") + " (pour.py)")
        # a review finding this plan opens again: every gate above and DRC pass a power pour the plan's
        # vias and tracks narrow below its IPC width, and `audit --findings` saw it only after apply
        # (board1 NORTHGAP T2, 2026-11-25: RV64.1 VDD_ARM In4 and RV64.2 VDD_GPU In5, CHECK PASS on the copy)
        f_rows = guide.findings_rows(P.board_dir_arg(a.board))
        if f_rows:
            f0, f1 = findings_failing(B, f_rows), findings_failing(S, f_rows)
            f_new = [fid for fid in f1 if fid not in f0]
            copper_notes.append(f"findings: {len(f0)} of {len(f_rows)} review finding(s) open before, {len(f1)} "
                                f"with this plan ({len(f_new)} new) (handoff/{guide.FINDINGS_JSON})")
            bad += [f"finding: {fid} ({f1[fid][0]}) holds before and fails with this plan: {f1[fid][1]}"
                    for fid in f_new]
        rep = drc_report(scratch, cache=False)
        base = drc_done(base_run)
        angle_note = "angles: the guide has no 'joints' row, not checked"
        if "angles" in B.gates:
            # whatever this plan adds to the corners already on the board
            src = B.gates["angles"]["source"]
            _c0, a_base = angle_gate(B.b, B.pn)
            a_checked, a_now = angle_gate(S.b, S.pn)
            old_pts = defaultdict(int)
            for v in a_base:
                old_pts[(v["kind"], v["net"], v["layer"], v["at"])] += 1
            for v in a_now:
                k = (v["kind"], v["net"], v["layer"], v["at"])
                if old_pts.get(k):
                    old_pts[k] -= 1
                else:
                    bad.append(f"angle: {short(v['net'])} on {v['layer']} at ({v['at'][0]:.3f}, "
                               f"{v['at'][1]:.3f}): {v['why']} (0 or 45 only: {src})")
            angle_note = (f"angles: {a_checked} joints on the board with this plan, "
                          f"{len(a_now)} not at 0 or 45 degrees ({len(a_base)} before it)")

    base_keys = dict()
    for k in viol_keys(base):
        base_keys[k] = base_keys.get(k, 0) + 1
    new = []
    seen = dict(base_keys)
    for k in viol_keys(rep):
        if seen.get(k):
            seen[k] -= 1
        else:
            new.append(k)
    nseg = len(made["tracks"])
    rm = made["removed"]
    if not quiet:
        print(f"{group}: {nseg} segments, {len(made['vias'])} vias, {len(made['zones'])} zones, "
              f"{len(made['polys'])} polygons" + (f"; removes {rm['rips']} segments, {rm['ripvias']} vias, "
                                                  f"{rm['polyrips']} polygons" if any(rm.values()) else "")
              + (f"; {len(made['retyped'])} vias typed \"remove unconnected layers\" in place" if made["retyped"] else "")
              + ("; thermals re-typed" if plan.get("thermals") else ""))
        oc0, oc1 = ocs
        print(f"open connections {oc0} -> {oc1} ({oc0 - oc1} closed; KiCad's connectivity)")
        for n_ in o_notes:
            print(f"   {n_}")
        for n in plan.get("necks", []):
            print(f"   neck {n['net']} at {n['width']} mm: {n['why']}")
        for e in plan.get("edge_ok", []):
            print(f"   edge_ok {e['net']} to {e['min']} mm: {e.get('why') or 'NO REASON GIVEN'}")
        print(f"   {angle_note}")
        for n_ in copper_notes:
            print(f"   {n_}")
    # A plan may ACCEPT a violation type, with a written reason -- a fanout
    # group ends every escape in free board on purpose, and "track has an
    # unconnected end" is what that looks like to DRC.  It is never a way to wave away a real
    # error: the reason is printed every run and reviewed with the group.
    s0, s1 = drc_shorts(base), drc_shorts(rep)
    held = [x for x in s1 if x in s0]
    if held:
        bad.append(f"short: {len(held)} short(s) on the board this plan is built on, still there with it -- fix "
                   f"them first, a short is never a base: {held[0][0]} {held[0][1][:160]}")
    accepted = {a["type"]: a["why"] for a in plan.get("accept", [])}
    taken = defaultdict(int)
    real = []
    for k in new:
        if k[0] in accepted and k[0] not in SHORT_TYPES:             # a short is never accepted
            taken[k[0]] += 1
        else:
            real.append(k)
    for k in real:
        print(f"  DRC {k[0]}: {k[1][:96]} {list(k[2])[:2]}")
    for t, n in sorted(taken.items()):
        print(f"  ACCEPTED {n} x {t}: {accepted[t]}")
    for t in accepted:
        if not taken.get(t):
            print(f"  ACCEPTED {t}: declared but none occurred -- delete it from the plan")
    for b in bad:
        print(f"  RULE {b}")
    new = real
    ok = not new and not bad
    VERDICT[0] = "CHECK PASS" if ok else f"CHECK FAIL ({len(new)} new DRC, {len(bad)} rule)"
    if not quiet:
        print(VERDICT[0])
    return 0 if ok else 1


def cmd_apply(a):
    B = RBoard(a.board)
    if P.locks(B.pcb):
        die(P.lock_msg(B.pcb), 3)
    stale_gate(a, B, "applied")
    sha_before = origin.sha_file(B.pcb)
    if cmd_check(a, quiet=False, gate=False) != 0:
        die("plan does not pass check; nothing applied", 1)
    plan = json.loads(Path(a.plan).read_text())
    group = group_of(a.plan, plan)
    man = manifest_path(a.board, group)
    if man.exists() and not a.force:
        die(f"{group} is already applied ({man}); rip it first, or --force", 3)
    before = open_conn(B.pcb)
    backup = B.pcb.with_suffix(f".kicad_pcb.{group}-bak")
    if man.exists():
        # --force REPLACES the group: laying the plan on top of its own copper
        # doubles every segment, and DRC does not flag same-net duplicates.
        old = json.loads(man.read_text())
        gone = set(old.get("tracks", []) + old.get("vias", []) + old.get("zones", []) + old.get("polys", []))
        backup = B.pcb.with_suffix(f".kicad_pcb.{group}-force-bak")
        n = 0
        for item in list(B.b.GetTracks()) + list(B.b.Zones()) + list(B.b.GetDrawings()):
            if str(item.m_Uuid.AsString()) in gone:
                B.b.RemoveNative(item)
                n += 1
        print(f"--force: removed the {n} items of the previous {group} first")
    shutil.copy2(B.pcb, backup)
    made = B.write_plan(plan)
    removed = made.pop("removed")
    retyped = [str(v.m_Uuid.AsString()) for v in made.pop("retyped")]
    want_nfp = set(retyped) | {str(v.m_Uuid.AsString()) for v, q in zip(made["vias"], plan.get("vias", [])) if q.get("nfp")}
    uuids = {k: [str(i.m_Uuid.AsString()) for i in v] for k, v in made.items()}
    moved = B.save()
    if moved:
        shutil.copy2(backup, B.pcb)
        die("copper changed net when saved; board restored:\n  " + "\n  ".join(moved), 4)
    # read back: every uuid must be on the saved board
    C = RBoard(a.board)
    have = {str(i.m_Uuid.AsString()) for i in list(C.b.GetTracks()) + list(C.b.Zones()) + list(C.b.GetDrawings())}
    missing = [u for v in uuids.values() for u in v if u not in have]
    if missing:
        shutil.copy2(backup, B.pcb)
        die(f"read-back failed: {len(missing)} items are not on the saved board; restored", 4)
    # ... and every via this plan typed "remove unconnected layers" ("nfp": true, "nfpvias") has
    # it in the SAVED file; none of the plan's stands inside a named courtyard without it
    lost = [t for t in C.b.GetTracks() if t.Type() == C.pn.PCB_VIA_T
            and str(t.m_Uuid.AsString()) in want_nfp and not t.GetRemoveUnconnected()]
    nfp = nfp_rule(C)
    nfp_left = nfp_lacking(C, nfp) if nfp else []
    mine = set(uuids["vias"]) | set(retyped)
    nfp_mine = [v for v in nfp_left if v[4] in mine]
    if lost or nfp_mine:
        shutil.copy2(backup, B.pcb)
        die(f"read-back failed: {len(lost)} via(s) the plan types \"remove unconnected layers\" do not have it on the "
            f"saved board" + (f"; {nfp_text(nfp_mine)} of the plan's vias inside the courtyards keep their unconnected "
                              f"inner pads ({nfp['source']})" if nfp_mine else "") + "; restored", 4)
    man.parent.mkdir(exist_ok=True)
    rec = {"group": group, "why": plan.get("why", ""),
           "applied": time.strftime("%Y-%m-%d %H:%M"),
           "plan": str(Path(a.plan).resolve().relative_to(ROOT)
                       if str(Path(a.plan).resolve()).startswith(str(ROOT)) else Path(a.plan).name),
           "open_before": before, "open_after": None, "removed": removed, **uuids,
           # each removed item whole (item_record): `rip` lays them again from these
           "removed_items": B.removed_items}
    if retyped:
        # NOT this group's copper: `rip` leaves these vias (and their flag) where they are
        rec["retyped"] = {"nfpvias": retyped}
    # The manifest FIRST: copper without one cannot be ripped, and the DRC
    # below can fail for reasons that have nothing to do with the copper.
    man.write_text(json.dumps(rec, indent=1) + "\n")
    # ... and the step: a plan routed on the board as it was is still accounted for (origin.trail)
    origin.step(a.board, "apply", group, sha_before, origin.sha_file(B.pcb), plan=rec["plan"])
    after_rep = drc_report(B.pcb)
    rec["open_after"] = open_conn(B.pcb)
    man.write_text(json.dumps(rec, indent=1) + "\n")
    print(f"applied {group}: {len(uuids['tracks'])} segments, {len(uuids['vias'])} vias, "
          f"{len(uuids['zones'])} zones, {len(uuids['polys'])} polygons (read back and matched)"
          + (f"; removed {removed['rips']} segments, {removed['ripvias']} vias, {removed['polyrips']} polygons"
             if any(removed.values()) else "")
          + (f"; {len(retyped)} vias typed \"remove unconnected layers\" in place (read back)" if retyped else ""))
    if nfp:
        print(f"nfp read-back: {len(want_nfp)} via(s) of this plan carry \"remove unconnected layers\" on the saved board; "
              + (f"NOT this plan's, still without it inside the courtyards -- {nfp_text(nfp_left)} -- `audit` fails on them"
                 if nfp_left else f"no via inside the courtyards of {', '.join(nfp['refs'])} is without it")
              + f" ({nfp['source']})")
    print(f"open connections {before} -> {rec['open_after']} (KiCad's connectivity)")
    print(f"manifest {man.relative_to(a.board)}; backup {backup.name}")
    return 0


def cmd_rip(a):
    B = RBoard(a.board)
    if P.locks(B.pcb):
        die(P.lock_msg(B.pcb), 3)
    man = manifest_path(a.board, a.plan)
    if not man.exists():
        die(f"no manifest for {a.plan} ({man})")
    j = json.loads(man.read_text())
    want = set(j["tracks"] + j["vias"] + j.get("zones", []) + j.get("polys", []))
    rm = j.get("removed") or {}
    recs = j.get("removed_items")
    if any(rm.values()) and recs is None:
        print(f"note: {a.plan} also REMOVED {rm.get('rips', 0)} segments, {rm.get('ripvias', 0)} vias and "
              f"{rm.get('polyrips', 0)} polygons when it was applied, and its manifest has no record of them "
              f"(written before apply recorded removed items): nothing restored -- the removed copper is in the "
              f"backup {B.pcb.name}.{a.plan}-bak")
    rt = (j.get("retyped") or {}).get("nfpvias") or []
    if rt:
        print(f"note: {a.plan} also typed {len(rt)} vias of other groups \"remove unconnected layers\" in place; rip "
              f"leaves them and their flag -- they are not this group's copper")
    shutil.copy2(B.pcb, B.pcb.with_suffix(f".kicad_pcb.{a.plan}-rip-bak"))
    sha_before = origin.sha_file(B.pcb)
    n = 0
    for item in list(B.b.GetTracks()) + list(B.b.Zones()) + list(B.b.GetDrawings()):
        if str(item.m_Uuid.AsString()) in want:
            B.b.RemoveNative(item)
            n += 1
    # ... and what it REMOVED, laid again from the manifest's records (KiCad's own s-expression)
    restored, rnotes, _keep = restore_items(B, recs or [])
    if any(not z.GetIsRuleArea() for z in B.b.Zones()):
        B.fill_zones()                             # the pours close over what was removed
    moved = B.save()
    if moved:
        print("note: copper changed net when saved (it was already wrong before this rip, or a restored item "
              "now touches another net's copper -- run route.py audit):\n  " + "\n  ".join(moved))
    if restored:
        C = RBoard(a.board)
        have = {str(i.m_Uuid.AsString()) for i in list(C.b.GetTracks()) + list(C.b.GetDrawings())}
        lost = [u for u in restored if u not in have]
        if lost:
            rnotes.append(f"read-back: {len(lost)} restored item(s) are not on the saved board")
            restored = [u for u in restored if u in have]
    origin.step(a.board, "rip", a.plan, sha_before, origin.sha_file(B.pcb))
    if recs is not None:
        j["restored"] = restored
        man.write_text(json.dumps(j, indent=1) + "\n")
    man.rename(man.with_suffix(".json.ripped"))
    print(f"ripped {n} of {len(want)} items from {a.plan}; manifest renamed to .ripped")
    if recs is not None:
        print(f"restored {len(restored)} of {len(recs)} removed items (read back)"
              + "".join(f"\n   not restored: {t}" for t in rnotes))
    # the plan file the group was applied from is kept beside it: the next netgroup run writes over
    # its path, and a rip that is taken back (the board restored from the -rip-bak) needs that file
    pf = j.get("plan")
    if pf:
        pf = next((c for c in (Path(pf), B.pcb.parent.parent / pf, B.pcb.parent / pf) if c.exists()), None)
        if pf is not None:
            keep = pf.with_name(pf.stem + ".ripped.json")
            shutil.copy2(pf, keep)
            print(f"   its plan kept as {keep.name}")
    return 0


def cmd_render(a):
    B = RBoard(a.board)
    out = Path(a.out or (Path(a.board) / "routing" / "renders"))
    out.mkdir(parents=True, exist_ok=True)
    o = B.outline
    views = [("top", "F.Cu,F.SilkS,Edge.Cuts", o),
             ("bottom", "B.Cu,B.SilkS,Edge.Cuts", o)]
    inner = [n for n in B.copper_layers() if n not in ("F.Cu", "B.Cu")]
    if inner:
        views.append(("inner", ",".join(inner + ["Edge.Cuts"]), o))
    made = []
    for name, layers, box in views:
        pdf = out / f"{name}.pdf"
        r = subprocess.run(["kicad-cli", "pcb", "export", "pdf", "--layers", layers,
                            "--mode-single", "-o", str(pdf), str(B.pcb)],
                           capture_output=True, text=True)
        if not pdf.exists():
            print(f"  render {name} failed: {r.stderr.strip()[-160:]}")
            continue
        png = out / f"{name}.png"
        _raster(pdf, png, box, a.dpi_scale)
        made.append(png)
    for m in made:
        print(f"  {m}")
    if not [m for m in made if m.exists()]:
        print("render: no PNG was written (see above)")
        return 1
    return 0


def _raster(pdf, png, box, scale):
    """Cropped to the ink (tools/place/pdfcrop.py, shared with `place.py render`)."""
    import pdfcrop
    pdfcrop.raster(pdf, png, scale)


def copper_gates(B, S):
    """The guide's copper rules on a plan: (notes, failures).  B is the board
    as it is, S the scratch copy with the plan laid.  A plan may not add a
    copper-shape site, and may not add a live via-link site or raise the count."""
    notes, bad = [], []
    G = B.gates
    if not (G.get("shape") or G.get("via_link")):
        return notes, bad
    import common as CC
    import shape as SHAPE
    import vialink as VL
    CC.settings(B.dir, B.dir)
    CC.G = G
    fields = guide.field_boxes(B.b, G, B.pn)
    if G.get("shape"):
        # shape.py: OPEN must stay under half the thinnest track, or the opening eats the track and
        # every free end of it reads as a "nub" (a 0.1016 inner-layer track against the 0.055 default)
        thin = min((B.mm(t.GetWidth()) for t in S.b.GetTracks() if t.Type() != B.pn.PCB_VIA_T), default=0.2)
        open_ = min(0.055, thin / 2 - 0.005)
        # shape.py runs its nub / notch morphology only where a net has a track on the layer.  The plan's FIRST track
        # of a net on a layer would bring every slot already there (two of its vias, a pad and its unlinked via) into
        # the count as "new", however far the track is: each board is also judged where only the other has tracks
        tracked = lambda R: {(t.GetNetname(), t.GetLayerName()) for t in R.b.GetTracks()
                             if t.Type() == R.pn.PCB_TRACE_T and t.GetStart() != t.GetEnd()}
        k0, k1 = tracked(B), tracked(S)
        s0 = SHAPE.audit(B.b, B.pn, FIELDS=fields, OPEN=open_, TRACKLESS=k1 - k0)
        s1 = SHAPE.audit(S.b, S.pn, FIELDS=fields, OPEN=open_, TRACKLESS=k0 - k1)
        near = lambda x, L: any(t["kind"] == x["kind"] and t["net"] == x["net"] and t["layer"] == x["layer"]
                                and abs(t["at"][0] - x["at"][0]) <= 0.3 and abs(t["at"][1] - x["at"][1]) <= 0.3 for t in L)
        new = [x for x in s1 if not near(x, s0)]
        gone = [x for x in s0 if not near(x, s1)]
        hid = [x for x in s0 if x.get("trackless") and near(x, s1)]
        notes.append(f"shape: {len(s0)} sites before, {len(s1)} with this plan ({len(new)} new, {len(gone)} gone) "
                     f"({G['shape']['source']})")
        for x in hid:
            notes.append(f"shape: on the board already, not this plan's: {x['kind']} on {x['net']} {x['layer']} at {x['at']} size "
                         f"{x['size']} -- no audit lists it while the net has no track on that layer; this plan lays the first, "
                         f"so `audit` lists it once the plan is applied (shape.py --trackless shows it today)")
        bad += [f"shape: new {x['kind']} on {x['net']} {x['layer']} at {x['at']} size {x['size']}" for x in new]
    if G.get("via_link"):
        a0, l0, _ = VL.run(B.b, G, B.dir)
        a1, l1, _ = VL.run(S.b, G, B.dir)
        # a declared link is lifted by vialink whatever its shape: judge it on the shape it was granted
        d0, d1 = declared_bent_faults(B, VL, a0), declared_bent_faults(S, VL, a1)
        dnew = {k: f for k, f in d1.items() if k not in d0}
        notes.append(f"vialink declared: {sum(1 for x in a1 or [] if 'declared' in x and x['kind'] == 'via-angle')} "
                     f"declared bent link(s) with this plan, {len(d0)} not the once-bent link before, {len(d1)} with it "
                     f"({len(dnew)} new)")
        bad += [f"vialink: declared {k[0]} via [{k[1]}, {k[2]}] pad {k[3]}: {f} -- a declared link is the once-bent "
                f"link only: two pieces, one axial and one at 45 degrees, pad centre to via centre "
                f"({G['via_link']['source']}; 10_layout #48 (3))" for k, f in sorted(dnew.items())]
        key = lambda x: (x["kind"], x["net"], round(x["via"][0], 2), round(x["via"][1], 2))
        k0 = {key(x) for x in l0}
        new = [x for x in l1 if key(x) not in k0]
        notes.append(f"vialink: {len(l0)} live sites before, {len(l1)} with this plan ({len(new)} new) "
                     f"({G['via_link']['source']})")
        bad += [f"vialink: new {x['kind']} on {x['net']} via {x['via']} pad {x['pad']}" for x in new]
    return notes, bad


def bent_link_fault(R, VL, segs, pads, site):
    """None when a declared link is the once-bent link 10_layout #48 (3) grants -- two pieces, one axial
    and one at 45 degrees, in either order, the pad's piece on a line through the pad's centre, the
    via's piece ending in the via's centre (the walk keeps pad centre to via centre within LINK_MAX
    straight) -- else what is wrong with it, as text."""
    v = next((t for t in R.b.GetTracks() if t.Type() == R.pn.PCB_VIA_T and t.m_Uuid.AsString() == site["via_uuid"]), None)
    if v is None:
        return "its via is not on the board"
    lid = R.b.GetLayerID(site["layer"])
    vp = (v.GetPosition().x, v.GetPosition().y)
    links = [L for L in VL.links_of(R.b, v, lid, segs, pads) if L[0] == site["pad"]]
    if not links:
        return "no link found to re-walk"
    _n, pad, chain, via_end = links[0]
    pieces = chain.pieces or []
    angs = []
    for c in pieces:
        dx, dy = c.GetEnd().x - c.GetStart().x, c.GetEnd().y - c.GetStart().y
        angs.append(math.degrees(math.atan2(abs(dy), abs(dx))))
    axial = lambda x: abs(x) < 0.5 or abs(x - 90) < 0.5
    if len(pieces) != 2:
        return f"{len(pieces)} pieces (angles {', '.join(f'{x:.0f}' for x in angs)})"
    if sorted(axial(x) for x in angs) != [False, True] or not any(abs(x - 45) < 0.5 for x in angs):
        return f"pieces at {angs[0]:.1f} and {angs[1]:.1f} degrees, not one axial and one at 45"
    C, _ = VL.pad_frame(pad, lid)
    last = pieces[-1]
    A_, B_ = (last.GetStart().x, last.GetStart().y), (last.GetEnd().x, last.GetEnd().y)
    L_ = math.hypot(B_[0] - A_[0], B_[1] - A_[1])
    off = abs((B_[0] - A_[0]) * (C[1] - A_[1]) - (B_[1] - A_[1]) * (C[0] - A_[0])) / L_ if L_ else 0
    if off >= 10000:
        return f"the pad's piece is {off / 1e6:.3f} mm off the pad's centre"
    dv = math.hypot(via_end[0] - vp[0], via_end[1] - vp[1])
    if dv >= 5000:
        return f"the via's piece ends {dv / 1e6:.3f} mm off the via's centre"
    return None


def declared_bent_faults(R, VL, sites):
    """{(net, via x, via y, pad): fault} for every declared multi-piece link (via-angle) on board R that is
    not the once-bent link.  vialink.live() lifts a declared site whatever its shape; the declaration
    grants the bend, not any route (board1 R_LSJ joint1: BOOT_MODE1 R6.1, three pieces, passed)."""
    todo = [x for x in sites or [] if "declared" in x and x["kind"] == "via-angle"]
    if not todo:
        return {}
    segs, pads = VL.tables(R.b)
    out = {}
    for x in todo:
        f = bent_link_fault(R, VL, segs, pads, x)
        if f:
            out[(x["net"], round(x["via"][0], 2), round(x["via"][1], 2), x["pad"])] = f
    return out


def cmd_rules(a):
    """What the guide's table switches on, each with its source."""
    B = RBoard(a.board)
    import maze
    print(f"  router core: {maze.CORE}")
    p = Path(a.board) / guide.FILE
    if not p.exists() and guide.handoff_rows(a.board) is None:
        print(f"no {guide.FILE} in {Path(a.board).name}/ and no handoff/rules.json: `check` runs KiCad's DRC only")
        return 0
    print("\n".join(guide.describe(B.gates)))
    lo, src = edge_min(B)
    print(f"  copper-to-edge used by `edge`: {lo} mm ({src})")
    nfp = nfp_rule(B)
    print(f"  non-functional pads: every via inside the courtyards of {', '.join(nfp['refs'])} carries \"remove unconnected "
          f"layers\" ({NFP_SPEC} \"nfp_vias\": {nfp['source']})" if nfp else
          f"  non-functional pads: not run -- {NFP_SPEC} has no \"nfp_vias\"")
    return 0


def findings_failing(B, rows):
    """{finding id: (rule, its first site)} for each review finding (guide.findings_rows) that fails on
    RBoard B as it is in memory -- a plan's scratch board too (the pour rules refill its zones)."""
    geo, classes_of, full_width = CK.for_board(B)
    out = {}
    for fid, rule, val, src in rows:
        G = {}
        CK.parse(rule, val, {"source": src or fid}, G)
        (_name, _key, _rule, sites), = CK.run(G, geo, classes_of, full_width)
        if sites:
            out[fid] = (rule, sites[0])
    return out


def cmd_findings(a):
    """`audit --findings`: every check a review finding carries (handoff/findings.json), on the
    board as it is.  Closed findings are run too -- that is the point: the one that comes back
    fails here, in seconds, and not in the next review."""
    rows = guide.findings_rows(P.board_dir_arg(a.board))
    if rows is None:
        print(f"FINDINGS PASS: no {guide.FINDINGS_JSON} -- no review finding carries a check yet")
        return 0
    guide.validate_findings([(fid, rule, val) for fid, rule, val, _src in rows])
    B = RBoard(a.board)
    geo, classes_of, full_width = CK.for_board(B)
    bad = []
    for fid, rule, val, src in rows:
        G = {}
        CK.parse(rule, val, {"source": src or fid}, G)
        (_name, _key, _rule, sites), = CK.run(G, geo, classes_of, full_width)
        print(f"  {fid:9s} {'PASS' if not sites else 'FAIL'}  {rule} | {val}" + (f"  ({src})" if src else ""))
        for s_ in sites[:6]:
            print(f"  {'':9s}       {s_}")
        if len(sites) > 6:
            print(f"  {'':9s}       ... {len(sites) - 6} more")
        if sites:
            bad.append(fid)
    print(f"FINDINGS PASS: {len(rows)} finding check(s) hold" if not bad else
          f"FINDINGS FAIL: {len(bad)} of {len(rows)} finding(s) are open on this board again ({', '.join(bad)}) -- "
          "fix them before the review is asked for")
    return 1 if bad else 0


def cmd_audit(a):
    """Every rule of the guide on the board as it is: one line per gate."""
    if a.findings:
        return cmd_findings(a)
    B = RBoard(a.board)
    G = B.gates
    rows = []

    def gate(name, ok, detail):
        rows.append((name, ok, detail))
        print(f"  {name:13s} {'PASS' if ok else 'FAIL'}  {detail}")

    # place.py drc's summary, in-process: the board is loaded once, the report comes from the cache
    # when this board state was checked before (drccache)
    if not B.pcb.with_suffix(".kicad_sch").exists():
        lines, rc = [f"{B.pcb.with_suffix('.kicad_sch').name} is not beside the board: the parity test "
                     "cannot run, and a run without it reads exactly like a pass"], 4
    else:
        d_rep = drccache.report(B.pcb)
        lines, rc = P.drc_summary(B, *d_rep)
    viol = next((ln for ln in lines if ln.startswith("violations:")), "violations: ?")
    unc = next((ln for ln in lines if ln.startswith("unconnected:")), "unconnected: ?")
    par = next((ln for ln in lines if ln.startswith("schematic parity:")), "")
    gate("drc", rc == 0 and viol.strip().startswith("violations: none") and unc.strip() == "unconnected: 0",
         f"{viol}; {unc}; {par}" if rc != 4 else lines[-1])
    if rc != 4 and isinstance(d_rep[0], dict):
        sh = drc_shorts(d_rep[0])
        gate("shorts", not sh, f"{len(sh)} DRC violation(s) joining two nets"
             + (": " + "; ".join(f"{t} {i[:120]}" for t, i in sh[:3]) if sh else " (a gate of its own: `drc` fails "
                "while the board is half routed)"))
    if G.get("via_clear"):
        vc = via_clear_sites(B)
        gate("via clear", not vc, f"{len(vc)} via(s) under the minimum" + (
            ": " + ", ".join(f"{short(net)} ({at[0]:.2f}, {at[1]:.2f}) {d:.3f} mm from {short(n)}"
                             for _r, net, at, n, d in vc[:6]) if vc else "")
             + " (" + "; ".join(r["source"] for r in G["via_clear"]) + ")")
    checked, viol_a = angle_gate(B.b, B.pn)
    if "angles" in G:
        gate("angles", not viol_a, f"{checked} joints, {len(viol_a)} not at 0/45 ({G['angles']['source']})")
    else:
        print(f"  {'angles':13s} ----  not in the guide ({len(viol_a)} joints not at 0/45, for information)")
    lo, src = edge_min(B)
    edges = B.edge_segs()
    n_edge = 0
    for t in B.b.GetTracks():
        if t.Type() == B.pn.PCB_VIA_T:
            c = edge_clearance(edges, (B.pn.ToMM(t.GetPosition().x), B.pn.ToMM(t.GetPosition().y)), None, B.pn.ToMM(t.GetWidth(B.pn.F_Cu)) / 2)
        else:
            c = edge_clearance(edges, (B.pn.ToMM(t.GetStart().x), B.pn.ToMM(t.GetStart().y)),
                               (B.pn.ToMM(t.GetEnd().x), B.pn.ToMM(t.GetEnd().y)), B.pn.ToMM(t.GetWidth()) / 2)
        if c < lo - 1e-6:
            n_edge += 1
    gate("edge", n_edge == 0, f"{n_edge} item(s) under {lo} mm ({src})")
    if G.get("shape") or G.get("via_link") or G.get("ground_beside"):
        import common as CC
        CC.settings(B.dir, B.dir); CC.G = G
        fields = guide.field_boxes(B.b, G, B.pn)
    if G.get("shape"):
        import shape as SHAPE
        thin = min((B.mm(t.GetWidth()) for t in B.b.GetTracks() if t.Type() != B.pn.PCB_VIA_T), default=0.2)
        sites = SHAPE.audit(B.b, B.pn, FIELDS=fields, OPEN=min(0.055, thin / 2 - 0.005))   # under half the thinnest track
        out = Path(a.board) / "routing" / "shape_sites.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(sites, indent=1))
        kinds = defaultdict(int)
        for x in sites:
            kinds[x["kind"]] += 1
        gate("shape", not sites, f"{len(sites)} site(s)" + (": " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) if sites else "")
             + f" -> {out.relative_to(a.board)} ({G['shape']['source']})")
    if G.get("via_link"):
        import vialink as VL
        sites, lv, st = VL.run(B.b, G, B.dir)
        out = Path(a.board) / "routing" / "vialink_sites.json"
        out.write_text(json.dumps(sites, indent=1))
        kinds = defaultdict(int)
        for x in lv:
            kinds[x["kind"]] += 1
        ndecl = sum(1 for x in sites if "declared" in x)
        gate("vialink", not lv, f"{len(lv)} live site(s)" + (": " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) if lv else "")
             + f", {ndecl} declared; {st['nvia']} vias judged -> {out.relative_to(a.board)} ({G['via_link']['source']})")
    if G.get("ground_beside"):
        import fastside as FS
        rule = G["ground_beside"]
        fast, fill = FS.load(B.pcb, B.pn, G)
        t = FS.tally(fast, fill, rule["within"], B.pn)
        bare = sum(v[2] for v in t.values()); one = sum(v[1] for v in t.values()); two = sum(v[0] for v in t.values())
        gate("ground beside", bare < 0.05, f"{rule['class']} mm with {rule['net']} on 2/1/0 sides: {two:.1f} / {one:.1f} / {bare:.1f} "
             f"({rule['source']})")
    if any(G.get(k) for k in CK.KEYS.values()):
        # the rules a review found broken once (checks.py): measured here, every audit
        for name, key, rule, sites in CK.run(G, *CK.for_board(B)):
            gate(name, not sites, f"{CK.label(key, rule)}: " + (f"{len(sites)} site(s): " + "; ".join(sites[:4])
                                                                 + (" ..." if len(sites) > 4 else "") if sites else "holds")
                 + f" ({rule['source']})")
    ac, ac_info = AC.run(B)
    if ac_info.get("names"):
        gate("area clear", not ac, f"{len(ac)} breach(es) of the class clearance past {', '.join(ac_info['names'])}"
             + (": " + "; ".join(AC.text(r) for r in ac[:4]) + (" ..." if len(ac) > 4 else "") if ac else "")
             + " -- a segment that touches a relaxed area is held to its number past the edge too (areaclear.py)")
    else:
        print(f"  {'area clear':13s} ----  not run: the .kicad_dru relaxes clearance over no rule area on this board")
    nfp = nfp_rule(B)
    if nfp:
        lack = nfp_lacking(B, nfp)
        inside = sum(1 for t in B.b.GetTracks() if t.Type() == B.pn.PCB_VIA_T
                     and any(q.Contains(t.GetPosition()) for _r, polys in nfp["areas"] for q in polys))
        gate("nfp", not lack, (f"{nfp_text(lack)} of the {inside} via(s) inside the courtyards of {', '.join(nfp['refs'])} keep "
                               f"their unconnected inner pads" if lack else
                               f"{inside} via(s) inside the courtyards of {', '.join(nfp['refs'])}, each drops its unconnected "
                               f"inner pads") + f" ({nfp['source']})")
    else:
        print(f"  {'nfp':13s} ----  not run: {NFP_SPEC} has no \"nfp_vias\" (the vias that drop their unconnected inner pads)")
    lanes = exitlane_spec(B)
    if lanes:
        for e in lanes:
            try:
                r = EL.judge_entry(B, e)
            except EL.Usage as ex:
                gate("exitlane", False, f"{e['ref']}: {ex}")
                continue
            g, gb = r["gate"], r["gate_balls"][r["gate"]]
            gate("exitlane", r["ok"], (f"{e['ref']}: {len(r['gate_items'][g])} item(s) block {len(gb)} ball(s) "
                                       f"({', '.join(gb[:6])}{' ...' if len(gb) > 6 else ''})" if gb else
                                       f"{e['ref']}: every unrouted ring-1/2 signal ball has its exit lane "
                                       f"({len(r['ring1'])}+{len(r['ring2'])} judged, {len(r['routed'])} routed)")
                 + f" (--gate {g}" + (f"; {e['why']})" if e.get("why") else ")"))
    else:
        print(f"  {'exitlane':13s} ----  not run: {EL.SPEC} has no \"exit_lanes\" (a BGA's unrouted top-layer escape lanes)")
    pours = [z for z in B.b.Zones() if not z.GetIsRuleArea() and z.GetNetCode()]
    if pours:
        # pour.py's report, in-process on the board already loaded: no second interpreter, pcbnew
        # import or board load.  It refills the zones in memory, which is why it is the LAST gate
        # pour.py's report as data: one entry per NET on LAYER (its zones there are one copper set)
        pr = pour_report(B, a.board)
        isl = pr["pours"]
        unt = [k for k, v in isl.items() if v["untied"]]
        gate("pours", not unt, f"{len(isl)} pour(s)" + (f"; {len(unt)} with untied islands -- every island must "
                                                        f"hold a via or a through-hole pin of its net (pour.py)"
                                                        if unt else ", every island tied"))
        cut = pr["cutoff"]
        gate("pournet", not cut, (f"{len(cut)} of {pr['judged']} pour island(s) holding a pad or via cut off from "
                                  f"their net (KiCad's connectivity): " + "; ".join(
                                      f"{c['pour']} {c['area']:.2f} mm2 at ({c['at'][0]:.1f}, {c['at'][1]:.1f}) "
                                      f"{', '.join((c['items'] + c['beyond'])[:4])}" for c in cut[:4])
                                  + (" ..." if len(cut) > 4 else "")) if cut else
             f"every one of {pr['judged']} pour island(s) holding a pad or via joins its net (KiCad's connectivity)")
    bad = [n for n, ok, _ in rows if not ok]
    print("AUDIT " + ("PASS" if not bad else f"FAIL ({', '.join(bad)})"))
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["status", "check", "apply", "rip", "render", "angles", "edge", "audit", "rules",
                                        "budget", "wall"])
    ap.add_argument("plan", nargs="?", help="check/apply: plan JSON; rip/render/wall: group name; budget: nothing "
                    "(every group), a group, or a spec / plan file (the tier it would get)")
    ap.add_argument("--blocks", help="wall: what is in the way -- the parts, vias, nets, with the numbers")
    ap.add_argument("--change", action="append", default=[], metavar="'KIND: TEXT'",
                    help="wall: a change that would unblock the group, KIND one of placement, rule, swap, layer "
                         "(repeat; listed in that order, the order of their cost)")
    ap.add_argument("--blocking", action="store_true", help="wall: nothing else on the board can go on without it")
    ap.add_argument("--worker", metavar="TASK", help="budget GROUP: log a worker sent out for the group and print "
                    "the lines its brief needs (refused when the group is spent)")
    ap.add_argument("--before", metavar="'N: WHAT'", help="budget SPEC|PLAN: enter N rounds the group was given "
                    "before the ledger existed (what they were, how they ended); it only ever adds")
    ap.add_argument("--board", help="boardN, the folder name or a path (default: the folder you "
                    "are in, else this session's board)")
    ap.add_argument("--nets", action="store_true", help="status: list every net with its class")
    ap.add_argument("--force", action="store_true", help="apply: re-apply a group that has a manifest")
    ap.add_argument("--accept-stale", default="", metavar="WHAT",
                    help="check/apply: take a plan its origin record says is stale -- spec, board, plan, "
                         "retired (comma separated) or all; each is named in the refusal")
    ap.add_argument("--findings", action="store_true",
                    help="audit: run only the checks the review findings carry (handoff/findings.json)")
    ap.add_argument("--out", help="render: output directory (default <board>/routing/renders)")
    ap.add_argument("--dpi-scale", type=float, default=6.0, help="render: PyMuPDF matrix scale")
    a = ap.parse_args()
    a.board = P.board_dir_arg(a.board)
    if a.command in ("check", "apply") and not a.plan:
        die(f"{a.command} needs a plan file")
    if a.command in ("check", "apply"):
        a.plan = str(boardsel.in_board(a.board, a.plan))     # as typed, else inside the board folder
        if not Path(a.plan).exists():
            die(f"no such plan: {a.plan}")
    if a.command == "rip" and not a.plan:
        die("rip needs a group name")
    if a.command == "budget":                                # the effort budget (budget.py's docstring is the manual)
        f = a.plan and boardsel.in_board(a.board, a.plan)
        sys.exit(budget.cmd_budget(a.board, str(f) if f and Path(f).is_file() else a.plan, a.worker, a.before))
    if a.command == "wall":
        if not a.plan:
            die("wall needs a group: `route.py budget` lists them")
        sys.exit(budget.cmd_wall(a.board, a.plan, a.blocks, a.change, a.blocking))
    tok = None
    if a.command == "check":                                 # counted against the plan's group; refused when it is spent
        name_, nets_, matched_ = budget.plan_nets(a.plan)
        tok = budget.gate(a.board, name_, nets_, kind="check", matched=matched_, label=Path(a.plan).name)
    try:
        rc = {"status": cmd_status, "check": cmd_check, "apply": cmd_apply,
              "rip": cmd_rip, "render": cmd_render, "angles": cmd_angles,
              "edge": cmd_edge, "audit": cmd_audit, "rules": cmd_rules}[a.command](a)
        if tok:                                              # at its verdict only: a usage error is not a check
            tok.end(VERDICT[0] or ("CHECK PASS" if rc == 0 else "CHECK FAIL"), ok=rc == 0)
        if a.command == "apply" and rc == 0:
            budget.applied(a.board, a.plan)
        if a.command == "rip" and rc == 0:
            budget.ripped(a.board, a.plan)
    except SystemExit as ex:
        if tok and ex.code == 5:                             # the stale gate: nothing was checked (budget.py, Token.void)
            tok.void("STALE PLAN (exit 5): nothing was checked")
        raise
    finally:
        # every exit path, die() included: a kicad-cli DRC started in the background and not waited
        # for is ended and its ~<board>.kicad_pro.lck removed (drccache.abort_all); an orphan was
        # killed on its closed stdout and left the lock, and the next apply refused (board1, 2026-11-22)
        drccache.abort_all()
    sys.exit(rc)


if __name__ == "__main__":
    main()
