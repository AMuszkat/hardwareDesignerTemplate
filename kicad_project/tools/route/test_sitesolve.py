#!/usr/bin/env python3
"""Tests for sitesolve.py -- the exact via-site count (gen: pcbnew, solve: CP-SAT, table: both, parallel).

    tools/kpy tools/route/test_sitesolve.py                    the synthetic board, anywhere
    tools/kpy tools/route/test_sitesolve.py --board-test [--copy DIR] [--spec SPEC] [--r10c DIR] [--out DIR]
                                                               + board1's identity (skipped without the copy)

THE SYNTHETIC BOARD (built in a temporary folder OUTSIDE kicad_project/, class clearance 0.1, via 0.4/0.2,
track 0.1): six nets S0..S5 on SMD pads 0.3 mm apart in a row at y 12.0, each allowed ONE site, straight
north at y 10.0 (so a net's via stands 0.3 from its neighbour's link: 0.3 - 0.2 - 0.05 < 0.1, adjacent
nets exclude each other).  Fixed copper: a via of net Q at (9.4, 10.0) kills S0; another at
(10.0, 9.55) kills S1 (c-c 0.45 < 0.5) and spares S2 (c-c 0.541); a net-tied polygon of net P over
x 11.0-13.0 kills S4 (edge 0.1 away) and S5 (inside).  By hand:
    base                 S2, S3 live, adjacent         -> 1 of 6, OPTIMAL
    --pull P:0.6         P's west edge to x 11.6: S4, S5 live too; {S2, S4} -> 2 of 6, OPTIMAL
    --need 6             six nets, at most two slots   -> INFEASIBLE
    --need 2 (base)      one slot                      -> INFEASIBLE
All four through `table` (par.cmap, the table.tsv), then `run` on the same folder takes the cached
candidates.

THE SAME BOARD, KEYS AND OPTIONS (gen + solve direct), by hand:
    keys S2a, S2b of one net S2 (S2b's region the one point (10.3, 10.0)), S3   -> 2: S2a, S2b share a via
    pad_gap 1.0 | 0.5 (a site 0.725 from its own pad)                          -> none | one candidate
    S5 whose region is the one point (11.7, 11.5), 0.5 east and 0.5 north (diag45, max_lateral 0.6),
        --cost45 100                                                          -> still sited, one 45 piece
    options RQ1 (Q's via at (9.4, 10.0), cost 1), RQ2 (the other, cost 2), DROP5 (S5's key, 50):
        solve                -> S0 + S2|S3 sited, RQ1 and DROP5 on, S5 dropped, 3 met
        --forbid RQ,DROP     -> 1 sited, no option
    group G "one": GA, GB add a Q pad on S2's, S3's link (cost 0), --forbid RQ,DROP -> one of them on,
        the other's key sited

VIA TO PAD, OWN NET (via_pad): an option's via 0.100 from its own net's pad (pad_gap 0.1016) is dead, 0.150
live; centred in a capacitor's pad live, off centre over its edge dead, in an inductor's pad dead unless
"via_in_pad" names it; a same-net track onto the pad live.

THE GATES' OWN RULES (board1 R_LSJ r243: a count closed 133/133 whose plan failed route.py check, 84 DRC):
    link style straight45 (an axial run + a 45: two pieces)                   -> gen refuses it
    S5 from a stub 0.3 east of its pad, link north to (11.5, 11.5)            -> dropped by vialink (two pieces)
    S5 from a stub 0.2 north, link on north to (11.2, 11.5)                   -> kept (one straight piece)
    Board Setup copper-to-edge 0.5, placement.json hole_to_edge 0.85; S0 keys from abs ends at y 12.0,
        their via at y 11.0: x 0.6 (copper 0.4) dropped, x 0.9 (hole 0.8) dropped, x 1.0 kept
    S0 options near J1.1: BENT (via (9.2, 11.5), J1.1 -> (9.7, 11.5) -> via: two pieces) dead,
        vialink via-angle J1.1; STRAIGHT (via (9.7, 11.4), axial) and DIAG (one 45) live;
        EDGEP a pad 0.3 from the edge dead (edge copper pad), EDGEH a via at x 0.9 dead (edge hole
        via), EDGEOK at x 1.0 live, EDGES a track at x 0.3 dead (edge copper track)
    solve on a hand-made candidates file: A1 shut on the base board (preblocked, base_fail), B2 a
        ring-2 ball whose one lane the only site shuts: default -> OPTIMAL, A1 free, 0 sited (check
        agrees); before base_fail it was INFEASIBLE; --freeany -> 1 sited, B2 a lead ball, LEAD printed;
        --free B2 -> LEAD printed

THE BOARD TEST: board1 NORTHGAP r10c (gen10c.py + solve10c.py, hard-coded) against the same strip as a
spec (board1_module/tmpWork/SITESOLVE/build_ng_spec.py): the rows of r10c/rows10c.json named below must
come back with r10c's count and failing nets, and 8 of 8 INFEASIBLE (r10c STATE T6).  The copy must be
outside kicad_project/ (a copy inside a board folder IS that board to every tool).
The last line is `TEST_SITESOLVE PASS|FAIL: n failure(s)`; exit 0 pass, 1 fail, 2 cannot run.
"""
import gzip
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
KP = HERE.parent.parent
TOOL = HERE / "sitesolve.py"
KPY = HERE.parent / "kpy"
FAILS = []


def ok(cond, what):
    print(("ok    " if cond else "FAIL  ") + what, flush=True)
    if not cond:
        FAILS.append(what)


def opt(a, name, default=None):
    return a[a.index(name) + 1] if name in a else default


def sh(cmd):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def table_rows(out):
    """table.tsv -> {label: (sited/N, failing, status, solve file)}"""
    lines = (Path(out) / "table.tsv").read_text().splitlines()[1:]
    return {c[0]: (c[1], c[2], c[4], c[5]) for c in (ln.split("\t") for ln in lines)}


# ---------------------------------------------------------------------------------------- synthetic
SPEC = {
    "nets": {f"S{i}": {"pad": f"J1.{i + 1}"} for i in range(6)},
    "region": [9.0, 10.0, 13.0, 10.0], "grid": 0.1,
    "link": {"layer": "F.Cu", "style": "straight", "axis": "y", "max_lateral": 0.0},
    "box": [8.0, 8.0, 14.0, 13.0],
    "pulls": {"P": {"net": "P", "layer": "F.Cu", "verts": [10.9, 8.9, 11.1, 11.1], "dir": [1, 0]}},
}
ROWS = [{"label": "base", "gen": [], "solve": []},
        {"label": "pull P 0.6", "gen": ["--pull", "P:0.6"], "solve": []},
        {"label": "need 6", "gen": [], "solve": ["--need", "6"]},
        {"label": "need 2", "gen": [], "solve": ["--need", "2"]}]


