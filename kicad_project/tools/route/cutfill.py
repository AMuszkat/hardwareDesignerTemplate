#!/usr/bin/env python3
"""cutfill.py -- open boxes in the existing zone fills of a SCRATCH COPY, without a refill, and prove it.

    tools/kpy tools/route/cutfill.py COPY_DIR --layers In1.Cu,In6.Cu --box X0,Y0,X1,Y1 [--box ...]
                                     [--prep prep.json] --pro REAL.kicad_pro

Subtracts the union of the boxes (mm; or prep.json's "open" list and "layers") from every filled, non-rule
zone on the named layers, FRACTURES the result, saves, re-copies the real .kicad_pro beside the board (a
pcbnew save writes KiCad's default one), then reloads the saved file and reads every cut fill back.

Exit 0: every cut area survived the save.  Exit 3: a fill came back larger than it was written (the cut
was lost), named.  Exit 2: refused (a copy inside kicad_project/, a missing file).

Why fracture: KiCad stores a zone's fill as fractured outlines (no holes).  A box subtracted from inside
a fill makes a HOLE; SetFilledPolysList() takes it, the save writes the outline only, and the reloaded fill
has neither the box nor the antipads the boolean merged into it.  TRAP (board1 R_LSJ r4 + D151,
2026-12-04): In1/In6 GND read 1713.6 mm2 after the cut and 2112.1 mm2 reloaded -- solid over U1's field,
so two runs (113 min) counted the planes CLOSED that the term opened.  Never refill here either:
a refill floods the voids a round's lifted copper left (route/README, 'Pre-check a terms variant').
gc disabled, references kept, os._exit (the KiCad 10 pcbnew GC segfault)."""
import argparse, gc, json, os, shutil, sys
gc.disable()
import pcbnew

ap = argparse.ArgumentParser()
ap.add_argument("copy")
ap.add_argument("--layers", default="")
ap.add_argument("--box", action="append", default=[])
ap.add_argument("--prep")
ap.add_argument("--pro", required=True)
a = ap.parse_args()
run = os.path.realpath(a.copy)
if "/kicad_project/" in run + "/":
    print("REFUSED: %s is inside kicad_project/ -- cut fills on a scratch copy only" % run); os._exit(2)
pcbs = [f for f in os.listdir(run) if f.endswith(".kicad_pcb")]
if len(pcbs) != 1 or not os.path.isfile(a.pro):
    print("REFUSED: need one .kicad_pcb in %s and the real .kicad_pro (%s)" % (run, a.pro)); os._exit(2)
boxes = [tuple(float(v) for v in b.split(",")) for b in a.box]
layers = [L for L in a.layers.split(",") if L]
if a.prep:
    P = json.load(open(a.prep)); boxes += [tuple(b) for b in P.get("open", [])]; layers += P.get("layers", [])
if not boxes or not layers:
    print("REFUSED: no --box/--layers (or prep.json open/layers)"); os._exit(2)
FM = pcbnew.FromMM
f = os.path.join(run, pcbs[0]); b = pcbnew.LoadBoard(f); keep = [b]
cut = pcbnew.SHAPE_POLY_SET()
for x0, y0, x1, y1 in boxes:
    box = pcbnew.SHAPE_POLY_SET(); box.NewOutline()
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)): box.Append(FM(x), FM(y))
    cut.BooleanAdd(box); keep.append(box)
cut.Simplify()
print("cut %.3f mm2 in %d outline(s) on %s" % (cut.Area() / 1e12, cut.OutlineCount(), ",".join(layers)), flush=True)
want = {}
for z in b.Zones():
    keep.append(z)
    if z.GetIsRuleArea(): continue
    for L in layers:
        lid = b.GetLayerID(L)
        if not z.IsOnLayer(lid) or not z.HasFilledPolysForLayer(lid): continue
        sp = pcbnew.SHAPE_POLY_SET(z.GetFilledPolysList(lid)); a0 = sp.Area()
        sp.BooleanSubtract(cut); sp.Fracture(); keep.append(sp)
        if sp.Area() != a0:
            z.SetFilledPolysList(lid, sp)
            want[(z.m_Uuid.AsString(), L)] = (z.GetNetname().rsplit("/", 1)[-1], a0 / 1e12, sp.Area() / 1e12)
for (u, L), (n, a0, a1) in want.items():
    print("  %-8s %-22s %9.3f -> %9.3f mm2" % (L, n, a0, a1), flush=True)
pcbnew.SaveBoard(f, b)
shutil.copy(a.pro, os.path.join(run, os.path.splitext(pcbs[0])[0] + ".kicad_pro"))
b2 = pcbnew.LoadBoard(f); keep.append(b2); bad = []
for z in b2.Zones():
    keep.append(z)
    for L in layers:
        k = (z.m_Uuid.AsString(), L)
        if k not in want: continue
        got = z.GetFilledPolysList(b2.GetLayerID(L)).Area() / 1e12
        if got > want[k][2] + 0.01: bad.append("%s %s: wrote %.3f, read back %.3f mm2" % (L, want[k][0], want[k][2], got))
if bad:
    print("CUTFILL FAIL: %d fill(s) lost their cut on save:\n  " % len(bad) + "\n  ".join(bad), flush=True); os._exit(3)
print("CUTFILL OK: %d fill(s) cut, saved, read back; .kicad_pro re-copied" % len(want), flush=True)
os._exit(0)
