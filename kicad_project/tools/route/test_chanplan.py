#!/usr/bin/env python3
"""chanplan.py on synthetic buses, seconds each:  python3 tools/route/test_chanplan.py

A two-net bus whose ends are swapped (a forced inversion) is infeasible on one layer; a swap
group, a second layer, a priced term or a relaxed window each resolves it as the model says; a
capacity cut binds; the min-cost relaxation picks the cheaper of two closing terms; an escape
check's no-good moves a net to another site; a time limit is never reported as infeasible."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chanplan as CP  # noqa: E402


def base():
    """Two nets from part a (x 0) to part b (x 10), ends in opposite order: a forced inversion
    on F.Cu if both stay on top.  No inner run is possible until a test adds sites."""
    return {
        "layers": {"F.Cu": {"ps_mm": 6.0, "z": 0.0}, "In1.Cu": {"ps_mm": 7.0, "z": 0.2},
                   "In2.Cu": {"ps_mm": 7.0, "z": 0.4}},
        "via_ps_mm": 7.0,
        "max_vias": 2,
        "parts": {"a": {"pad_layer": "F.Cu", "edge": 1.0, "field": [-1, -1, 1, 2]},
                  "b": {"pad_layer": "F.Cu", "edge": 9.0, "field": [9, -1, 11, 2]}},
        "cuts": [{"name": "mid", "x": 5.0}],
        "sites": {},
        "nets": {
            "N1": {"width": 1, "direct": True, "layers": [], "a": {"pad": [0.0, 0.0]}, "b": {"pad": [10.0, 1.0]}},
            "N2": {"width": 1, "direct": True, "layers": [], "a": {"pad": [0.0, 1.0]}, "b": {"pad": [10.0, 0.0]}},
        },
        "terms": {},
    }


def add_inner(S, net, layer="In1.Cu", requires=None):
    """Give net a via site at each end, into the channel, on one inner layer."""
    n = S["nets"][net]
    ya, yb = n["a"]["pad"][1], n["b"]["pad"][1]
    S["sites"][f"{net}a"] = {"xy": [2.0, ya], "layers": [layer]}
    S["sites"][f"{net}b"] = {"xy": [8.0, yb], "layers": [layer]}
    n["a"]["sites"], n["b"]["sites"] = [f"{net}a"], [f"{net}b"]
    n["layers"] = [layer]
    if requires:
        S["layers"][layer]["requires"] = requires


def run(S, *args):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "in.json"
        p.write_text(json.dumps(S))
        rc = CP.main([str(p), "--out", d, "--time", "20", "--workers", "4", "--quiet", *args])
        R = json.loads((Path(d) / "result.json").read_text()) if (Path(d) / "result.json").exists() else None
    return rc, R


def var(R):
    return next(iter(R["variants"].values()))


class T(unittest.TestCase):
    def test_forced_inversion_one_layer(self):
        rc, R = run(base())
        self.assertEqual(rc, 3, R)          # NO_RELAXATION: no term could help
        self.assertEqual(var(R)["status"], "NO_RELAXATION")

    def test_same_order_is_a_plan(self):
        S = base()
        S["nets"]["N2"]["b"]["pad"] = [10.0, 2.0]
        rc, R = run(S)
        self.assertEqual(rc, 0, R)
        self.assertEqual(var(R)["plan"]["order"]["mid"]["F.Cu"], ["N1", "N2"])

    def test_swap_group_resolves(self):
        S = base()
        for n, sl in (("N1", "P"), ("N2", "Q")):
            S["nets"][n]["home"] = sl
            del S["nets"][n]["b"]
        S["swap_groups"] = {"byte": {"nets": ["N1", "N2"], "requires": "swaps",
                                     "slots": {"P": {"pad": [10.0, 1.0]}, "Q": {"pad": [10.0, 0.0]}}}}
        S["terms"] = {"swaps": {"granted": True}}
        rc, R = run(S)
        self.assertEqual(rc, 0, R)
        P = var(R)["plan"]["nets"]
        self.assertEqual((P["N1"]["slot"], P["N2"]["slot"]), ("Q", "P"))
        S["terms"] = {"swaps": {"cost": 3}}            # priced, not granted: the relaxation names it
        rc, R = run(S)
        self.assertEqual(rc, 2, R)
        self.assertEqual([t["term"] for t in var(R)["relaxation"]], ["swaps"])
        self.assertEqual(var(R)["core"], ["swaps"])

    def test_second_layer_resolves(self):
        S = base()
        add_inner(S, "N2")
        rc, R = run(S)
        self.assertEqual(rc, 0, R)
        P = var(R)["plan"]["nets"]
        self.assertEqual(P["N2"]["layers"], ["In1.Cu"])
        self.assertEqual(P["N2"]["vias"], 2)
        self.assertEqual(P["N1"]["kind"], "direct")

    def test_channel_via_end_is_not_an_inversion(self):
        # N1 spans edge to edge at y 0; N2 starts at a channel point (4, -0.5), north of N1's line,
        # and ends south of it at b.  N1 may bend north of that end: no forced inversion, although
        # the straight lines cross.  Started beyond edge a, north of N1, it is one (real at both edges).
        S = base()
        S["nets"]["N1"]["b"]["pad"] = [10.0, 0.0]
        S["nets"]["N2"] = {"width": 1, "layers": ["F.Cu"], "a": {"pad": [4.0, -0.5]},
                           "b": {"pad": [10.0, 1.0]}, "direct": True}
        S["cuts"] = [{"name": "c3", "x": 3.0}, {"name": "c5", "x": 5.0}, {"name": "c7", "x": 7.0}]
        rc, R = run(S)
        self.assertEqual(rc, 0, R)
        S["nets"]["N2"]["a"]["pad"] = [0.0, -0.5]       # now it crosses edge a north of N1: real at both
        rc, R = run(S)
        self.assertEqual(rc, 3, R)

    def test_capacity_cut(self):
        S = base()
        S["nets"]["N2"]["b"]["pad"] = [10.0, 2.0]
        S["nets"]["N3"] = {"width": 2, "direct": True, "layers": [], "a": {"pad": [0.0, 3.0]},
                           "b": {"pad": [10.0, 3.0]}}
        S["cuts"][0]["cap"] = {"F.Cu": 3}
        rc, R = run(S)
        self.assertEqual(rc, 3, R)          # 1 + 1 + 2 units on a 3-unit cut, no other layer
        add_inner(S, "N3", "In2.Cu")
        rc, R = run(S)
        self.assertEqual(rc, 0, R)
        self.assertEqual(var(R)["plan"]["nets"]["N3"]["layers"], ["In2.Cu"])

    def test_capacity_counts_site_blocks(self):
        S = base()
        S["nets"]["N2"]["b"]["pad"] = [10.0, 2.0]
        add_inner(S, "N2")
        S["nets"]["N2"]["direct"] = False
        S["sites"]["N2a"]["blocks"] = {"mid": {"F.Cu": 1}}
        S["cuts"][0]["cap"] = {"F.Cu": 1}
        rc, R = run(S)
        self.assertEqual(rc, 3, R)          # N1 on top + N2's via blocking one lane at the cut
        S["cuts"][0]["cap"] = {"F.Cu": 2}
        self.assertEqual(run(S)[0], 0)

    def test_binding_delay_window(self):
        S = base()
        S["nets"]["N1"]["b"]["pad"] = [10.0, 0.0]
        S["nets"]["N2"]["b"]["pad"] = [10.0, 2.0]
        S["nets"]["N1"]["pkg_ps"] = 5.0
        # N1 direct: 10 mm on top = 60 ps + 5 = 65; REF N2: 10.414 mm = 62.49 ps;
        # window: N1 <= D(N2) + 2 with 62.49 <= D <= 62.6: 65 > 64.6
        S["windows"] = [{"nets": ["N1"], "ref": "N2", "pm": 2.0, "ref_max": 62.6}]
        rc, R = run(S)
        self.assertEqual(rc, 3, R)
        S["windows"][0]["ref_max"] = 63.0           # the ref may be tuned up to 63: 65 <= 65
        rc, R = run(S)
        self.assertEqual(rc, 0, R)
        self.assertAlmostEqual(var(R)["plan"]["nets"]["N1"]["delay_lb_ps"], 65.0, places=2)
        S["windows"][0]["ref_max"] = 62.6
        S["windows"][0]["relax"] = [{"requires": "slower", "pm": 5.0}]
        S["terms"] = {"slower": {"cost": 4}}
        rc, R = run(S)
        self.assertEqual(rc, 2, R)
        self.assertEqual([t["term"] for t in var(R)["relaxation"]], ["slower"])

    def test_min_cost_picks_cheaper(self):
        S = base()
        for n, sl in (("N1", "P"), ("N2", "Q")):
            S["nets"][n]["home"] = sl
            del S["nets"][n]["b"]
        S["swap_groups"] = {"byte": {"nets": ["N1", "N2"], "requires": "swaps",
                                     "slots": {"P": {"pad": [10.0, 1.0]}, "Q": {"pad": [10.0, 0.0]}}}}
        S["nets"]["N2"]["layers"] = ["In1.Cu"]
        S["layers"]["In1.Cu"]["requires"] = "extra_layer"
        S["sites"] = {"a2": {"xy": [2.0, 1.0]}, "bQ": {"xy": [8.0, 0.0]}, "bP": {"xy": [8.0, 1.0]}}
        S["nets"]["N2"]["a"]["sites"] = ["a2"]
        S["swap_groups"]["byte"]["slots"]["Q"]["sites"] = ["bQ"]
        S["swap_groups"]["byte"]["slots"]["P"]["sites"] = ["bP"]
        for cheap, dear in (("extra_layer", "swaps"), ("swaps", "extra_layer")):
            S["terms"] = {cheap: {"cost": 2}, dear: {"cost": 5}}
            rc, R = run(S)
            self.assertEqual(rc, 2, R)
            self.assertEqual([t["term"] for t in var(R)["relaxation"]], [cheap])
            self.assertEqual(sorted(var(R)["core"]), ["extra_layer", "swaps"])

    def test_via_term_per_net(self):
        S = base()
        add_inner(S, "N2")
        S["max_vias"] = 1
        S["via_term"] = "via"
        S["terms"] = {"via": {"cost": 7}}
        rc, R = run(S)
        self.assertEqual(rc, 2, R)
        self.assertEqual([t["term"] for t in var(R)["relaxation"]], ["via:N2"])

    def test_variants_solved_per_value(self):
        S = base()
        add_inner(S, "N2")
        S["windows"] = [{"nets": ["N2"], "abs_max": 66.0}]
        S["variants"] = [{"name": "dx0"}, {"name": "dx-1", "shift": {"b": [-1.0, 0.0]}, "requires": "move"}]
        S["terms"] = {"move": {"granted": True}}
        rc, R = run(S)
        self.assertEqual(rc, 0, R)
        self.assertEqual(R["variants"]["dx0"]["status"], "NO_RELAXATION")
        self.assertEqual(R["variants"]["dx-1"]["status"], "PLAN")
        self.assertEqual(R["best_variant"], "dx-1")

    def test_escape_check_cuts(self):
        """Site s1 sits inside a closed ring of obstacles at part a; the check proves it short,
        the no-good leaves only s2, which costs a term."""
        S = base()
        S["nets"]["N2"]["b"]["pad"] = [10.0, 2.0]
        ring = [[0.5 + 0.4 * i, 0.0] for i in range(-2, 3)] + [[0.5 + 0.4 * i, 1.6] for i in range(-2, 3)] + \
               [[-0.3, 0.4], [-0.3, 0.8], [-0.3, 1.2], [1.3, 0.4], [1.3, 0.8], [1.3, 1.2]]
        S["sites"] = {"s1": {"xy": [0.5, 0.8], "part": "a"}, "s2": {"xy": [3.0, 0.8], "part": "a", "requires": "far"},
                      "sb": {"xy": [9.5, 2.0], "part": "b"}}
        n = S["nets"]["N2"]
        n.update({"direct": False, "layers": ["In1.Cu"]})
        n["a"]["sites"], n["b"]["sites"] = ["s1", "s2"], ["sb"]
        S["windows"] = [{"nets": ["N2"], "abs_max": 200}]
        S["terms"] = {"far": {"cost": 1}}
        S["checks"] = [{"type": "escape", "part": "a", "layer": "In1.Cu", "obstacles": ring,
                        "width": 0.1, "clearance": 0.1, "pad": 0.3, "drill": 0.15, "nfp": True}]
        rc, R = run(S)
        self.assertEqual(rc, 2, R)          # s1 checked short at the baseline; s2 needs `far`
        self.assertEqual([t["term"] for t in var(R)["relaxation"]], ["far"])
        self.assertEqual(var(R)["plan"]["nets"]["N2"]["sites"][0], "s2")
        self.assertTrue(var(R)["cuts"] and var(R)["cuts"][0]["nogood"][0][1] == "s1")

    def test_conflict_group_at_most_one(self):
        S = base()
        S["nets"]["N2"]["b"]["pad"] = [10.0, 2.0]
        for n in ("N1", "N2"):
            add_inner(S, n)
            S["nets"][n]["direct"] = False
        S["sites"]["X"] = {"xy": [2.0, 5.0], "layers": ["In1.Cu"]}
        self.assertEqual(run(S)[0], 0)
        S["conflicts"] = [["N1a", "N2a", "X"]]      # one grid node: at most one of the three used
        self.assertEqual(run(S)[0], 3)

    def test_cost_picks_the_plan_nearest_today(self):
        """A net's `cost` (a layer, a site, a slot off today's) is what the baseline minimises."""
        S = base()
        S["nets"]["N2"]["b"]["pad"] = [10.0, 2.0]
        for n in ("N1", "N2"):
            add_inner(S, n)
            for e in "ab":
                S["sites"][f"{n}{e}"]["layers"] = ["In1.Cu", "In2.Cu"]
            S["nets"][n]["layers"] = ["In1.Cu", "In2.Cu"]
            S["nets"][n]["direct"] = False
        S["nets"]["N1"]["cost"] = {"layer": {"In2.Cu": 1}}
        self.assertEqual(var(run(S)[1])["plan"]["nets"]["N1"]["layers"], ["In1.Cu"])   # both ways
        S["nets"]["N1"]["cost"] = {"layer": {"In1.Cu": 1}}      # N1 is laid on In2 today
        rc, R = run(S)
        self.assertEqual(rc, 0, R)
        v = var(R)
        self.assertEqual(v["plan"]["nets"]["N1"]["layers"], ["In2.Cu"])
        self.assertEqual(v["cost"], 0)
        self.assertTrue(v["cost_proven_least"])

    def test_unknown_is_not_infeasible(self):
        """A solve stopped by its time limit is UNKNOWN (exit 4), never INFEASIBLE."""
        S = base()
        orig = CP.Model.solve

        def stopped(self, *a, **k):
            sv, st, dt = orig(self, *a, **k)
            return sv, CP.cp_model.UNKNOWN, dt
        CP.Model.solve = stopped
        try:
            rc, R = run(S)
        finally:
            CP.Model.solve = orig
        self.assertEqual(rc, 4, R)
        self.assertEqual(var(R)["status"], "UNKNOWN")
        # and a real time limit on a feasible, larger instance: a plan or UNKNOWN, nothing else
        S = big_feasible()
        rc, R = run(S, "--time", "0.001", "--workers", "1")
        self.assertIn(rc, (0, 4), R)
        self.assertEqual(CP.overall(["UNKNOWN", "RELAXED"]), "UNKNOWN")
        self.assertEqual(CP.overall(["NO_RELAXATION", "UNKNOWN"]), "UNKNOWN")


def big_feasible(n=42):
    """Each block of three reversed: three layers carry it (F, In1, In2), two do not."""
    def j(i):
        return 3 * (i // 3) + 2 - i % 3
    S = base()
    S["nets"] = {}
    for i in range(n):
        S["nets"][f"M{i}"] = {"width": 1, "direct": True, "layers": ["In1.Cu", "In2.Cu"],
                              "a": {"pad": [0.0, i * 0.5], "sites": [f"a{i}"]},
                              "b": {"pad": [10.0, j(i) * 0.5], "sites": [f"b{i}"]}}
        S["sites"][f"a{i}"] = {"xy": [2.0, i * 0.5]}
        S["sites"][f"b{i}"] = {"xy": [8.0, j(i) * 0.5]}
    return S


if __name__ == "__main__":
    unittest.main(verbosity=2)