def build(d, parts=False, poly=False):
    """parts: also C1 and L1, one 0.6 mm square pad of S0 each (C1.1 at (8.6, 12.6), L1.1 at (12.8, 12.6));
    poly: also a net-tied polygon of Q on B.Cu over x 2-19, y 1-6.5 (no vertex near the box) and a through
    via of S0 at (8.6, 11.6)"""
    import pcbnew as pn
    FM = pn.FromMM
    pcb = Path(d) / "synth.kicad_pcb"
    b = pn.NewBoard(str(pcb))
    F, E = b.GetLayerID("F.Cu"), b.GetLayerID("Edge.Cuts")
    nets = {}
    for n in [f"S{i}" for i in range(6)] + ["Q", "P"]:
        nets[n] = pn.NETINFO_ITEM(b, n)
        b.Add(nets[n])
    r = pn.PCB_SHAPE(b)
    r.SetShape(pn.SHAPE_T_RECT)
    r.SetStart(pn.VECTOR2I(FM(0), FM(0)))
    r.SetEnd(pn.VECTOR2I(FM(20), FM(20)))
    r.SetLayer(E)
    r.SetWidth(FM(0.1))
    b.Add(r)
    fp = pn.FOOTPRINT(b)
    fp.SetReference("J1")
    fp.SetPosition(pn.VECTOR2I(FM(10), FM(12)))
    b.Add(fp)
    rect = getattr(pn, "PAD_SHAPE_RECTANGLE", None) or pn.PAD_SHAPE_RECT
    for i in range(6):
        p = pn.PAD(fp)
        p.SetNumber(str(i + 1))
        p.SetAttribute(pn.PAD_ATTRIB_SMD)
        p.SetLayerSet(p.SMDMask())
        p.SetShape(pn.PADSTACK.ALL_LAYERS, rect)
        p.SetSize(pn.PADSTACK.ALL_LAYERS, pn.VECTOR2I(FM(0.15), FM(0.15)))
        fp.Add(p)
        p.SetPosition(pn.VECTOR2I(FM(9.7 + 0.3 * i), FM(12.0)))
        p.SetNet(nets[f"S{i}"])
    for x, y in ((9.4, 10.0), (10.0, 9.55)):
        v = pn.PCB_VIA(b)
        v.SetPosition(pn.VECTOR2I(FM(x), FM(y)))
        v.SetWidth(FM(0.4))
        v.SetDrill(FM(0.2))
        v.SetLayerPair(F, b.GetLayerID("B.Cu"))
        b.Add(v)
        v.SetNet(nets["Q"])
    for ref, x in (("C1", 8.6), ("L1", 12.8)) if parts else ():
        f2 = pn.FOOTPRINT(b)
        f2.SetReference(ref)
        f2.SetPosition(pn.VECTOR2I(FM(x), FM(12.6)))
        b.Add(f2)
        p = pn.PAD(f2)
        p.SetNumber("1")
        p.SetAttribute(pn.PAD_ATTRIB_SMD)
        p.SetLayerSet(p.SMDMask())
        p.SetShape(pn.PADSTACK.ALL_LAYERS, rect)
        p.SetSize(pn.PADSTACK.ALL_LAYERS, pn.VECTOR2I(FM(0.6), FM(0.6)))
        f2.Add(p)
        p.SetPosition(pn.VECTOR2I(FM(x), FM(12.6)))
        p.SetNet(nets["S0"])
    s = pn.PCB_SHAPE(b)
    s.SetShape(pn.SHAPE_T_POLY)
    s.SetFilled(True)
    s.SetWidth(0)
    s.SetLayer(F)
    s.SetPolyPoints([pn.VECTOR2I(FM(x), FM(y)) for x, y in ((11.0, 9.0), (13.0, 9.0), (13.0, 11.0), (11.0, 11.0))])
    b.Add(s)
    s.SetNetCode(nets["P"].GetNetCode())
    if poly:
        q = pn.PCB_SHAPE(b)
        q.SetShape(pn.SHAPE_T_POLY)
        q.SetFilled(True)
        q.SetWidth(0)
        q.SetLayer(b.GetLayerID("B.Cu"))
        q.SetPolyPoints([pn.VECTOR2I(FM(x), FM(y)) for x, y in ((2.0, 1.0), (19.0, 1.0), (19.0, 6.5), (2.0, 6.5))])
        b.Add(q)
        q.SetNetCode(nets["Q"].GetNetCode())
        v = pn.PCB_VIA(b)
        v.SetPosition(pn.VECTOR2I(FM(8.6), FM(11.6)))
        v.SetWidth(FM(0.4))
        v.SetDrill(FM(0.2))
        v.SetLayerPair(F, b.GetLayerID("B.Cu"))
        b.Add(v)
        v.SetNet(nets["S0"])
    pn.SaveBoard(str(pcb), b)
    # the project file, written after the board (rules and the one class the count reads)
    (Path(d) / "synth.kicad_pro").write_text(json.dumps({
        "board": {"design_settings": {"rules": {"min_clearance": 0.1, "min_hole_clearance": 0.1,
                                                "min_hole_to_hole": 0.25, "min_copper_edge_clearance": 0.5}}},
        "meta": {"filename": "synth.kicad_pro", "version": 1},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.1, "track_width": 0.1,
                                      "via_diameter": 0.4, "via_drill": 0.2}], "meta": {"version": 3}}}, indent=1))
    return pcb


def synthetic():
    print("== synthetic board", flush=True)
    with tempfile.TemporaryDirectory(prefix="sitesolve_") as t:
        d, out = Path(t) / "board", Path(t) / "out"
        d.mkdir()
        build(d)
        spec = Path(t) / "spec.json"
        spec.write_text(json.dumps(SPEC))
        rows = Path(t) / "rows.json"
        rows.write_text(json.dumps(ROWS))
        rc, txt = sh([sys.executable, TOOL, "table", "--board", d, spec, rows, "--out", out, "--jobs", "2"])
        if rc or not (out / "table.tsv").exists():
            print(txt)
            ok(False, f"table ran (rc {rc})")
            return
        T = table_rows(out)
        cf = sorted(out.glob("cands_*.json.gz"))
        ok(len(cf) == 2, f"two candidate sets for four rows (base, pulled): {len(cf)}")
        base = json.loads((out / T["base"][3]).read_text())
        ok(T["base"][2] == "OPTIMAL" and T["base"][0] == "1/6", f"base: 1 of 6, OPTIMAL -- {T['base'][0]} {T['base'][2]}")
        ok(set(base.get("nets") or {}) <= {"S2", "S3"}, f"base sites S2 or S3: {sorted(base.get('nets') or {})}")
        ok(T["pull P 0.6"][2] == "OPTIMAL" and T["pull P 0.6"][0] == "2/6",
           f"--pull P:0.6: 2 of 6, OPTIMAL -- {T['pull P 0.6'][0]} {T['pull P 0.6'][2]}")
        ok(T["need 6"][2] == "INFEASIBLE", f"--need 6 (N > slots): INFEASIBLE -- {T['need 6'][2]}")
        ok(T["need 2"][2] == "INFEASIBLE", f"--need 2 at base: INFEASIBLE -- {T['need 2'][2]}")
        import gzip
        for c in cf:
            D = json.load(gzip.open(c, "rt"))
            pulled = "--pull" in D["args"]
            nets = sorted({c["net"] for c in D["cands"]})
            exp = ["S2", "S3", "S4", "S5"] if pulled else ["S2", "S3"]
            ok(nets == exp and len(D["cands"]) == len(exp),
               f"{'pulled' if pulled else 'base'}: one site each for {exp} only (Q's vias, P's polygon kill the rest): {nets}")
            ok(D["rules"]["min_clearance"] == 0.1 and D["rules"]["link_width"] == 0.1 and D["rules"]["via"] == [0.4, 0.2],
               f"{c.name}: rules from the board (class clearance 0.1, track 0.1, via 0.4/0.2): {D['rules']}")
        rc, txt = sh([sys.executable, TOOL, "run", "--board", d, spec, "--out", out, "--pull", "P:0.6"])
        ok(rc == 0 and "candidates cached" in txt and "OPTIMAL sited 2/6" in txt,
           "run --pull P:0.6 on the table's folder: cached candidates, OPTIMAL 2/6")


