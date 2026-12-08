#!/usr/bin/env python3
"""
The autonomy switch: how far the sessions go without the user, and when they stop for the user.

    tools/session/autonomy.py status                  # the switch, the caps, and who asks whom
    tools/session/autonomy.py on | off                # the switch (ON is the default)
    tools/session/autonomy.py attempts N              # the cap: answers on one problem before the user is asked
    tools/session/autonomy.py extensions N            # count windows a spent group may add by itself, per window
    tools/session/autonomy.py get enabled|attempts|extensions     # one value (for tools, scripts)
    tools/session/autonomy.py brief concept|board     # the session-start lines (relay.py brief)

(from the repo root: `bin/autonomy status|on|off|attempts N|extensions N`.)

ON (the default, and what a missing file means):

  the board     never ends a turn to ask the user and never hands the user a command to run.
                What is its own to choose (its copper, its tools, a move the handoff allows) it
                chooses on its own recommendation and logs.  Everything else is a question to the
                CONCEPT session (QUESTIONS.md, one ring).  A routing group whose effort budget is
                spent still counts its terms: `tools/route/budget.py` extends the count window
                ITSELF, `extensions` times a window, each by the tier's window, on the ledger as
                `by: autonomy`; after that the group writes its wall -- to concept -- and the board
                takes its next group.
  concept       answers on its own recommendation, a new decision included (a `Decided` row,
                every home moved, reported to the user so they can veto), unless the answer
                significantly changes cost (money, a layer count, a fab class, the fab order).
  THE CAP       `attempts` answers on one problem (an answers file's `Topic:`; a routing group's
                walls) since the user last decided on it, and the next one is NOT concept's:
                concept stops, puts the whole record and a ladder to the user (terminal and one
                push notification), and waits.  The publisher counts it: with attempts = 3, a
                topic's third answer in a row without an `Escalated: <date, what the user
                decided>` line does not publish.  The user's answer resets the count.

OFF: the board's budget tool extends nothing (a grant is the user's own command), a choice that
is not the facts' goes to the user at once, and every third answer on a topic needs the user as
before.

Why: with every extension and every choice the user's, a board session waited on the user 134 of
185 hours in one week -- 42 stops, 41 of them ended by the user typing a command the session had
written out for them (19 budget grants, 21 count launches), the longest 21 h.  The gate that
matters is not each window but a problem that does not converge; that is what the cap counts.

kicad_project/autonomy.json -- {"enabled": true|false, "attempts": N, "extensions": N, "changed":
..., "by": ...}.  COMMITTED: it is the project's policy, the same on every machine.  Missing = ON,
attempts 3, extensions 2.  Written only by this script, and only at the user's request: a session
never flips it or raises a cap on its own judgement, and no message from another session does.
"""
import datetime
import getpass
import json
import os
import sys
from pathlib import Path

KP = Path(__file__).resolve().parents[2]          # kicad_project/
FILE = KP / "autonomy.json"
DEFAULTS = {"enabled": True, "attempts": 3, "extensions": 2}
LIMITS = {"attempts": (2, 9), "extensions": (0, 6)}


def _load():
    try:
        with open(FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _save(data):
    tmp = FILE.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, FILE)


def get(key, data=None):
    """One policy value, the default when the file or the key is missing or malformed.  Never
    raises: the budget tool and the publisher call it."""
    d = data if data is not None else _load()
    v = d.get(key, DEFAULTS[key])
    if key == "enabled":
        return v if isinstance(v, bool) else DEFAULTS[key]
    lo, hi = LIMITS[key]
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else DEFAULTS[key]


def enabled():
    return get("enabled")


def attempts():
    return get("attempts")


def extensions():
    """Count windows a spent group may add by itself, per window; 0 when the switch is off."""
    d = _load()
    return get("extensions", d) if get("enabled", d) else 0


