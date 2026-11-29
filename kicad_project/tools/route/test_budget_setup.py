#!/usr/bin/env python3
"""A router run that ended in its set-up searched nothing: no run, no round, none of the epoch's FREE.

    python3 tools/route/test_budget_setup.py        # OK, exit 0

Standard library only.  The case it was written for: board1 R_U1Wd, 2026-11-29 -- 21 alone-net
pre-checks in one bgwait --group job crashed in netgroup's set-up (--only by short name, the spec
keyed by full name), 8 s each, and the ledger charged them 3 rounds: R_U1W 1 of 4 to 4 of 4.
"""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import budget as B  # noqa: E402

NOW = time.time()
SET = B.SETUP + ": the run's output says why)"
BLK = "blocked (exit 4) at leg 1 before its negotiation: X shut in"


def ev(i, kind, t, **kw):
    return dict(dict(id=i, kind=kind, name=kw.pop("name", "G"), epoch=kw.pop("epoch", 1), t=t, s=kw.pop("s", 0.0)), **kw)


def job(n_setup=0, n_blocked=0, n_run=0, s_setup=8.0):
    es = [ev(1, "job", NOW - 900, s=60.0, jid="j1")]
    for k in range(n_setup):
        es.append(ev(len(es) + 1, "run", NOW - 899, s=s_setup, job="j1", free="nothing was negotiated", result=SET))
    for k in range(n_blocked):
        es.append(ev(len(es) + 1, "run", NOW - 899, s=20.0, job="j1", free="nothing was negotiated", result=BLK))
    for k in range(n_run):
        es.append(ev(len(es) + 1, "run", NOW - 899, s=50.0, job="j1", result="plan written"))
    return dict(names=["G"], nets=["A", "B"], tier="C", basis="", epoch=1, events=es, walls=[])


class SetUp(unittest.TestCase):
    def test_runs_that_crashed_in_set_up_are_no_round(self):
        t = B.tally(job(n_setup=21), NOW)
        self.assertEqual((t["rounds"], t["free"]), (0, 0))

    def test_they_take_none_of_the_free_runs(self):
        """21 set-up stops and 3 blocked pre-checks: the three are the epoch's FREE, no round"""
        self.assertEqual(B.tally(job(n_setup=21, n_blocked=3), NOW)["rounds"], 0)

    def test_the_runs_beside_them_are_still_a_round(self):
        self.assertEqual(B.tally(job(n_setup=21, n_run=5), NOW)["rounds"], 1)

    def test_a_blocked_pre_check_is_not_a_set_up_stop(self):
        """it searched: a FREE run, and past FREE a round"""
        self.assertEqual(B.tally(job(n_blocked=4), NOW)["rounds"], 1)

    def test_a_long_set_up_is_a_free_run_not_a_void_one(self):
        self.assertFalse(B.setup_only(job(n_setup=1, s_setup=B.SETUP_S + 1)["events"][1]))
        self.assertEqual(B.tally(job(n_setup=4, s_setup=B.SETUP_S + 1), NOW)["rounds"], 1)


if __name__ == "__main__":
    unittest.main()