# ---------------------------------------------------------------------------------------- keys and options
VPY = HERE.parent / ".venv/bin/python"


def gen_solve(d, t, spec, tag, sterms=()):
    sp, cf, so = Path(t) / f"spec_{tag}.json", Path(t) / f"c_{tag}.json.gz", Path(t) / f"s_{tag}.json"
    sp.write_text(json.dumps(spec))
    rc, txt = sh([sys.executable, TOOL, "gen", "--board", d, sp, cf])
    if rc:
        print(txt[-2000:])
        return None, None
    import gzip
    D = json.load(gzip.open(cf, "rt"))
    rc, txt = sh([VPY, TOOL, "solve", cf, so] + list(sterms))
    if rc or not so.exists():
        print(txt[-2000:])
        return D, None
    return D, json.loads(so.read_text())


def keys_options():
    print("== keys and options", flush=True)
    with tempfile.TemporaryDirectory(prefix="sitesolve_o_") as t:
        d = Path(t) / "board"
        d.mkdir()
        build(d)
        base = {k: v for k, v in SPEC.items() if k != "pulls"}
        # keys of one net, a per-key region, the shared via
        sp = dict(base, nets={"S2a": {"net": "S2", "pad": "J1.3"},
                              "S2b": {"net": "S2", "pad": "J1.3", "region": [10.3, 10.0, 10.3, 10.0]},
                              "S3": {"pad": "J1.4"}})
        D, R = gen_solve(d, t, sp, "keys")
        ok(R is not None and R["status"] == "OPTIMAL" and sorted(R["nets"]) == ["S2a", "S2b"]
           and R["nets"]["S2a"]["via"] == R["nets"]["S2b"]["via"],
           f"two keys of S2 share one via, S3 left: {R and sorted(R['nets'])}")
        ok(D is not None and D["keys"] == {"S2a": "S2", "S2b": "S2", "S3": "S3"}, f"keys name their net: {D and D['keys']}")
        # pad_gap: the via's copper to its own pad
        sp = dict(base, nets={"S2": {"pad": "J1.3", "region": [10.3, 11.0, 10.3, 11.0]}})
        D, R = gen_solve(d, t, dict(sp, pad_gap=1.0), "pgap")
        D2, R2 = gen_solve(d, t, dict(sp, pad_gap=0.5), "pgap2")
        ok(D is not None and not D["cands"] and D2 is not None and len(D2["cands"]) == 1,
           f"a site 0.725 from its own pad: pad_gap 1.0 kills it, 0.5 keeps it: {D and len(D['cands'])}, "
           f"{D2 and len(D2['cands'])}")
        # cost45: a 45-degree link costs length, never a site; diag45 draws it as ONE segment
        sp = dict(base, nets={"S5": {"pad": "J1.6", "region": [11.7, 11.5, 11.7, 11.5],
                                     "link": {"style": "diag45", "max_lateral": 0.6}}})
        D, R = gen_solve(d, t, sp, "c45", ["--cost45", "100"])
        ok(R is not None and R["sited"] == 1 and R["nets"]["S5"]["s45"] and len(R["nets"]["S5"]["link"]) == 2,
           f"per-key link diag45, the one site a 45 away, --cost45 100: sited, one 45 segment: {R and R.get('nets')}")
        # options: remove fixed copper at a cost, drop a key
        opts = {"RQ1": {"cost": 1, "remove": [{"kind": "via", "at": [9.4, 10.0]}]},
                "RQ2": {"cost": 2, "remove": [{"kind": "via", "at": [10.0, 9.55]}]},
                "DROP5": {"cost": 50, "drop": ["S5"]}}
        D, R = gen_solve(d, t, dict(base, options=opts), "opt")
        ok(D is not None and D["options"]["RQ1"]["removes"] == 1 and D["options"]["RQ2"]["removes"] == 1,
           f"each rip option matches its one via: {D and {k: v['removes'] for k, v in D['options'].items()}}")
        ok(R is not None and R["status"] == "OPTIMAL" and R["sited"] == 2 and "S0" in R["nets"]
           and sorted(R["options"]) == ["DROP5", "RQ1"] and R["dropped"] == ["S5"] and R["met"] == 3,
           f"options: S0 + one more sited, RQ1 + DROP5 on, S5 dropped, 3 met -- "
           f"{R and (R['status'], sorted(R['nets']), R.get('options'), R.get('dropped'), R.get('met'))}")
        D, R = gen_solve(d, t, dict(base, options=opts), "optf", ["--forbid", "RQ,DROP"])
        ok(R is not None and R["sited"] == 1 and not R["options"], f"--forbid RQ,DROP: 1 sited, no option -- "
           f"{R and (R['sited'], R.get('options'))}")
        # options that add copper, one of a group
        pad = lambda x: {"kind": "pad", "net": "Q", "layers": ["F.Cu"], "rect": [x - 0.05, 10.95, x + 0.05, 11.05]}
        gopts = dict(opts, GA={"cost": 0, "group": "G", "add": [pad(10.3)]},
                     GB={"cost": 0, "group": "G", "add": [pad(10.6)]})
        D, R = gen_solve(d, t, dict(base, options=gopts, option_groups={"G": "one"}), "grp", ["--forbid", "RQ,DROP"])
        on = sorted(set(R["options"]) & {"GA", "GB"}) if R else []
        ok(R is not None and R["sited"] == 1 and len(on) == 1
           and sorted(R["nets"]) == (["S3"] if on == ["GA"] else ["S2"]),
           f"group G one: one added pad, the other site taken -- {on} {R and sorted(R['nets'])}")
        ok(D is not None and any(c.get("needs") for c in D["cands"]), "a site under an added pad carries its need")
        # "excl": a clash the copper does not show (two parts' courtyards, pad gap, silk) named by the spec
        xopts = {"PA": {"cost": 0, "group": "P", "drop": ["S2"]}, "PA2": {"cost": 5, "group": "P", "drop": ["S2"]},
                 "PB": {"cost": 0, "group": "R", "drop": ["S3"]}}
        xg = {"P": "one", "R": "one"}
        D, R = gen_solve(d, t, dict(base, options=xopts, option_groups=xg), "xno")
        ok(R is not None and sorted(R["options"] or []) == ["PA", "PB"], f"no excl: the cheapest of each group -- {R and R['options']}")
        for tag, who in (("xa", ("PA", "PB")), ("xb", ("PB", "PA"))):      # named on either side, the same answer
            xo = {k: dict(v, **({"excl": [who[1]]} if k == who[0] else {})) for k, v in xopts.items()}
            D, R = gen_solve(d, t, dict(base, options=xo, option_groups=xg), tag)
            ok(R is not None and R["status"] == "OPTIMAL" and sorted(R["options"] or []) == ["PA2", "PB"],
               f"excl {who[0]} -> {who[1]}: the pair is never both on -- {R and (R['status'], R.get('options'))}")
        xo = dict(xopts, PA=dict(xopts["PA"], excl=["NOPE"]))
        sp = Path(t) / "spec_xbad.json"
        sp.write_text(json.dumps(dict(base, options=xo, option_groups=xg)))
        rc, txt = sh([sys.executable, TOOL, "gen", "--board", d, sp, Path(t) / "c_xbad.json.gz"])
        ok(rc != 0 and "NOPE" in txt, f"excl naming no option is refused (exit {rc})")