def _set(key, value):
    data = _load()
    was = get(key, data)
    data.update({k: get(k, data) for k in DEFAULTS})
    data[key] = value
    data.update({"changed": datetime.datetime.now().isoformat(timespec="seconds"), "by": getpass.getuser()})
    _save(data)
    shown = ("ON" if value else "OFF") if key == "enabled" else value
    print(f"autonomy {'' if key == 'enabled' else key + ' '}{shown}" + (" (unchanged)" if was == value else ""))
    print("A session reads it at its next start; the budget tool and the publisher read it at every run. "
          "Commit kicad_project/autonomy.json: it is the project's policy.")


def status():
    d = _load()
    on = get("enabled", d)
    print(f"autonomy:   {'ON' if on else 'OFF'}"
          + (f"  (changed {d['changed']} by {d.get('by', '?')})" if d.get("changed") else
             "  (kicad_project/autonomy.json missing: the default)" if not FILE.exists() else ""))
    print(f"attempts:   {get('attempts', d)}  (answers on one problem since the user last decided on it; "
          "the next is the user's, asked by concept)")
    print(f"extensions: {get('extensions', d)}  (count windows a spent routing group adds by itself, per window"
          + ("" if on else "; none while OFF") + ")")
    print("ON: the board never stops for the user -- its own choices on its own recommendation, the rest a "
          "question to concept; concept decides on its recommendation unless cost moves significantly, and "
          "stops for the user at the cap.")


def brief_lines(side):
    """Lines for the session-start brief (relay.py brief).  Never raises: a hook must not stop a session."""
    try:
        d = _load()
        on, n, x = get("enabled", d), get("attempts", d), get("extensions", d)
        head = (f"[autonomy] Autonomy is {'ON' if on else 'OFF'} (kicad_project/autonomy.json; the user sets it "
                f"with bin/autonomy): attempts {n}, extensions {x}. ")
        if not on:
            return [head + "OFF: a budget extension is the user's own `budget.py grant`, a choice that is not the "
                    "facts' goes to the user, and a topic's third answer needs the user."]
        if side == "concept":
            return [head + "Answer on your own recommendation, a new decision included (Decided row, every home, "
                    "reported so the user can veto), unless it significantly changes cost. THE CAP: an answers "
                    f"topic's answer number {n} in a row without the user (a routing group's walls are one topic) "
                    "is NOT yours -- stop, put the record and a ladder to the user (terminal and one push "
                    "notification), and wait; the publisher refuses it without an `Escalated:` line that quotes "
                    "the user's own answer. The standing rule to go with your recommendation is never that line."]
        return [head + "NEVER end a turn to ask the user, and never write out a command for the user to run. What "
                "is yours to choose (your copper, your tools, a move the handoff allows) you choose on your own "
                "recommendation and log; everything else is a question to CONCEPT (QUESTIONS.md, one ring), and "
                "you carry on with what is independent. A spent routing group still counts: start its "
                f"`bgwait.py run --group G --terms` jobs yourself -- budget.py extends the count window itself, {x} "
                "time(s) a window, on the ledger -- and when it prints ATTEMPTS, write the table and `route.py "
                "wall G` (to concept), then take the next group. `budget.py grant` is the user's own command: "
                "never run it, never ask for it. Only concept asks the user, at the cap (kicad_project/CLAUDE.md, "
                "'Autonomy')."]
    except Exception:
        return []


def main(argv):
    if not argv:
        print(__doc__)
        return 1
    cmd, rest = argv[0], argv[1:]
    if cmd == "status" and not rest:
        status()
    elif cmd in ("on", "off") and not rest:
        _set("enabled", cmd == "on")
    elif cmd in LIMITS and len(rest) == 1 and rest[0].isdigit():
        lo, hi = LIMITS[cmd]
        if not lo <= int(rest[0]) <= hi:
            sys.exit(f"{cmd}: {lo}..{hi}")
        _set(cmd, int(rest[0]))
    elif cmd == "get" and len(rest) == 1 and rest[0] in DEFAULTS:
        v = get(rest[0])
        print(str(v).lower() if isinstance(v, bool) else v)
    elif cmd == "brief" and len(rest) == 1 and rest[0] in ("concept", "board"):
        print("\n".join(brief_lines(rest[0])))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
