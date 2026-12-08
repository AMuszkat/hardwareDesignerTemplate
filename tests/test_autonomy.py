#!/usr/bin/env python3
"""
The autonomy switch (`bin/autonomy`, kicad_project/tools/session/autonomy.py): how far the sessions
go without the user, and when they stop for the user.

    python3 tests/test_autonomy.py

A temp kicad_project/ with the session scripts copied in.  What must hold:

  * no autonomy.json: ON, attempts 3, extensions 2, and both session briefs say so -- the board's
    that it never stops for the user, concept's that the cap is where it does;
  * `off` writes the file, the briefs say OFF, and `extensions` reads 0 for the budget tool
    (every extension the user's grant again); `on` brings it back;
  * `attempts N` and `extensions N` inside their limits are kept, outside them refused, and the
    file is untouched by a refusal;
  * a corrupt file, or a value of the wrong type, reads as the default, and the brief still exits
    0 (a hook must never stop a session);
  * relay.py brief without autonomy.py beside it still runs (an older copy of the scripts);
  * the concept wall refuses a hand edit of autonomy.json.

Last line: PASS / FAIL, as every tests/test_*.py prints.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SESSION = ROOT / "kicad_project" / "tools" / "session"
BAD = []


def expect(what, ok):
    if not ok:
        BAD.append(what)


def env():
    e = {k: v for k, v in os.environ.items() if k not in ("HW_BOARD", "CLAUDE_ENV_FILE")}
    return dict(e, HW_BOARD="board1")


def auto(kp, *a):
    r = subprocess.run([sys.executable, str(kp / "tools" / "session" / "autonomy.py"), *a],
                       capture_output=True, text=True, env=env(), cwd=str(kp), timeout=30)
    return r.returncode, (r.stdout + r.stderr).strip()


def brief(kp, side):
    r = subprocess.run([sys.executable, str(kp / "tools" / "session" / "relay.py"), "brief", side],
                       input=json.dumps({"session_id": "S", "source": "startup"}), capture_output=True,
                       text=True, env=env(), cwd=str(kp), timeout=30)
    return r.returncode, [l for l in r.stdout.splitlines() if l.startswith("[autonomy]")], r.stdout


def extensions(kp):
    r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import autonomy; "
                        "print(autonomy.extensions(), autonomy.attempts(), autonomy.enabled())",
                        str(kp / "tools" / "session")], capture_output=True, text=True, timeout=30)
    return r.stdout.strip()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="autonomy-"))
    try:
        kp = tmp / "kicad_project"
        (kp / "tools" / "session").mkdir(parents=True)
        for f in ("relay.py", "review.py", "autonomy.py", "wall.py"):
            shutil.copy(SESSION / f, kp / "tools" / "session")
        shutil.copy(SESSION.parent / "boardsel.py", kp / "tools")
        (kp / "project.json").write_text(json.dumps({"project": "T", "concept_session": "T_Concept",
                                                     "board_session_prefix": "T_Kicad_"}))
        (kp / "board1_main").mkdir()
        f = kp / "autonomy.json"

        # no file: on, 3, 2
        expect("no file: get enabled true", auto(kp, "get", "enabled") == (0, "true"))
        expect(f"no file: 2 3 True ({extensions(kp)})", extensions(kp) == "2 3 True")
        rc, out = auto(kp, "status")
        expect(f"status, no file: {out}", rc == 0 and "autonomy:   ON" in out and "missing: the default" in out)
        rc, ln, _ = brief(kp, "board")
        expect(f"board brief, no file: {ln}", rc == 0 and len(ln) == 1 and "Autonomy is ON" in ln[0]
               and "NEVER end a turn to ask the user" in ln[0] and "CONCEPT" in ln[0]
               and "never run it" in ln[0])
        rc, ln, _ = brief(kp, "concept")
        expect(f"concept brief, no file: {ln}", rc == 0 and len(ln) == 1 and "Autonomy is ON" in ln[0]
               and "THE CAP" in ln[0] and "answer number 3" in ln[0] and "push" in ln[0])
        expect("no file written by reading", not f.exists())

        # off, and back
        rc, out = auto(kp, "off")
        expect(f"off: {out}", rc == 0 and "autonomy OFF" in out and json.loads(f.read_text())["enabled"] is False)
        expect(f"off: the budget tool gets 0 ({extensions(kp)})", extensions(kp) == "0 3 False")
        for side in ("board", "concept"):
            rc, ln, _ = brief(kp, side)
            expect(f"{side} brief, off: {ln}", rc == 0 and len(ln) == 1 and "Autonomy is OFF" in ln[0]
                   and "NEVER end a turn" not in ln[0])
        rc, out = auto(kp, "on")
        expect(f"on: {out}", rc == 0 and "autonomy ON" in out and extensions(kp) == "2 3 True")

        # the caps
        rc, out = auto(kp, "attempts", "4")
        expect(f"attempts 4: {out}", rc == 0 and auto(kp, "get", "attempts") == (0, "4"))
        rc, out = auto(kp, "extensions", "0")
        expect(f"extensions 0: {out}", rc == 0 and extensions(kp) == "0 4 True")
        before = f.read_text()
        for a in (("attempts", "1"), ("attempts", "10"), ("extensions", "7"), ("attempts", "x"), ("attempts",)):
            rc, out = auto(kp, *a)
            expect(f"{a} is refused ({rc})", rc != 0)
        expect("a refusal leaves the file alone", f.read_text() == before)
        rc, ln, _ = brief(kp, "concept")
        expect(f"concept brief names the new cap: {ln}", rc == 0 and ln and "answer number 4" in ln[0])

        # corrupt, wrong types
        f.write_text("{not json")
        expect(f"corrupt file: the default ({extensions(kp)})", extensions(kp) == "2 3 True")
        rc, ln, _ = brief(kp, "board")
        expect("corrupt file: the brief still runs, ON", rc == 0 and ln and "Autonomy is ON" in ln[0])
        f.write_text(json.dumps({"enabled": "no", "attempts": True, "extensions": 99}))
        expect(f"wrong types: the default ({extensions(kp)})", extensions(kp) == "2 3 True")
        f.unlink()

        # an older copy of the scripts
        (kp / "tools" / "session" / "autonomy.py").rename(kp / "tools" / "session" / "autonomy.py.off")
        rc, ln, out = brief(kp, "board")
        expect(f"brief without autonomy.py: exit {rc}, no autonomy line", rc == 0 and not ln and "[relay]" in out)
        (kp / "tools" / "session" / "autonomy.py.off").rename(kp / "tools" / "session" / "autonomy.py")

        # the concept wall
        r = subprocess.run([sys.executable, str(kp / "tools" / "session" / "wall.py"), "concept"],
                           input=json.dumps({"tool_name": "Write", "cwd": str(tmp),
                                             "tool_input": {"file_path": str(f)}}),
                           capture_output=True, text=True, env=env(), cwd=str(tmp), timeout=30)
        said = r.stdout + r.stderr
        expect(f"the wall refuses a hand edit of autonomy.json (exit {r.returncode}: {said[:200]})",
               (r.returncode == 2 or '"deny"' in said or "block" in said.lower()) and "bin/autonomy" in said)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if BAD:
        for b in BAD:
            print("  BAD  " + b)
        print(f"FAIL: autonomy switch: {len(BAD)} case(s)")
        return 1
    print("PASS: autonomy switch: default on (attempts 3, extensions 2), off, the caps and their limits, a corrupt "
          "file, the briefs, the wall")
    return 0


if __name__ == "__main__":
    sys.exit(main())