# ---------------------------------------------------------------------------------------- rip-aware options
def brute(D):
    """the optimum of a candidates file (gen --pairs --nodom) by enumeration: keys met, then option cost."""
    import itertools
    OP = {k: v for k, v in D["options"].items() if not v["dead"]}
    names = sorted(OP)
    conf = {tuple(sorted(p)) for p in D["conflicts"]}
    bykey = {}
    for c in D["cands"]:
        bykey.setdefault(c.get("key", c["net"]), []).append(c)
    keys = list(D["nets"])

    def needs_ok(nd, on):
        return all((any(q in on for q in v) if k == "on" else v not in on) for k, v in nd)
    best = None
    for r in range(len(names) + 1):
        for on in map(set, itertools.combinations(names, r)):
            if any(sum(1 for k in on if OP[k].get("group") == g) > (1 if m in ("one", "atmost1") else 99)
                   or (m == "one" and not any(OP[k].get("group") == g for k in on))
                   for g, m in (D.get("option_groups") or {}).items()):
                continue
            if any(not needs_ok(OP[k]["needs"], on) or set(OP[k]["excl"]) & on for k in on):
                continue
            cost = round(sum(OP[k]["cost"] for k in on), 6)
            dropped = {kk for k in on for kk in OP[k]["drop"]}
            pools = [[None] + [c for c in bykey.get(k, []) if needs_ok(c.get("needs", []), on)] for k in keys]
            for pick in itertools.product(*pools):
                ch = [c["id"] for c in pick if c]
                if any(tuple(sorted((i, j))) in conf for i, j in itertools.combinations(ch, 2)):
                    continue
                met = sum(1 for k, c in zip(keys, pick) if c or k in dropped)
                if best is None or (met, -cost) > (best[0], -best[1]):
                    best = (met, cost, sorted(on))
    return best


def rip_aware():
    """an option whose added copper hits only copper another option removes is not dead: it needs that removal."""
    print("== rip-aware options", flush=True)
    with tempfile.TemporaryDirectory(prefix="sitesolve_r_") as t:
        d = Path(t) / "board"
        d.mkdir()
        build(d)
        base = {k: v for k, v in SPEC.items() if k != "pulls"}
        # SH: a part "shifted" -- a P pad 0.05 from Q's via at (9.4, 10.0) -- that brings S5's key (drop, cost 5);
        # RQ1 / RQ1b rip that via (cost 1 / 3), RQ2 the other one (cost 2)
        sh_ = {"cost": 5, "drop": ["S5"],
               "add": [{"kind": "pad", "net": "P", "layers": ["F.Cu"], "rect": [9.3, 10.25, 9.5, 10.35]}]}
        rq1 = {"cost": 1, "remove": [{"kind": "via", "at": [9.4, 10.0]}]}
        rq1b = {"cost": 3, "remove": [{"kind": "via", "at": [9.4, 10.0]}]}
        rq2 = {"cost": 2, "remove": [{"kind": "via", "at": [10.0, 9.55]}]}
        for tag, opts, exp in (("norip", {"SH": sh_, "RQ2": rq2}, (2, 2.0, ["RQ2"])),
                               ("rip", {"SH": sh_, "RQ1": rq1, "RQ1b": rq1b, "RQ2": rq2}, (3, 6.0, ["RQ1", "SH"]))):
            sp, cf, so = Path(t) / f"spec_{tag}.json", Path(t) / f"c_{tag}.json.gz", Path(t) / f"s_{tag}.json"
            sp.write_text(json.dumps(dict(base, options=opts)))
            rc, txt = sh([sys.executable, TOOL, "gen", "--board", d, sp, cf, "--pairs", "--nodom"])
            if rc:
                print(txt[-2000:])
                ok(False, f"{tag}: gen ran (rc {rc})")
                continue
            import gzip
            D = json.load(gzip.open(cf, "rt"))
            S = D["options"]["SH"]
            if tag == "norip":
                ok(bool(S["dead"]) and not S["needs"], f"no rip option: the shift is DEAD (its pad hits Q's via): {S['dead']}")
            else:
                ok(not S["dead"] and S["needs"] == [["on", ["RQ1", "RQ1b"]]],
                   f"with RQ1 / RQ1b: the shift lives and needs one of them: dead {S['dead']} needs {S['needs']}")
            rc, txt = sh([VPY, TOOL, "solve", cf, so, "--pairs"])
            R = json.loads(so.read_text()) if not rc and so.exists() else None
            B = brute(D)
            got = R and (R["met"], R["option_cost"], sorted(R["options"]))
            ok(R is not None and R["status"] == "OPTIMAL" and got == B == exp,
               f"{tag}: solve {got} = brute force {B} = by hand {exp}")


# ---------------------------------------------------------------------------------------- via to pad, own net
def via_pad():
    """an option's via against the pads of its OWN net (board1 R_LSJ r242 relay6: gen skipped same-net items, so a
    GND via 0.100 from U100.5 and a +1V8 via inside L104.2 passed).  pad_gap 0.1016; J1.1 (0.15 square at
    (9.7, 12.0)), C1.1 and L1.1 (0.6 square) all S0.  By hand:
        GAP10   via (9.7, 11.625): 0.100 from J1.1                 -> dead, viapad J1.1
        GAP15   via (9.7, 11.575): 0.150 from J1.1                 -> live
        INCAP   via centred in C1.1                                -> live (a capacitor's pad, the default)
        OFFCAP  via in C1.1 0.15 east, over its edge by 0.05       -> dead, viapad C1.1
        ININD   via centred in L1.1                                -> dead, viapad L1.1 (not a via-in-pad part)
        TRK     an S0 track onto J1.1                              -> live (a connection)
        via_in_pad refs (C|L)\\d+                                  -> ININD live"""
    print("== via to pad, own net", flush=True)
    with tempfile.TemporaryDirectory(prefix="sitesolve_v_") as t:
        d = Path(t) / "board"
        d.mkdir()
        build(d, parts=True)
        base = {k: v for k, v in SPEC.items() if k != "pulls"}
        via = lambda x, y: {"cost": 1, "add": [{"kind": "via", "net": "S0", "at": [x, y]}]}
        opts = {"GAP10": via(9.7, 11.625), "GAP15": via(9.7, 11.575), "INCAP": via(8.6, 12.6),
                "OFFCAP": via(8.75, 12.6), "ININD": via(12.8, 12.6),
                "TRK": {"cost": 1, "add": [{"kind": "seg", "net": "S0", "layer": "F.Cu", "a": [9.7, 12.0],
                                            "b": [9.7, 11.6], "width": 0.1}]}}
        exp = {"GAP10": "viapad J1.1", "GAP15": None, "INCAP": None, "OFFCAP": "viapad C1.1",
               "ININD": "viapad L1.1", "TRK": None}
        for tag, extra, exp_ in (("def", {}, exp), ("cl", {"via_in_pad": {"refs": r"(C|L)\d+"}}, dict(exp, ININD=None))):
            sp, cf = Path(t) / f"spec_{tag}.json", Path(t) / f"c_{tag}.json.gz"
            sp.write_text(json.dumps(dict(base, pad_gap=0.1016, options=opts, **extra)))
            rc, txt = sh([sys.executable, TOOL, "gen", "--board", d, sp, cf])
            if rc:
                print(txt[-2000:])
                ok(False, f"via_pad {tag}: gen ran (rc {rc})")
                continue
            O = json.load(gzip.open(cf, "rt"))["options"]
            for k, w in exp_.items():
                got = [q for q in O[k]["dead_by"]]
                good = (not O[k]["dead"]) if w is None else (bool(O[k]["dead"]) and got and got[0].startswith(w)
                                                             and f"DEAD {k}: {w}" in txt)
                ok(good, f"{tag} {k}: {'live' if w is None else 'dead, ' + w} -- dead_by {got}")


