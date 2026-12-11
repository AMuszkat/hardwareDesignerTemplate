#!/usr/bin/env python3
"""Tests for partalts.py -- a part's legal positions with their joins, ends and companion.

    tools/kpy tools/route/test_partalts.py [--keep DIR]

THE SYNTHETIC BOARD (a temporary folder OUTSIDE kicad_project/, 4 copper layers, class clearance 0.1,
via 0.4/0.2, track 0.1):
  R1   a 2-pad part (pads 0.5 x 0.6 at x -/+0.45): pad 1 SIG (a moving end), pad 2 VCC (a join)
  U2   a 3-pad part: pad 1 A (an end), pad 2 VCC (its companion C2's pad 1 beside it), pad 3 GND (a join);
       C2 a 2-pad part (VCC, GND) placed as U2's companion
  copper: a VCC fill on In1.Cu over x 2-9 (the new vias' reach, its edge crossed by the probes), a VCC
  track on F.Cu at y 4 (the straight joins), a GND track on F.Cu at y 16 and a GND via, a foreign net X
  track across the box at x 12 (PadCopper and the links), a part K1 whose courtyard bars a corner.
Checks:
  1. the index is the brute force: every position, join and rejection the same with --brute (no grid, a
     Contains a probe, no memo) -- R1 and U2+C2, both sides, four rotations;
  2. parallel is serial: --workers 4 = --workers 1, byte for byte in the alternatives;
  3. what each alternative says holds: R1's SIG pad is an end, its VCC pad a join; U2's A an end, its GND
     a join, a companion C2 with its pad 1 on the axis of U2's pad 2 and a link between them; no pad of an
     alternative within the clearance of the X track; some positions are refused by each of the
     courtyard, the pad copper and the joins (the tests bite);
  4. the polygon board (build poly): X polygons on In2.Cu (over the VCC trunk's via reach) and on F.Cu (a
     corner of R1's box), a VCC via R1's pad rays meet off its centre -- new vias in the In2.Cu polygon
     and pads on the F.Cu one are refused and counted ("polygon X In2.Cu", "polygon X F.Cu"), none
     remains within the clearance, and every straight join onto a via ends at the via's centre.
The last line is `TEST_PARTALTS PASS|FAIL: n failure(s)`; exit 0 pass, 1 fail.
"""
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "partalts.py"
KPY = HERE.parent / "kpy"
FAILS = []


def ok(cond, what):
    print(("ok    " if cond else "FAIL  ") + what, flush=True)
    if not cond:
        FAILS.append(what)


