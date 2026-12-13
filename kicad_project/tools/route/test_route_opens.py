#!/usr/bin/env python3
"""Tests for two of `route.py check`'s gates, on a synthetic board (KiCad's pcbnew; no kicad-cli, no budget):

    tools/kpy tools/route/test_route_opens.py          (or: tools/kpy -m pytest tools/route/test_route_opens.py)

The board is built in a temporary folder OUTSIDE kicad_project/ (TMPDIR picks where): /N1's two pads
joined by one F.Cu track, /N2's two pads open, and three vias of /L, each linked to its own pad.

  test_rip_opens_fails      a plan that rips /N1's track: opens_gate fails "/N1 joined before" and
                            leaves /N2 (open before) alone -- the total open count would read 1 -> 2.
  test_declared_opens       the same plan naming /N1 in "opens" with its reason: no failure, the
                            reason printed; a declared net the plan does not open is printed to delete.
  test_opens_needs_reason   an "opens" entry without "why" is refused.
  test_declared_bent_shape  three declared vias (vialink.audit with them as exceptions): the
                            once-bent link (axial + 45) passes, a link of three pieces fails, a
                            two-piece link off the pad's centre line fails (board1 R_LSJ joint1:
                            BOOT_MODE1 R6.1, three pieces, passed `check` as declared).
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
NAME = "synth"

# the vias of /L and their links (pad centre, via, the link's points pad -> via)
LINKS = {
    "P5": ((10, 22), (12, 23), [(10, 22), (11, 22), (12, 23)]),                     # axial + 45: the once-bent link
    "P6": ((16, 22), (18.5, 23), [(16, 22), (16.5, 22), (17.5, 23), (18.5, 23)]),   # 0, 45, 0: three pieces
    "P7": ((22, 22), (24, 23), [(22, 22.2), (23, 22.2), (23.8, 23)]),              # axial 0.2 off the pad's centre
}


def build(d):
    """The synthetic board in folder d; returns its .kicad_pcb path."""
    import pcbnew as pn
    FM = pn.FromMM
    pcb = Path(d) / f"{NAME}.kicad_pcb"
    b = pn.NewBoard(str(pcb))
    F, Bk, E = b.GetLayerID("F.Cu"), b.GetLayerID("B.Cu"), b.GetLayerID("Edge.Cuts")
    nets = {}
    for n in ("/N1", "/N2", "/L"):
        nets[n] = pn.NETINFO_ITEM(b, n)
        b.Add(nets[n])
    r = pn.PCB_SHAPE(b)
    r.SetShape(pn.SHAPE_T_RECT)
    r.SetStart(pn.VECTOR2I(FM(0), FM(0)))
    r.SetEnd(pn.VECTOR2I(FM(30), FM(30)))
    r.SetLayer(E)
    r.SetWidth(FM(0.1))
    b.Add(r)
    parts = [("P1", (10, 10), "/N1"), ("P2", (20, 10), "/N1"), ("P3", (10, 16), "/N2"), ("P4", (20, 16), "/N2")]
    parts += [(ref, c, "/L") for ref, (c, _v, _l) in LINKS.items()]
    parts += [("P8", (5, 26), "/L")]              # /L's far pad: each via's own net has a second pad
    for ref, (x, y), net in parts:
        fp = pn.FOOTPRINT(b)
        fp.SetReference(ref)
        fp.SetPosition(pn.VECTOR2I(FM(x), FM(y)))
        b.Add(fp)
        p = pn.PAD(fp)
        p.SetNumber("1")
        p.SetAttribute(pn.PAD_ATTRIB_SMD)
        p.SetLayerSet(p.SMDMask())
        p.SetShape(pn.PADSTACK.ALL_LAYERS, pn.PAD_SHAPE_RECTANGLE)
        p.SetSize(pn.PADSTACK.ALL_LAYERS, pn.VECTOR2I(FM(0.6), FM(0.6)))
        fp.Add(p)
        p.SetPosition(pn.VECTOR2I(FM(x), FM(y)))
        p.SetNet(nets[net])

    def seg(a, e, net, w=0.15):
        t = pn.PCB_TRACK(b)
        t.SetStart(pn.VECTOR2I(FM(a[0]), FM(a[1])))
        t.SetEnd(pn.VECTOR2I(FM(e[0]), FM(e[1])))
        t.SetWidth(FM(w))
        t.SetLayer(F)
        b.Add(t)
        t.SetNet(nets[net])
    seg((10, 10), (20, 10), "/N1")
    for _c, v_at, pts in LINKS.values():
        for a, e in zip(pts, pts[1:]):
            seg(a, e, "/L")
        v = pn.PCB_VIA(b)
        v.SetPosition(pn.VECTOR2I(FM(v_at[0]), FM(v_at[1])))
        v.SetWidth(FM(0.45))
        v.SetDrill(FM(0.2))
        v.SetLayerPair(F, Bk)
        b.Add(v)
        v.SetNet(nets["/L"])
    pn.SaveBoard(str(pcb), b)
    return pcb


RIP = {"group": "T9", "why": "test: rip /N1's only track",
       "rips": [{"net": "/N1", "layer": "F.Cu", "pts": [[10, 10], [20, 10]]}]}


def boards(d, plan):
    """(before, with the plan) as route.py check builds them: the board, and a copy with the plan written."""
    import route as RT
    B = RT.RBoard(Path(d))
    S = RT.RBoard(Path(d))
    S.write_plan(plan)
    return RT, B, S


def _run(plan):
    d = tempfile.mkdtemp(prefix="route_opens_")
    try:
        build(d)
        RT, B, S = boards(d, plan)
        return RT.opens_gate(plan, RT.net_opens(B.b), RT.net_opens(S.b))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_rip_opens_fails():
    notes, bad = _run(RIP)
    assert len(bad) == 1 and "opens N1" in bad[0] and "joined before" in bad[0], (notes, bad)
    assert not any("N2" in b for b in bad), bad


def test_declared_opens():
    plan = dict(RIP, opens=[{"net": "/N1", "why": "test: re-laid by the next group"},
                            {"net": "N2", "why": "test: open before, not opened here"}])
    notes, bad = _run(plan)
    assert not bad, bad
    assert any(n.startswith("OPENS N1") and "re-laid by the next group" in n for n in notes), notes
    assert any("N2 declared but not opened" in n for n in notes), notes


def test_opens_needs_reason():
    try:
        _run(dict(RIP, opens=[{"net": "/N1"}]))
    except SystemExit:
        return
    raise AssertionError("an \"opens\" entry without a reason was taken")


def test_declared_bent_shape():
    import pcbnew as pn
    d = tempfile.mkdtemp(prefix="route_bent_")
    try:
        build(d)
        RT, B, _S = boards(d, {"group": "T9"})
        import vialink as VL
        exc = [{"via": list(v), "why": f"test {ref}"} for ref, (_c, v, _l) in LINKS.items()]
        sites, _st = VL.audit(B.b, 0.1, exc)
        decl = {s["pad"]: s for s in sites if "declared" in s}
        assert set(decl) == {"P5.1", "P6.1", "P7.1"}, sites
        assert all(s["kind"] == "via-angle" for s in decl.values()), decl
        assert not VL.live(sites), "the declaration lifts all three in vialink, the hole this closes"
        f = RT.declared_bent_faults(B, VL, sites)
        by_pad = {k[3]: v for k, v in f.items()}
        assert "P5.1" not in by_pad, by_pad
        assert by_pad.get("P6.1", "").startswith("3 pieces"), by_pad
        assert "off the pad's centre" in by_pad.get("P7.1", ""), by_pad
        _ = pn
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    fails = 0
    for name, fn in [(k, v) for k, v in dict(globals()).items() if k.startswith("test_")]:
        try:
            fn()
            print(f"PASS {name}")
        except AssertionError as e:
            fails += 1
            print(f"FAIL {name}: {str(e)[-2500:]}")
    sys.exit(1 if fails else 0)