# ---------------------------------------------------------------------------------------- the gates' own rules
def gate_rules():
    """a count's model no looser than route.py check: one-piece links by vialink's own test, the board edge,
    an option's own via links, the exit gate's base balls (board1 R_LSJ r243 lsjb3c 133/133 -> CHECK FAIL)."""
    print("== the gates' own rules: link pieces, board edge, option via links, base balls", flush=True)
    with tempfile.TemporaryDirectory(prefix="sitesolve_g_") as t:
        d = Path(t) / "board"
        d.mkdir()
        build(d)
        (d / "placement.json").write_text(json.dumps({"hole_to_edge": 0.85}))
        base = {k: v for k, v in SPEC.items() if k != "pulls"}
        base["box"] = [0.0, 4.0, 14.0, 13.0]

        def gen(spec, tag):
            sp, cf = Path(t) / f"spec_{tag}.json", Path(t) / f"c_{tag}.json.gz"
            sp.write_text(json.dumps(spec))
            rc, txt = sh([sys.executable, TOOL, "gen", "--board", d, sp, cf])
            return rc, txt, (json.load(gzip.open(cf, "rt")) if not rc and cf.exists() else None)
        # 1. straight45 is refused
        rc, txt, _ = gen(dict(base, nets={"S2": {"pad": "J1.3"}},
                              link={"layer": "F.Cu", "style": "straight45", "axis": "y", "max_lateral": 0.3}), "s45")
        ok(rc != 0 and "straight45" in txt and "two pieces" in txt, f"link style straight45 refused (rc {rc})")
        # 2. a stub + link is judged by vialink: two pieces dropped, one straight piece kept
        rc, txt, D = gen(dict(base, nets={"S5": {"pad": "J1.6", "ends": [{"pts": [[0, 0], [0.3, 0]], "rel": True}],
                                                 "region": [11.5, 11.5, 11.5, 11.5]}}), "bent")
        ok(D is not None and not D["cands"] and "1 by vialink" in txt,
           f"a stub east + link north (two pieces): no site, vialink drops it -- {D and len(D['cands'])}")
        rc, txt, D = gen(dict(base, nets={"S5": {"pad": "J1.6", "ends": [{"pts": [[0, 0], [0, -0.2]], "rel": True}],
                                                 "region": [11.2, 11.5, 11.2, 11.5]}}), "coll")
        ok(D is not None and len(D["cands"]) == 1, f"a stub north + link north (one piece): kept -- {D and len(D['cands'])}")
        # 3. key sites at the board edge (copper 0.5 from Board Setup, hole 0.85 from placement.json)
        ek = {f"E{x}": {"net": "S0", "ends": [{"pts": [[x / 10, 12.0]]}], "region": [x / 10, 11.0, x / 10, 11.0]}
              for x in (6, 9, 10)}
        rc, txt, D = gen(dict(base, nets=ek), "edgek")
        got = sorted({c["key"] for c in D["cands"]}) if D else None
        ru = (D or {}).get("rules", {})
        ok(got == ["E10"] and ru.get("copper_to_edge") == 0.5 and ru.get("hole_to_edge") == 0.85,
           f"edge keys: x 0.6 (copper 0.4) and 0.9 (hole 0.8) dropped, x 1.0 kept: {got} "
           f"{(ru.get('copper_to_edge'), ru.get('hole_to_edge'))}")
        # 4. an option's own via links and its copper at the edge
        seg = lambda a, b: {"kind": "seg", "net": "S0", "layer": "F.Cu", "a": a, "b": b, "width": 0.1}
        via = lambda x, y: {"kind": "via", "net": "S0", "at": [x, y]}
        opts = {"BENT": {"cost": 1, "add": [via(9.2, 11.5), seg([9.7, 12.0], [9.7, 11.5]), seg([9.7, 11.5], [9.2, 11.5])]},
                "STRAIGHT": {"cost": 1, "add": [via(9.7, 11.4), seg([9.7, 12.0], [9.7, 11.4])]},
                "DIAG": {"cost": 1, "add": [via(9.2, 11.5), seg([9.7, 12.0], [9.2, 11.5])]},
                "EDGEP": {"cost": 1, "add": [{"kind": "pad", "net": "S0", "layers": ["F.Cu"], "rect": [0.3, 9.9, 0.5, 10.1]}]},
                "EDGEH": {"cost": 1, "add": [via(0.9, 10.0)]},
                "EDGEOK": {"cost": 1, "add": [via(1.0, 10.0)]}, "EDGES": {"cost": 1, "add": [seg([0.3, 5.0], [0.3, 6.0])]}}
        exp = {"BENT": "vialink via-angle J1.1", "STRAIGHT": None, "DIAG": None, "EDGEP": "edge copper pad",
               "EDGEH": "edge hole via", "EDGEOK": None, "EDGES": "edge copper track"}
        rc, txt, D = gen(dict(base, nets={"S3": {"pad": "J1.4"}}, options=opts), "opts")
        if D is None:
            print(txt[-2000:])
            ok(False, f"gate_rules options: gen ran (rc {rc})")
        else:
            for k, w in exp.items():
                got = list(D["options"][k].get("dead_by", {}))
                good = (not D["options"][k]["dead"]) if w is None else (
                    bool(got) and got[0] == w and f"DEAD {k}: {w}" in txt)
                ok(good, f"option {k}: {'live' if w is None else 'dead, ' + w} -- dead_by {got}")
    # 5. solve leaves free exactly the balls the base board shuts (route.py check's exit gate); looser is a LEAD
    with tempfile.TemporaryDirectory(prefix="sitesolve_b_") as t:
        D = dict(nets=["K"], cands=[dict(id=0, net="K", key="K", end=0, ex=0.0, via=[0.0, 0.0], link=[[0.0, 1.0], [0.0, 0.0]],
                                         len=1.0, segs=[], blocks=[["B2", [1, 0]]], gnd=9.0)],
                 stitches=[], lines=[], conflicts=[], options={}, gate="assign", gr=None,
                 balls={"A1": dict(net="a", ring=1, keys=[[0, 1]], plan_keys=[], x=0.0),
                        "B2": dict(net="b", ring=2, keys=[[1, 0]], plan_keys=[], x=1.0)},
                 preblocked=[["A1", [0, 1]]], base_fail={"assign": ["A1"], "plan": ["A1"], "strict": ["A1"]})
        cf = Path(t) / "c.json"
        cf.write_text(json.dumps(D))
        out = {}
        for tag, terms in (("def", []), ("any", ["--freeany"]), ("free", ["--free", "B2"])):
            so = Path(t) / f"s_{tag}.json"
            rc, txt = sh([VPY, TOOL, "solve", cf, so] + terms)
            out[tag] = (json.loads(so.read_text()) if so.exists() else None, txt)
        R, txt = out["def"]
        ok(R is not None and R["status"] == "OPTIMAL" and R["sited"] == 0 and R["freed"] == ["A1"] and "LEAD" not in txt,
           f"default: the base board's shut ball A1 free, B2 kept, 0 sited, no LEAD -- "
           f"{R and (R['status'], R['sited'], R.get('freed'))}")
        R, txt = out["any"]
        ok(R is not None and R["sited"] == 1 and R["lead_balls"] == ["B2"] and "LEAD" in txt and "--freeany" in txt,
           f"--freeany: 1 sited by shutting B2, a LEAD -- {R and (R['sited'], R.get('lead_balls'))}")
        R, txt = out["free"]
        ok(R is not None and R["sited"] == 1 and "LEAD: --free B2" in txt,
           f"--free B2 (open on the base): 1 sited, a LEAD -- {R and R['sited']}")