def build(d, poly=False):
    import pcbnew as pn
    FM = pn.FromMM
    V = lambda x, y: pn.VECTOR2I(FM(x), FM(y))
    pcb = Path(d) / "synth.kicad_pcb"
    b = pn.NewBoard(str(pcb))
    b.SetCopperLayerCount(4)
    F, Bc, E, I1 = pn.F_Cu, pn.B_Cu, pn.Edge_Cuts, pn.In1_Cu
    nets = {}
    for n in ("SIG", "VCC", "A", "GND", "X", "K"):
        nets[n] = pn.NETINFO_ITEM(b, n)
        b.Add(nets[n])
    r = pn.PCB_SHAPE(b)
    r.SetShape(pn.SHAPE_T_RECT)
    r.SetStart(V(0, 0))
    r.SetEnd(V(20, 20))
    r.SetLayer(E)
    r.SetWidth(FM(0.1))
    b.Add(r)
    rect = getattr(pn, "PAD_SHAPE_RECTANGLE", None) or pn.PAD_SHAPE_RECT

    def part(ref, at, pads, court):
        fp = pn.FOOTPRINT(b)
        fp.SetReference(ref)
        fp.SetPosition(V(*at))
        b.Add(fp)
        for num, (x, y, w, h), net in pads:
            p = pn.PAD(fp)
            p.SetNumber(num)
            p.SetAttribute(pn.PAD_ATTRIB_SMD)
            p.SetLayerSet(p.SMDMask())
            p.SetShape(pn.PADSTACK.ALL_LAYERS, rect)
            p.SetSize(pn.PADSTACK.ALL_LAYERS, V(w, h))
            fp.Add(p)
            p.SetPosition(V(at[0] + x, at[1] + y))
            if net:
                p.SetNetCode(b.FindNet(net).GetNetCode())
        c = pn.PCB_SHAPE(fp)
        c.SetShape(pn.SHAPE_T_RECT)
        c.SetLayer(pn.F_CrtYd)
        c.SetWidth(FM(0.05))
        fp.Add(c)
        c.SetStart(V(at[0] + court[0], at[1] + court[1]))
        c.SetEnd(V(at[0] + court[2], at[1] + court[3]))
        return fp

    part("R1", (10.0, 10.0), [("1", (-0.45, 0, 0.5, 0.6), "SIG"), ("2", (0.45, 0, 0.5, 0.6), "VCC")],
         (-0.95, -0.5, 0.95, 0.5))
    part("U2", (5.0, 15.0), [("1", (-0.65, -0.8, 0.35, 0.9), "A"), ("2", (0.0, -0.8, 0.35, 0.9), "VCC"),
                             ("3", (0.65, -0.8, 0.35, 0.9), "GND"), ("4", (0.0, 0.8, 0.35, 0.9), None)],
         (-1.1, -1.5, 1.1, 1.5))
    part("C2", (2.0, 15.0), [("1", (-0.48, 0, 0.56, 0.62), "VCC"), ("2", (0.48, 0, 0.56, 0.62), "GND")],
         (-0.93, -0.47, 0.93, 0.47))
    part("K1", (14.0, 8.0), [("1", (0, 0, 0.6, 0.6), "K")], (-1.5, -1.5, 1.5, 1.5))

    def trk(a, bb, net, L, w=0.1):
        t = pn.PCB_TRACK(b)
        t.SetStart(V(*a))
        t.SetEnd(V(*bb))
        t.SetWidth(FM(w))
        t.SetLayer(L)
        b.Add(t)
        t.SetNetCode(b.FindNet(net).GetNetCode())

    trk((1.0, 4.0), (19.0, 4.0), "VCC", F)
    trk((1.0, 16.6), (9.0, 16.6), "GND", F)
    trk((12.0, 5.0), (12.0, 19.0), "X", F)
    trk((12.5, 6.0), (12.5, 19.0), "VCC", I1)
    v = pn.PCB_VIA(b)
    v.SetPosition(V(8.0, 18.0))
    v.SetWidth(FM(0.4))
    v.SetDrill(FM(0.2))
    v.SetLayerPair(F, Bc)
    b.Add(v)
    v.SetNetCode(b.FindNet("GND").GetNetCode())
    if poly:                                   # the polygon board: fixed copper partalts must keep off
        def pol(L, pts, net):
            q = pn.PCB_SHAPE(b)
            q.SetShape(pn.SHAPE_T_POLY)
            q.SetFilled(True)
            q.SetWidth(0)
            q.SetLayer(L)
            q.SetPolyPoints([V(x, y) for x, y in pts])
            b.Add(q)
            q.SetNetCode(b.FindNet(net).GetNetCode())
        pol(pn.In2_Cu, ((11.0, 5.5), (14.5, 5.5), (14.5, 12.5), (11.0, 12.5)), "X")   # over the VCC trunk's reach
        pol(F, ((6.0, 10.4), (7.6, 10.4), (7.6, 12.5), (6.0, 12.5)), "X")             # a corner of R1's box
        w = pn.PCB_VIA(b)                       # a VCC via R1's VCC pad ray meets off its centre (y 11.4, 11.6)
        w.SetPosition(V(9.6, 11.5))
        w.SetWidth(FM(0.4))
        w.SetDrill(FM(0.2))
        w.SetLayerPair(F, Bc)
        b.Add(w)
        w.SetNetCode(b.FindNet("VCC").GetNetCode())
    z = pn.ZONE(b)
    z.SetLayer(I1)
    z.SetNetCode(nets["VCC"].GetNetCode())
    for x, y in ((2.0, 6.0), (9.0, 6.0), (9.0, 19.0), (2.0, 19.0)):
        z.AppendCorner(V(x, y), -1)
    b.Add(z)
    pn.ZONE_FILLER(b).Fill(b.Zones())
    pn.SaveBoard(str(pcb), b)
    (Path(d) / "synth.kicad_pro").write_text(json.dumps({
        "board": {"design_settings": {"rules": {"min_clearance": 0.1, "min_hole_clearance": 0.1,
                                                "min_hole_to_hole": 0.25}}},
        "meta": {"filename": "synth.kicad_pro", "version": 1},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.1, "track_width": 0.1,
                                      "via_diameter": 0.4, "via_drill": 0.2}], "meta": {"version": 3}}}, indent=1))