def exceptions():
    """link style straight45 only as a via-link EXCEPTION ("exception": true): its bent sites are listed, a LEAD,
    judged like any site but for the bend, and never chosen where a legal site meets the same keys (board1 R_LSJ r243)."""
    print("== via-link exception term: straight45 + exception", flush=True)
    with tempfile.TemporaryDirectory(prefix="sitesolve_x_") as t:
        d = Path(t) / "board"
        d.mkdir()
        build(d)
        base = {k: v for k, v in SPEC.items() if k != "pulls"}
        L45 = {"layer": "F.Cu", "style": "straight45", "axis": "y", "max_lateral": 0.3}
        sp = Path(t) / "spec_no.json"
        sp.write_text(json.dumps(dict(base, nets={"S1": {"pad": "J1.2", "region": [10.2, 11.5, 10.2, 11.5]}}, link=L45)))
        rc, txt = sh([sys.executable, TOOL, "gen", "--board", d, sp, Path(t) / "c_no.json.gz"])
        ok(rc != 0 and "straight45" in txt and "exception" in txt, f"straight45 without \"exception\": refused (rc {rc})")
        # the key's only site needs a bend: accepted as an exception, listed, a LEAD
        D, R = gen_solve(d, t, dict(base, nets={"S1": {"pad": "J1.2", "region": [10.2, 11.5, 10.2, 11.5]}},
                                    link=dict(L45, exception=True)), "only")
        ok(D is not None and len(D["cands"]) == 1 and D["cands"][0].get("exc") and D["cands"][0].get("pad") == "J1.2",
           f"straight45 + exception: one bent site, marked exc, pad J1.2 -- {D and [(c['via'], c.get('exc')) for c in D['cands']]}")
        ex = (R or {}).get("exceptions") or []
        ok(R is not None and R["sited"] == 1 and len(ex) == 1 and ex[0]["pad"] == "J1.2" and ex[0]["via"] == [10.2, 11.5]
           and len(ex[0]["link"]) == 3 and any("via-link exception" in l_ for l_ in R.get("lead", [])),
           f"solve: sited 1, the exception listed (net, pad, via, link), a LEAD -- {R and (R['sited'], ex, R.get('lead'))}")
        # per key: a global straight link, one key's link an exception
        D, R = gen_solve(d, t, dict(base, nets={"S1": {"pad": "J1.2", "region": [10.2, 11.5, 10.2, 11.5],
                                                       "link": {"style": "straight45", "exception": True, "max_lateral": 0.3}}}),
                         "perkey")
        ok(D is not None and len(D["cands"]) == 1 and D["cands"][0].get("exc"), "per-key straight45 + exception: accepted")
        # a legal site (axial, 0.50) beside a shorter bent one (0.44): the legal one wins; --costexc 0 takes the bent
        two = {"S1": {"pad": "J1.2", "ends": [{"pts": [[0, 0]], "rel": True, "region": [10.0, 11.5, 10.0, 11.5]},
                                              {"pts": [[0, 0]], "rel": True, "region": [10.1, 11.6, 10.1, 11.6]}]}}
        sx = dict(base, nets=two, link=dict(L45, exception=True))
        D, R = gen_solve(d, t, sx, "two")
        ok(D is not None and sorted(bool(c.get("exc")) for c in D["cands"]) == [False, True],
           f"two sites: one legal, one exception -- {D and [(c['via'], c.get('exc')) for c in D['cands']]}")
        ok(R is not None and R["sited"] == 1 and R["nets"]["S1"]["via"] == [10.0, 11.5] and not R["exceptions"]
           and not R.get("lead"), f"default --costexc: the legal site, no exception, no LEAD -- {R and R['nets']}")
        D, R = gen_solve(d, t, sx, "two0", ["--costexc", "0"])
        ok(R is not None and R["nets"]["S1"]["via"] == [10.1, 11.6] and len(R["exceptions"]) == 1,
           f"--costexc 0: the shorter bent site -- {R and R['nets']}")
        # everything but the bend is still judged: pad_gap 0.2 kills the bent site (0.126 from J1.2), not the axial (0.225)
        D, R = gen_solve(d, t, dict(sx, pad_gap=0.2), "gap")
        ok(D is not None and [c["via"] for c in D["cands"]] == [[10.0, 11.5]],
           f"pad_gap still judged on an exception site -- {D and [c['via'] for c in D['cands']]}")


# ---------------------------------------------------------------------------------------- polygons, every layer
def polygons():
    """a through via or an added pad or track against the net-tied polygons of every layer it is on, and a link
    of an option onto a FIXED via of its net judged by vialink (board1 R_LSJ r244 B1k: option C63_50's GND via
    stood in a +5V_IN F.Cu polygon, its VDD_SOC 45 ended 0.19 off a join via; both passed gen, both failed
    route.py check).  By hand (poly board: a Q polygon on B.Cu over y 1-6.5 with no vertex near the box):
        key E   via (10.0, 5.6) inside the B.Cu polygon, F.Cu link      -> no site
        key E2  via (10.0, 7.5), 0.8 clear of the polygon              -> one site
        VPF  via in P's F.Cu polygon, 1.0 from its edges               -> dead, polygon P F.Cu
        VQB  via in Q's B.Cu polygon                                   -> dead, polygon Q B.Cu
        PADB a B.Cu pad in it -> dead; PADF the same on F.Cu -> live
        SEGF an F.Cu track inside P's polygon -> dead; SEGB on B.Cu -> live
        VOK  a via clear of both                                       -> live
        JOFF C1.1 -> 0.1 off the fixed S0 via (8.6, 11.6)'s centre    -> dead, vialink
        JOK  C1.1 -> the via's centre                                  -> live"""
    print("== polygons on every layer; option links onto fixed vias", flush=True)
    with tempfile.TemporaryDirectory(prefix="sitesolve_p_") as t:
        d = Path(t) / "board"
        d.mkdir()
        build(d, parts=True, poly=True)
        base = {k: v for k, v in SPEC.items() if k != "pulls"}
        base["box"] = [8.0, 4.0, 14.0, 13.0]
        via = lambda x, y: {"cost": 1, "add": [{"kind": "via", "net": "S0", "at": [x, y]}]}
        seg = lambda L, a, b: {"cost": 1, "add": [{"kind": "seg", "net": "S0", "layer": L, "a": a, "b": b, "width": 0.1}]}
        pad = lambda L: {"cost": 1, "add": [{"kind": "pad", "net": "S0", "layers": [L], "rect": [12.8, 3.8, 13.2, 4.2]}]}
        opts = {"VPF": via(12.0, 10.0), "VQB": via(13.0, 4.0), "PADB": pad("B.Cu"), "PADF": pad("F.Cu"),
                "SEGF": seg("F.Cu", [11.8, 10.0], [12.2, 10.0]), "SEGB": seg("B.Cu", [11.8, 10.0], [12.2, 10.0]),
                "VOK": via(13.5, 7.5), "JOFF": seg("F.Cu", [8.6, 12.6], [8.7, 11.6]),
                "JOK": seg("F.Cu", [8.6, 12.6], [8.6, 11.6])}
        exp = {"VPF": "polygon P F.Cu", "VQB": "polygon Q B.Cu", "PADB": "polygon Q B.Cu", "PADF": None,
               "SEGF": "polygon P F.Cu", "SEGB": None, "VOK": None, "JOFF": "vialink", "JOK": None}
        nets = {"E": {"net": "S0", "ends": [{"pts": [[10.0, 5.0]]}], "region": [10.0, 5.6, 10.0, 5.6]},
                "E2": {"net": "S0", "ends": [{"pts": [[10.0, 7.0]]}], "region": [10.0, 7.5, 10.0, 7.5]}}
        sp, cf = Path(t) / "spec.json", Path(t) / "c.json.gz"
        sp.write_text(json.dumps(dict(base, nets=nets, options=opts)))
        rc, txt = sh([sys.executable, TOOL, "gen", "--board", d, sp, cf])
        if rc:
            print(txt[-2000:])
            ok(False, f"polygons: gen ran (rc {rc})")
            return
        D = json.load(gzip.open(cf, "rt"))
        ks = sorted(c["key"] for c in D["cands"])
        ok(ks == ["E2"], f"key E's via in the B.Cu polygon (no vertex near the box): no site; E2 one -- {ks}")
        for k, w in exp.items():
            got = list(D["options"][k].get("dead_by", {}))
            good = (not D["options"][k]["dead"]) if w is None else (bool(got) and got[0].startswith(w)
                                                                    and f"DEAD {k}: {w}" in txt)
            ok(good, f"option {k}: {'live' if w is None else 'dead, ' + w} -- dead_by {got}")


# ---------------------------------------------------------------------------------------- the alt via
def via_alt():
    """a costed alternative via size for some keys (board1 R_LSJ r244 B1k: one global 0.35 via gave 20 keys off
    the strip a size only the strip was granted).  S1's standard site (0.4) is 0.45 c-c from Q's via (dead); at
    0.28/0.15 it clears (margin 0.01).  By hand:
        no via_alt                          -> 1 of 6 (S2 | S3)
        via_alt keys S1, S3, cost 1         -> 2: S1 at the alt size, S3 at the standard; via_alt lists S1 only;
                                               a LEAD; alt sites only for S1 and S3
        via_alt region the point (10, 10)   -> 2, the alt only at S1's via
        via_alt keys S0                     -> S0 dead at the alt size too: no alt site, 1 of 6 (S1 uncovered)
    and conf on a hand-made file: a standard site whose alt twin conflicts with less is kept (an alt site
    never dominates a standard one), the alt site keeps its own via size in the conflicts (refcheck all)."""
    print("== via_alt: a costed per-key via size", flush=True)
    with tempfile.TemporaryDirectory(prefix="sitesolve_a_") as t:
        d = Path(t) / "board"
        d.mkdir()
        build(d)
        base = {k: v for k, v in SPEC.items() if k != "pulls"}
        A = {"size": 0.28, "drill": 0.15, "cost": 1}
        D, R = gen_solve(d, t, base, "none")
        ok(R is not None and R["sited"] == 1 and not R.get("via_alt"), f"no via_alt: 1 of 6 -- {R and R['sited']}")
        D, R = gen_solve(d, t, dict(base, via_alt=dict(A, keys=["S1", "S3"])), "keys")
        ak = sorted({c["key"] for c in (D or {}).get("cands", []) if c.get("alt") is not None})
        ok(ak == ["S1", "S3"] and all(c.get("vr") == 0.14 and c.get("vd") == 0.15 for c in D["cands"] if c.get("alt") is not None),
           f"via_alt keys S1, S3: alt sites (r 0.14, drill 0.15) for S1 and S3 only -- {ak}")
        va = (R or {}).get("via_alt") or []
        ok(R is not None and R["sited"] == 2 and sorted(R["nets"]) == ["S1", "S3"] and [v["key"] for v in va] == ["S1"]
           and va[0]["via"] == [10.0, 10.0] and va[0]["size"] == [0.28, 0.15]
           and any("alt via" in l_ for l_ in R.get("lead", [])),
           f"solve: S1 at the alt size, S3 standard, via_alt lists S1, a LEAD -- {R and (R['sited'], va, R.get('lead'))}")
        D, R = gen_solve(d, t, dict(base, via_alt=dict(A, region=[9.95, 9.95, 10.05, 10.05])), "region")
        ak = sorted({c["key"] for c in (D or {}).get("cands", []) if c.get("alt") is not None})
        ok(ak == ["S1"] and R is not None and R["sited"] == 2, f"via_alt region (10, 10): alt only for S1, 2 sited -- {ak}")
        D, R = gen_solve(d, t, dict(base, via_alt=dict(A, keys=["S0"])), "s0")
        ak = sorted({c["key"] for c in (D or {}).get("cands", []) if c.get("alt") is not None})
        ok(ak == [] and R is not None and R["sited"] == 1, f"via_alt keys S0 (dead at the alt size too): none, 1 sited -- {ak}")
        # conf: K's standard site 0 and its alt twin 1 at one point; M's site 2 0.45 east (standard)
        cd = lambda i, k, n, x, **kw: dict(id=i, net=n, key=k, end=0, ex=x, via=[x, 0.0], link=[[x, 1.0], [x, 0.0]],
                                           len=1.0, segs=[], blocks=[], gnd=9.0, **kw)
        H = dict(nets=["K", "M"], cands=[cd(0, "K", "a", 0.0), cd(1, "K", "a", 0.0, alt=0, vr=0.14, vd=0.15),
                                         cd(2, "M", "b", 0.45)],
                 stitches=[], lines=[], conflicts=[], options={}, gate="assign", gr=None, balls={}, preblocked=[],
                 pairing=dict(nets=["a", "b"], ok=[[0.1, 0.1], [0.1, 0.1]], vsep=[[0.5, 0.5], [0.5, 0.5]], vr=0.2,
                              vd=0.2, h2h=0.25, clr=[[0.1, 0.1], [0.1, 0.1]], dom_window=120, dom_reach=0.11))
        cf = Path(t) / "hand.json"
        cf.write_text(json.dumps(H))
        rc, txt = sh([VPY, TOOL, "conf", cf, "--nodom", "--pairs", "--refcheck", "all"])
        H2 = json.loads(cf.read_text()) if not rc else {}
        cs = sorted(tuple(sorted(p)) for p in H2.get("conflicts", []))
        ok(not rc and cs == [(0, 2)] and "REFCHECK PASS" in txt,
           f"conf --nodom: standard 0 conflicts with M (0.45 < 0.5), its alt twin 1 does not (0.44, 0.425); refcheck "
           f"-- rc {rc} conflicts {cs}")
        cf.write_text(json.dumps(H))
        rc, txt = sh([VPY, TOOL, "conf", cf])
        H2 = json.loads(cf.read_text()) if not rc else {}
        ok(not rc and H2.get("dead") == [], f"conf: the standard site is kept though its alt twin conflicts with "
           f"less (an alt site never dominates a standard one) -- rc {rc} dead {H2.get('dead')}")