def run(d, out, ref, box, *rest):
    cmd = [str(KPY), str(TOOL), "--board", str(d), ref, box, str(Path(d) / out)] + [str(a) for a in rest] \
        + ["--top", "100000", "--spacing", "0"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    p = Path(d) / out
    if r.returncode or not p.exists():
        print(r.stdout[-2000:] + r.stderr[-2000:])
        return None
    return json.loads(p.read_text())


def same(a, b):
    return a is not None and b is not None and a["alts"] == b["alts"] and a["total"] == b["total"] \
        and a["rejected"] == b["rejected"] and a["via_rejected"] == b["via_rejected"]


def in_box(x, y, bx, m):
    return bx[0] - m < x < bx[2] + m and bx[1] - m < y < bx[3] + m


def polygons(d):
    """4. the polygon board: X polygons on In2.Cu and F.Cu, a VCC via off R1's pad rays"""
    print("== polygons: fixed copper of another net on every layer; joins onto a via end at its centre")
    dp = Path(d) / "poly"
    dp.mkdir(exist_ok=True)
    r = subprocess.run([str(KPY), __file__, "--build-poly", str(dp)], capture_output=True, text=True)
    if r.returncode:
        ok(False, "the polygon board builds: " + (r.stdout + r.stderr)[-800:])
        return
    R = ["R1", "6.0,6.0,14.0,12.0", "--step", "0.2", "--end", "SIG", "--join", "VCC", "--no-lanes"]
    ser = run(dp, "R1p_ser.json", *R, "--workers", "1")
    par = run(dp, "R1p_par.json", *R, "--workers", "4")
    bru = run(dp, "R1p_bru.json", *R, "--workers", "4", "--brute")
    ok(ser is not None and ser["total"] > 0, f"R1 on the polygon board: positions found ({ser and ser['total']})")
    ok(same(ser, par) and same(ser, bru), "R1 on the polygon board: parallel = serial = brute force")
    if not ser:
        return
    vr, rj = ser["via_rejected"], ser["rejected"]
    ok(vr.get("polygon X In2.Cu", 0) > 0, f"new vias in the In2.Cu X polygon refused, counted ({vr})")
    ok(rj.get("polygon X F.Cu", 0) > 0, f"positions with a pad on the F.Cu X polygon refused, counted ({rj})")
    m = 0.2 + 0.1 - 1e-6                        # via radius + clearance
    badv = [j["via"] for a in ser["alts"] for j in a["joins"] if j["via"] and in_box(*j["via"], (11.0, 5.5, 14.5, 12.5), m)]
    ok(not badv, f"no alternative's new via within the clearance of the In2.Cu polygon ({badv[:3]})")
    badp = [a["at"] for a in ser["alts"] for p in a["pads"] if a["side"] == "F"
            and p["rect"][2] > 6.0 - 0.1 and p["rect"][0] < 7.6 + 0.1 and p["rect"][3] > 10.4 - 0.1]
    ok(not badp, f"no F.Cu pad within the clearance of the F.Cu polygon ({badp[:3]})")
    badl = [(a["at"], s_) for a in ser["alts"] for j in a["joins"] for s_ in j["segs"] if s_[3] == "F.Cu"
            and s_[0][1] > 10.4 - 0.15 and min(s_[0][0], s_[1][0]) < 7.6 + 0.15 and max(s_[0][0], s_[1][0]) > 6.0 - 0.15
            and max(s_[0][1], s_[1][1]) > 10.4 - 0.15]
    ok(not badl, f"no F.Cu link within the clearance of the F.Cu polygon ({badl[:3]})")
    jv = [(j, a["at"]) for a in ser["alts"] for j in a["joins"] if j["what"].startswith("join via (")]
    off = [(at, j["segs"][-1][1]) for j, at in jv if math.dist(j["segs"][-1][1], (9.6, 11.5)) > 1e-3
           and math.dist(j["segs"][-1][1], (8.0, 18.0)) > 1e-3]
    ok(jv and not off, f"every straight join onto a via ends at its centre ({len(jv)} joins; off: {off[:3]})")


def main():
    keep = sys.argv[sys.argv.index("--keep") + 1] if "--keep" in sys.argv else None
    with tempfile.TemporaryDirectory() as td:
        d = Path(keep or td)
        d.mkdir(parents=True, exist_ok=True)
        r = subprocess.run([str(KPY), __file__, "--build", str(d)], capture_output=True, text=True)
        if r.returncode:
            print(r.stdout[-2000:] + r.stderr[-2000:])
            print("TEST_PARTALTS FAIL: cannot build the synthetic board")
            return 1
        R = ["R1", "6.0,6.0,14.0,12.0", "--step", "0.2", "--end", "SIG", "--join", "VCC", "--no-lanes"]
        U = ["U2", "3.0,8.0,10.0,18.0", "--step", "0.5", "--end", "A", "--join", "VCC,GND",
             "--companion", "C2:1@2", "--creach", "2.0", "--crots", "0,90", "--no-lanes"]
        for name, args in (("R1", R), ("U2+C2", U)):
            ser = run(d, f"{name}_ser.json", *args[:2], *args[2:], "--workers", "1")
            par = run(d, f"{name}_par.json", *args[:2], *args[2:], "--workers", "4")
            bru = run(d, f"{name}_bru.json", *args[:2], *args[2:], "--workers", "4", "--brute")
            ok(ser is not None and ser["total"] > 0, f"{name}: legal positions found ({ser and ser['total']})")
            ok(same(ser, par), f"{name}: parallel (4 workers) = serial")
            ok(same(ser, bru), f"{name}: index = brute force (positions, joins, rejections)")
            if not ser:
                continue
            rej = ser["rejected"]
            for k in ("court", "padcopper"):
                ok(rej.get(k, 0) > 0, f"{name}: the {k} test refuses some positions ({rej.get(k, 0)})")
            ok(rej.get("nojoin", 0) + rej.get("nocompanion", 0) > 0,
               f"{name}: the joins refuse some positions ({rej})")
            bad = [a["at"] for a in ser["alts"] for p in a["pads"] if a["side"] == "F"
                   and p["rect"][0] - 0.05 - 0.1 < 12.0 < p["rect"][2] + 0.05 + 0.1 and p["rect"][3] > 5.0]
            ok(not bad, f"{name}: no F.Cu pad within the clearance of the X track ({bad[:3]})")
            if name == "R1":
                ok(all(a["ends"] and a["ends"][0]["net"] == "SIG" and a["joins"] and a["joins"][0]["net"] == "VCC"
                       and a.get("sig") and a.get("rail") for a in ser["alts"]),
                   "R1: every alternative: SIG an end (sig), VCC a join (rail)")
                kinds = {a["rail"]["what"].split()[0] for a in ser["alts"]}
                ok({"join", "via"} <= kinds, f"R1: both a straight join and a new via are found ({sorted(kinds)})")
            else:
                good = True
                for a in ser["alts"]:
                    c = a["companions"][0] if a["companions"] else None
                    p2 = next(p["rect"] for p in a["pads"] if p["num"] == "2")
                    cx, cy = (p2[0] + p2[2]) / 2, (p2[1] + p2[3]) / 2
                    c1 = c and next(p["rect"] for p in c["pads"] if p["num"] == "1")
                    on_axis = c1 and (abs((c1[0] + c1[2]) / 2 - cx) < 1e-6 or abs((c1[1] + c1[3]) / 2 - cy) < 1e-6)
                    if not (a["ends"] and a["ends"][0]["net"] == "A" and any(j["net"] == "GND" for j in a["joins"])
                            and c and on_axis and c["link"]["segs"]):
                        good = False
                        break
                ok(good, "U2+C2: every alternative: A an end, GND joined, C2 on pad 2's axis with its link")
        polygons(d)
    n = len(FAILS)
    print(f"TEST_PARTALTS {'PASS' if not n else 'FAIL'}: {n} failure(s)")
    return 1 if n else 0


if __name__ == "__main__":
    if "--build-poly" in sys.argv:
        build(sys.argv[sys.argv.index("--build-poly") + 1], poly=True)
        sys.exit(0)
    if "--build" in sys.argv:
        build(sys.argv[sys.argv.index("--build") + 1])
        sys.exit(0)
    sys.exit(main())