# ---------------------------------------------------------------------------------------- encodings
def encodings():
    """a dense case (six nets, a 4 x 3.75 mm field at 0.025 mm, diag45 links crossing): the vectorised conflicts
    equal the scalar conflict() pair for pair (--refcheck all); the runs (cliques, ladder) give the same optimum and
    the same INFEASIBLE as every pair written out (--pairs), with dominance on and off."""
    print("== encodings: runs (cliques) = pairs, dominance keeps the optimum", flush=True)
    import gzip
    with tempfile.TemporaryDirectory(prefix="sitesolve_e_") as t:
        d = Path(t) / "board"
        d.mkdir()
        build(d)
        base = {k: v for k, v in SPEC.items() if k != "pulls"}
        sp = dict(base, region=[9.0, 8.0, 13.0, 11.75], grid=0.025,
                  link={"layer": "F.Cu", "style": "diag45", "axis": "y", "max_lateral": 0.4, "max_len": 3.0})
        res = {}
        for tag, gterms in (("dom", ["--refcheck", "all"]), ("nodom", ["--nodom", "--pairs"])):
            spf, cf = Path(t) / f"spec_{tag}.json", Path(t) / f"c_{tag}.json.gz"
            spf.write_text(json.dumps(sp))
            rc, txt = sh([sys.executable, TOOL, "gen", "--board", d, spf, cf] + gterms)
            if rc:
                print(txt[-2000:])
                ok(False, f"gen {tag} ran (rc {rc})")
                return
            if tag == "dom":
                ok("REFCHECK PASS" in txt, "vectorised conflicts = scalar conflict(), every item: "
                   + next((ln for ln in txt.splitlines() if "REFCHECK" in ln), "no REFCHECK line"))
            D = json.load(gzip.open(cf, "rt"))
            res[tag] = D
            for stag, sterms in (("runs", []), ("pairs", ["--pairs"])):
                if tag == "dom" and stag == "pairs":
                    continue
                so = Path(t) / f"s_{tag}_{stag}.json"
                rc, txt = sh([VPY, TOOL, "solve", cf, so, "--cost45", "100", "--workers", "4"] + sterms)
                R = json.loads(so.read_text()) if so.exists() else None
                res[(tag, stag)] = R
                if R and R.get("sited") is not None:
                    so2 = Path(t) / f"s_{tag}_{stag}_n.json"
                    sh([VPY, TOOL, "solve", cf, so2, "--need", str(R["sited"] + 1)] + sterms)
                    res[(tag, stag, "inf")] = json.loads(so2.read_text())["status"] if so2.exists() else None
        Dn, Dd = res["nodom"], res["dom"]
        nc = len(Dn["cands"])
        ok(nc > 300 and Dn["npairs"] == len(Dn["conflicts"]) and Dn["npairs"] > 5 * nc,
           f"dense case: {nc} sites, {Dn['npairs']} pairs written out")
        ok(Dd["npairs"] < Dn["npairs"] and len(Dd["dead"]) > 0,
           f"dominance drops sites: {len(Dd['dead'])} of {len(Dd['cands'])}, pairs {Dd['npairs']} of {Dn['npairs']}")
        P, Q, W = res[("nodom", "pairs")], res[("nodom", "runs")], res[("dom", "runs")]
        key = lambda R: R and (R["status"], R.get("sited"), R.get("objective"))
        ok(P and P["status"] == "OPTIMAL" and key(P) == key(Q) == key(W),
           f"one optimum: pairs {key(P)}, runs {key(Q)}, runs+dominance {key(W)}")
        inf = [res.get((k, s_, "inf")) for k, s_ in (("nodom", "pairs"), ("nodom", "runs"), ("dom", "runs"))]
        ok(inf == ["INFEASIBLE"] * 3, f"--need optimum+1: INFEASIBLE by pairs, runs, runs+dominance: {inf}")


# ---------------------------------------------------------------------------------------- board1 identity
ID_ROWS = [("today's terms (base)", [], []),
           ("T2+T3 SOC 0.36 + AUD_FS", ["--pull", "VDD_SOC:0.36", "--drop", "AUD_FS", "--line", "AUD_FS"], [])]


def board_test(a):
    print("== board1 NORTHGAP r10c identity", flush=True)
    copy = Path(opt(a, "--copy", "~/.cache/board1_tmp/NG_r10S")).expanduser().resolve()
    spec = Path(opt(a, "--spec", KP / "board1_module/tmpWork/SITESOLVE/ng_r10c.json")).expanduser().resolve()
    r10c = Path(opt(a, "--r10c", KP / "board1_module/tmpWork/NORTHGAP/r10c")).expanduser().resolve()
    miss = [str(p) for p in (copy, spec, r10c / "rows10c.json") if not p.exists()]
    if miss:
        print(f"SKIP board test: absent {', '.join(miss)}")
        return
    if KP.resolve() in copy.parents:
        print(f"board test: the copy {copy} is inside kicad_project/ -- a copy there is the real board to the tools")
        sys.exit(2)
    out = Path(opt(a, "--out") or tempfile.mkdtemp(prefix="sitesolve_id_")).expanduser().resolve()
    want = {r[0]: r for r in json.loads((r10c / "rows10c.json").read_text())}
    rows = [{"label": lab, "gen": g, "solve": s} for lab, g, s in ID_ROWS]
    rows.append({"label": "z8", "gen": [], "solve": ["--need", "8"]})
    out.mkdir(parents=True, exist_ok=True)
    (out / "rows.json").write_text(json.dumps(rows, indent=1))
    rc, txt = sh([sys.executable, TOOL, "table", "--board", copy, spec, out / "rows.json", "--out", out, "--jobs", "3"])
    (out / "table.log").write_text(txt)
    if rc or not (out / "table.tsv").exists():
        print(txt[-3000:])
        ok(False, f"table ran on the copy (rc {rc})")
        return
    T = table_rows(out)
    for lab, _g, _s in ID_ROWS:
        if lab not in want:
            ok(False, f"row {lab!r} is in rows10c.json")
            continue
        ref = json.loads((r10c / "out" / want[lab][1]).read_text())
        mine = json.loads((out / T[lab][3]).read_text())
        ok(mine["status"] == ref["status"] == "OPTIMAL" and mine["sited"] == ref["sited"],
           f"{lab}: {mine['status']} {mine['sited']}/8 -- r10c {ref['status']} {ref['sited']}/8 ({want[lab][1]})")
        print(f"      failing nets: {mine['failed']} -- r10c {ref['failed']}"
              f"{'' if mine['failed'] == ref['failed'] else ' (an equal count; ties may fall either way)'}")
    ok(T["z8"][2] == "INFEASIBLE", f"8 of 8 at today's terms: {T['z8'][2]} -- r10c STATE T6 INFEASIBLE")
    print(f"      results: {out}")


def main():
    a = sys.argv[1:]
    synthetic()
    keys_options()
    rip_aware()
    via_pad()
    gate_rules()
    exceptions()
    polygons()
    via_alt()
    encodings()
    if "--board-test" in a:
        board_test(a)
    print(f"TEST_SITESOLVE {'PASS' if not FAILS else 'FAIL'}: {len(FAILS)} failure(s)")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
