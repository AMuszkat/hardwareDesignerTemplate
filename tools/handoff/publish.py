"""
Publish each board's handoff into `kicad_project/<BOARD>/handoff/`.

The handoff is the COMPLETE design-data package a board session builds from:
components with status, nets with constraints, connectors, layout and
fabrication rules, the datasheets it names, the answers to its questions, and
a changelog that is the only push channel.

WHY GENERATED AND NOT WRITTEN BY HAND: a hand copy diverges silently -- a
value moves in the design, and any copy made before it still reads as
authoritative. So the handoff is regenerated from its sources and carries a
MANIFEST of their hashes.

    python tools/handoff/publish.py --all              # every board
    python tools/handoff/publish.py --board board1     # one board
    python tools/handoff/publish.py --check --all      # stale? exit 1 if so
    python tools/handoff/publish.py --check --board board1

`--check` is for the CONCEPT session (the only side that can see the
sources); run it before answering any question. It RENDERS the handoff again
and compares every page with what is on disk, so "fresh" means the folder is
byte-for-byte what the sources produce today: a source that moved, a page
somebody edited or deleted, a datasheet that was revised all read STALE. It
prints one line per board first -- `boardN: fresh (rev R)` or
`boardN: STALE — <pages>` -- and exits 1 if any board is stale or broken.

A publish is atomic: the whole folder is built beside the old one and swapped
in, so a crash never leaves half a handoff.

Two gates stop a publish before anything is written (both in the README):
a NEW or CHANGED custom DRC rule on a board that already has a PCB needs its
proof from `tools/review/rulecheck.py` (the proof is `rulechecks/boardN.json`;
the MANIFEST records each rule's state and the result hash), and an answer in
`answers/boardN.md` names its `Topic:` -- a third answer on one topic needs
an `Escalated:` line.

The engine is board-blind. Everything board-specific lives in
`boards/boardN.py` (data), `studies/components_boardN.py` (values),
`answers/boardN.md` (answers) and the fab profile the board names in
`fabs/`. The registry of boards IS the `boards/` directory.
"""
import collections
import datetime
import hashlib
import argparse
import importlib.util
import json
import os
import re
import shutil
import sys
import subprocess
import tempfile
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
BOARDS = os.path.join(HERE, "boards")
FABS = os.path.join(HERE, "fabs")
sys.path.insert(0, os.path.join(ROOT, "studies"))     # board modules may import their bus
sys.dont_write_bytecode = True     # no __pycache__ inside boards/ or studies/ from a publish

DS_INDEX = "reference/vendor/datasheets.json"
AMEND_MIN = 20          # a republish this soon that moves no NEW source amends the last rev
UNSET = "UNSET"


class PublishError(Exception):
    """A board that cannot be published; main() reports it per board."""


def die(msg):
    raise PublishError(msg)


def warn(msg):
    print(f"WARNING: {msg}", file=sys.stderr)


def board_ids():
    """Every board in the registry, in board-number order."""
    if not os.path.isdir(BOARDS):
        return []
    ids = [f[:-3] for f in os.listdir(BOARDS) if re.fullmatch(r"board\d+\.py", f)]
    return sorted(ids, key=lambda b: int(b[5:]))


def _load(path, name):
    if not os.path.exists(path):
        die(f"{os.path.relpath(path, ROOT)} does not exist")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as e:                     # a broken module is ONE board's problem
        die(f"{os.path.relpath(path, ROOT)} does not load: {type(e).__name__}: {e}")
    return mod


def _hb(b):
    return hashlib.sha256(b).hexdigest()[:16]


RULECHECKS = "tools/handoff/rulechecks"     # one proof per board, written by tools/review/rulecheck.py
RULECHECK_CMD = "python3 tools/review/rulecheck.py --board {bid}"


def split_rules(text):
    """Every `(rule "<name>" ...)` s-expression in one rule text, as
    [(name, text)]. One FAB rule row may hold several rules; the gate, the
    proof and KiCad all judge them one at a time. The scan is the one
    board_setup.py uses on the page (a rule ends where its own paren closes),
    so a rule is cut here exactly as the board will cut it."""
    out, i, text = [], 0, text or ""
    while True:
        i = text.find("(rule", i)
        if i < 0:
            return out
        depth, j = 0, i
        while j < len(text):
            if text[j] == "(":
                depth += 1
            elif text[j] == ")":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        sx = text[i:j + 1].rstrip()
        m = re.match(r'\(rule\s+"([^"]+)"', sx)
        if m:
            out.append((m.group(1), sx))
        i = j + 1


def rule_shas(rules):
    """{rule name: hash of its exact text} for fab_tables()'s rule rows. The
    hash is what 'proven for exactly this rule text' means: one character
    moved in a condition and the proof no longer covers it."""
    return {name: _hb(sx.encode()) for row in rules for name, sx in split_rules(row[1])}


def page_rules(text):
    """{rule name: hash} of the rules a published 14_fab.md states -- the
    fenced blocks of its Custom DRC rules section, which is all board_setup.py
    reads. This is how a handoff published before the gate existed says which
    rules the board already has."""
    m = re.search(r"\n## Custom DRC rules[^\n]*\n((?:.|\n)*?)(?=\n## |\Z)", text)
    if not m:
        return {}
    return {name: _hb(sx.encode()) for block in re.findall(r"```\n((?:.|\n)*?)```", m.group(1))
            for name, sx in split_rules(block)}


_TOPIC = re.compile(r"^\s*\**topic\**\s*:\**\s*(\S.*?)\s*$", re.I)
_ESCALATED = re.compile(r"^\s*\**escalated\**\s*:\**\s*(\S.*?)\s*$", re.I)
# a finding's check, under a verdict in the reviews file:  Check RV4.5: cap reach | U1: 1.27 mm (C65)
FINDING_CHECK = re.compile(r"^\s*(?:[-*]\s*)?\**Check\s+((?:RV|[A-Z])\d+(?:\.\d+)*)\**\s*:\**\s*([A-Za-z][A-Za-z ]*?)\s*\|\s*(\S.*?)\s*$")


def autonomy_policy():
    """(on, attempts) from the user's autonomy switch (kicad_project/tools/session/autonomy.py). Unreadable: (False,
    3) -- the stricter rule, every answer after a topic's second the user's."""
    try:
        spec = importlib.util.spec_from_file_location(
            "hw_autonomy", os.path.join(ROOT, "kicad_project", "tools", "session", "autonomy.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return bool(m.enabled()), int(m.attempts())
    except Exception:
        return False, 3


def answer_topics(text):
    """The answers of an answers file, in file order, as
    [{"heading", "topic" (normalised, or None), "escalated" (bool)}].

    An answer is a `## Q<n> ...` heading and everything down to the next `## `
    heading. Its topic is its `Topic: <name>` line, its escalation its
    `Escalated: <when, and what the user decided>` line (either may be bold).
    Topics compare lower-case with runs of spaces collapsed, so 'U1 DRAM
    escape' and 'u1  dram escape' are one topic. Lines inside a fenced block
    are never read as a heading or a field."""
    out, cur, fenced = [], None, False
    for ln in text.splitlines():
        if ln.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        if ln.startswith("## "):
            cur = None
            if re.match(r"## Q\d", ln):
                cur = {"heading": ln[3:].strip(), "topic": None, "escalated": False}
                out.append(cur)
        elif cur is not None:
            m = _TOPIC.match(ln)
            if m and cur["topic"] is None:
                cur["topic"] = " ".join(m.group(1).strip("*`. ").lower().split()) or None
            elif _ESCALATED.match(ln):
                cur["escalated"] = True
    return out


def _h(rel):
    """Hash a source, normalising regenerated headers (a fresh '# Date:'
    line on every tool run would otherwise cry stale when nothing moved)."""
    p = os.path.join(ROOT, rel)
    if not os.path.exists(p):
        return None
    b = open(p, "rb").read()
    if rel.endswith(".csv"):
        b = b"\n".join(ln for ln in b.split(b"\n")
                       if not ln.startswith((b"# Date:", b"# Version:")))
    return hashlib.sha256(b).hexdigest()[:16]


def _v(x):
    """A value cell: None is a hole, and says so."""
    return UNSET if x is None or x == "" else str(x)


def _joined(x):
    return ", ".join(x) if isinstance(x, (list, tuple)) else str(x)


# Standard chip packages, and the three families the rule covers: RESISTORS,
# CAPACITORS and FERRITE BEADS (0-ohm links share their land). INDUCTORS are
# not in the set: a power inductor in a "1210" body has its own land. A part in one of these does NOT get its datasheet published and does
# NOT get its footprint verified against one: the land pattern is IPC's,
# KiCad's stock library already has it, and a 20 MB MLCC catalogue in the
# handoff is noise that hides the documents that matter.
# ⚠ DIODES AND EVERYTHING ELSE ARE NOT IN THIS SET, two pads or not -- a
# SOD-323 is within 0.1 mm of an 0805's span and has nothing to do with one.
PASSIVE_PKG = re.compile(r"\b(0201|0402|0603|0805|1206|1210|1812|2010|2512)\b")
PASSIVE_REF = re.compile(r"^(FB|LK|[RC])[_0-9]")

# Reference designators the lint looks for in net text.
REFDES = re.compile(r"\b(?:RN|FB|LK|SW|TP|[UJPRCLDQYXFKT])\d+\b")

# A layout row is published wrapped at this width, continuation lines
# indented under the row's text: one rule of 24,000 characters on one line
# came back whole from every grep for a word in it, on both sides.
LAYOUT_WRAP = 100


def _decision_ids():
    """The Decided ids (D1, D2, ...) of design/STATUS.md. A decision id in
    net text ('by D83') reads like a diode's designator; the refdes lint
    skips it. A real diode on the board is a COMPONENTS line and is never
    flagged, so only a deleted diode whose number is also a decision id
    goes unseen."""
    p = os.path.join(ROOT, "design", "STATUS.md")
    if not os.path.exists(p):
        return set()
    return set(re.findall(r"^\|\s*(D\d+)\s*\|", open(p).read(), re.M))


def _stray_designators(text, known):
    """Designator-shaped tokens of `text` that are none of `known`: the
    COMPONENTS designators, pin numbers, and -- since D0, T1, ... are also
    ordinary signal names -- the published nets and signals, and the
    Decided rows' ids."""
    return sorted(set(REFDES.findall(text)) - set(known))


class Board:
    def __init__(self, bid):
        self.id = bid
        self.B = _load(os.path.join(BOARDS, bid + ".py"), "handoff_" + bid)
        bus = getattr(self.B, "COMPONENTS_MODULE", "components_" + bid)
        self.bus_rel = f"studies/{bus}.py"
        self.C = _load(os.path.join(ROOT, self.bus_rel), "bus_" + bid)
        self.board = self.B.BOARD
        if not re.fullmatch(bid + r"_[a-z0-9_]+", self.board):
            die(f"{bid}.py: BOARD = '{self.board}' must be '{bid}_<slug>'")
        self.out = os.path.join(ROOT, "kicad_project", self.board)
        self.handoff = os.path.join(self.out, "handoff")
        kp = os.path.join(ROOT, "kicad_project")
        other = [d for d in (os.listdir(kp) if os.path.isdir(kp) else [])
                 if d.startswith(bid + "_") and d != self.board
                 and os.path.isdir(os.path.join(kp, d))]
        if other:
            die(f"{bid}.py: BOARD = '{self.board}' but kicad_project/{other[0]}/ exists -- "
                "a renamed slug would publish into a new folder while the board "
                "session keeps opening the old one; rename the folder too")
        if not getattr(self.B, "TITLE", None):
            die(f"{bid}.py: TITLE is required")
        self._validate()
        self.proof_rel = f"{RULECHECKS}/{bid}.json"
        self.answers_rel = self.get("ANSWERS") or f"tools/handoff/answers/{bid}.md"
        self.reviews_rel = self.get("REVIEWS") or f"tools/handoff/reviews/{bid}.md"
        self.pinout = self.get("PINOUT")
        F = self.get("FAB")
        self.fab = None
        if F:
            prof = F.get("profile")
            if not prof:
                die(f"{bid}.py: FAB names no 'profile' (see fabs/)")
            self.fab_rel = f"tools/handoff/fabs/{prof}.py"
            self.fab = _load(os.path.join(ROOT, self.fab_rel), "fab_" + prof)

    def get(self, name, default=None):
        return getattr(self.B, name, default)

    def _validate(self):
        """Shape errors as messages, not tracebacks from deep in a renderer."""
        def rows(name, seq, sizes):
            for i, r in enumerate(seq):
                if not isinstance(r, (tuple, list)) or len(r) not in sizes:
                    die(f"{self.id}: {name}[{i}] must have "
                        f"{' or '.join(map(str, sizes))} fields, got {r!r:.80}")
        if not hasattr(self.C, "COMPONENTS"):
            die(f"{self.bus_rel}: no COMPONENTS list")
        rows(f"{self.bus_rel} COMPONENTS", self.C.COMPONENTS, (5, 6))
        rows("NETS", self.get("NETS", []), (4,))
        rows("CONNECTORS", self.get("CONNECTORS", []), (4,))
        rows("LAYOUT", self.get("LAYOUT", []), (2,))
        rows("WORKMANSHIP", self.get("WORKMANSHIP", []), (3,))
        for i, z in enumerate(self.get("FLOORPLAN_ZONES", [])):
            bad = None
            if not isinstance(z, dict) or not z.get("name"):
                bad = "a dict with a name"
            elif not (isinstance(z.get("rect"), (list, tuple)) and len(z["rect"]) == 4
                      and all(v is None or isinstance(v, (int, float)) for v in z["rect"])):
                bad = "rect [x0, y0, x1, y1] in mm (None = open)"
            elif z.get("side", "F") not in ("F", "B", "both"):
                bad = "side F, B or both"
            elif not isinstance(z.get("allow", []), (list, tuple)):
                bad = "allow, a list of refs"
            if bad:
                die(f"{self.id}: FLOORPLAN_ZONES[{i}] must be {bad}, got {z!r:.100}")
        if self.get("WORKMANSHIP"):
            # the board's own parser judges the rows: a form it cannot read stops here, not there
            sys.path.insert(0, os.path.join(ROOT, "kicad_project", "tools", "route"))
            import guide
            try:
                guide.validate([(r.strip().lower(), v.strip(), s_) for r, v, s_ in self.get("WORKMANSHIP")])
            except SystemExit as e:
                die(f"{self.id}.py WORKMANSHIP: {e}")
        F = self.get("FAB")
        if F:
            rows("FAB netclasses", F.get("netclasses", []), (6,))
            rows("FAB rules", F.get("rules", []), (3,))
            for i, e in enumerate(F.get("escape", [])):
                ok = isinstance(e, dict) and isinstance(e.get("ref"), str) and (
                    (isinstance(e.get("waive"), str) and e["waive"].strip()) or
                    (isinstance(e.get("layer"), str) and isinstance(e.get("args", []), (list, tuple))
                     and all(isinstance(x, str) for x in e.get("args", []))))
                if not ok:
                    die(f"{self.id}: FAB escape[{i}] must be {{'ref', 'layer', 'args': [strings]}} "
                        f"(escape_bound.py's arguments) or {{'ref', 'waive': '<why no bound applies>'}}, "
                        f"got {e!r:.100}")
            un = F.get("unproven", {})
            if not isinstance(un, dict) or not all(isinstance(k, str) and isinstance(v, str) and v.strip()
                                                    for k, v in un.items()):
                die(f"{self.id}: FAB unproven must be {{'<rule name>': '<why it cannot be proven yet>'}}")

    # -- sources ---------------------------------------------------------
    def sources(self):
        # Provenance only: freshness is judged on the rendered pages (check()).
        # A file the board module or the bus IMPORTS goes in the board's SOURCES.
        s = [self.bus_rel, "tools/handoff/publish.py",
             f"tools/handoff/boards/{self.id}.py", self.answers_rel, self.reviews_rel]
        if self.fab:
            s.append(self.fab_rel)
            if os.path.exists(os.path.join(ROOT, self.proof_rel)):
                s.append(self.proof_rel)
        s += [self.get(a) for a in ("PINOUT", "DIAGRAM", "FLOORPLAN") if self.get(a)]
        s += list(self.get("SOURCES", []))
        return list(dict.fromkeys(s))

    def manifest(self):
        return {rel: _h(rel) for rel in self.sources()}

    def components(self):
        return list(self.C.COMPONENTS)

    def rev(self):
        p = os.path.join(self.handoff, "CHANGELOG.md")
        if not os.path.exists(p):
            return None
        m = re.search(r"^## rev (\d+) -- ", open(p).read(), re.M)
        return int(m.group(1)) if m else None

    # -- 00 ---------------------------------------------------------------
    def rules(self):
        """The rules every board session works under, then the board's own."""
        R = [
            "Do NOT place a part for any line marked PLACEHOLDER in "
            "`01_components.md`. Leave the position empty: `05_open.md` says "
            "what is owed and what it blocks. (It is a `../QUESTIONS.md` "
            "entry only if `05_open.md` does not mention it -- that is a "
            "handoff defect.) A plausible generic part in a placeholder "
            "position is worse than a hole, because it stops looking like "
            "an open question.",
            "Do NOT edit `handoff/` -- it is regenerated and your edits "
            "vanish. That includes `07_answers.md`: concept writes answers "
            "THERE, you read them and curate your own `QUESTIONS.md`.",
            "READ `CHANGELOG.md` FIRST, every session. It is the only way you "
            "are told the handoff moved under you; its *What actually "
            "changed* section says which of your drawn work is now wrong.",
            "Do NOT read anything outside `kicad_project/`, and write only "
            "in your own board folder and `kicad_project/tools/`. The ONE "
            "thing that reaches outside is the footprint fetcher "
            "(`tools/fp/fp.py`), which downloads vendor CAD data from the "
            "internet into your own `lib/`. The vendor documents it is "
            "verified against are in `handoff/datasheets/`.",
            "Your ONLY channels back to the concept session are "
            "`../QUESTIONS.md` and `../REVIEW.md`. A missing fact, a "
            "contradiction or a rule that blocks the work is a question in "
            "the first -- quoting the revision and page hashes in "
            "`MANIFEST.json` you work from -- never a value you choose "
            "yourself.",
            "A schematic change is finished when it PASSES REVIEW, not when "
            "its own gates pass: request the review in `../REVIEW.md` "
            "(format at its top) and ring concept, or tell the user with the "
            "relay off. The PCB is reviewed when your review mode says (the "
            "session-start `[review]` line; `release`, the default: whole, "
            "at `pcb: fab release`, then its fix rounds) -- until then your "
            "own gates are its gate. The verdict and the findings come back "
            "in `15_reviews.md`: PASS -- go on; CHANGES -- fix every must-fix "
            "finding, or dispute it in `../REVIEW.md` with your reason and "
            "its evidence, then request again; NOT REVIEWED -- rung before "
            "the mode reviews it: go on. Do not build on a change under "
            "review before its verdict.",
            "Do NOT 'fix' the deliberate items listed in `04_deliberate.md`.",
            "Connectors that leave this board belong on ONE dedicated "
            "connectors sheet, not scattered across functional sheets. "
            "Strictly local headers (test points, per-pin probes) stay with "
            "the circuit they serve.",
        ]
        if self.pinout:
            R += ["Do NOT edit the pinout. `03_pinout.csv` is generated on the "
                  "concept side; a pin move is a request in `QUESTIONS.md`.",
                  "Do NOT no-connect a pin that `08_pin_accounting.md` marks "
                  "OPEN or UNKNOWN, however unused it looks. A no-connect flag "
                  "asserts the pin is finished and hides the hole from the "
                  "next review. Leave it unconnected and let ERC complain."]
        return R + list(self.get("FORBIDDEN", []))

    def read_first(self):
        comps = self.components()
        n_ph = sum(1 for c in comps if c[3] != "set")
        second = ("**`07_answers.md`** — the concept session's answers to "
                  "your `QUESTIONS.md`. Read, act, then curate your file.")
        third = ("**`15_reviews.md`** — the reviewers' verdicts and findings "
                 "on the changes you asked to have reviewed in `../REVIEW.md`. "
                 "Fix or dispute each open finding before anything new."
                 + (" The findings a number decides are checks in `findings.json`: "
                    "`tools/route/route.py audit --findings` runs them all, and its "
                    "last line goes in every PCB review request." if self.findings() else ""))
        then = (["**`08_pin_accounting.md`** — every pin, classified and "
                 "reconciled to a total. Anything it marks OPEN or UNKNOWN "
                 "is a hole the concept session owes you: leave it "
                 "unconnected and ERC-erroring, and do NOT no-connect it."]
                if self.pinout else [])
        then += ["**`netlist.json`** — the same connectivity as data, for "
                 "`tools/sch` (`sch.py parity --handoff` checks your schematic "
                 "against it, pin for pin)."
                 + (" Its `nc_through` names not-connected pins a track may run "
                    "through: such a pin is unconnected, or on ONE of the nets "
                    "listed for its part." if self.netlist().get("nc_through") else "")]
        then += ["**`05_open.md`** — what is not decided yet, what it "
                 "blocks, and what is safe to start; then `04_deliberate.md`.",
                "**`13_datasheets.md` before any footprint work** — the vendor "
                "documents themselves are in `datasheets/`, and they are the "
                "authority for every land pattern you draw or download."]
        if self.get("BOOT"):
            then.append("**`12_boot.md` before you draw the power-up chain** — "
                        "the ordered power-up table and what drives every enable.")
        if self.get("WORKMANSHIP"):
            then.append("**`rules.json` before the first routing group** — the routing "
                        "workmanship as data (also the last table of `10_layout.md`); "
                        "`tools/route/guide.py sync` writes it into your "
                        "`general_routing_guide.md`, and the tools read it from here.")
        if self.fab:
            then.append("**`14_fab.md` before Board Setup** — the fab's rule "
                        "set, the stackup and the net classes, each with its "
                        "source; `tools/board_setup/board_setup.py` types it "
                        "into KiCad.")
        L = [f"# READ FIRST — {self.B.TITLE} handoff", "",
             "This folder is the COMPLETE interface between the concept "
             "session and this one. If something you need is not here, that "
             "is a question for the concept session (write it in "
             "`../QUESTIONS.md`), not a reason to look elsewhere in the "
             "repository or to invent a value.",
             "", "## Ownership", "",
             "| path | who writes |", "|---|---|",
             "| `handoff/` | concept session — **read-only to you** |",
             "| `../QUESTIONS.md` | **you** — concept reads it |",
             "| `../REVIEW.md` | **you** — your review requests and your replies to findings; concept reads it |",
             f"| `../` (the {self.board} KiCad files, `lib/`, plans) | **you**, entirely |",
             "", "## The three files to open first, every session", "",
             "1. **`CHANGELOG.md`** — newest first. The handoff moves under "
             "you and this is the only channel that says so.",
             "2. " + second, "3. " + third, "", "Then:", ""]
        L += [f"- {x}" for x in then]
        L += ["", "## Rules", ""]
        L += [f"{i + 1}. {r}" for i, r in enumerate(self.rules())]
        L += ["", "## Status of this handoff", "",
              f"- **{n_ph} of {len(comps)} component lines are NOT "
              f"committable** — see `01_components.md`.",
              "- Open design questions: see `05_open.md`. The board cannot be "
              "finished until they close; it can be started on the settled "
              "parts.",
              "", "## What this board is for", "",
              self.get("PURPOSE") or "*Not stated yet — that is a question.*", ""]
        A = getattr(self.C, "ACCEPTANCE", None)
        if A:
            L += [f"Acceptance, at **{A.get('node', 'the board output')}**:", ""]
            L += [f"- `{k}` = {v}" for k, v in A.items() if k not in ("node", "note")]
            if A.get("note"):
                L += ["", A["note"]]
            L.append("")
        L += ["## Revision", "",
              "`MANIFEST.json` carries this handoff's revision and the hash of "
              "every page in this folder. Quote the revision (and the hash of "
              "the page you are asking about) in every question. If the "
              "concept session says this handoff is stale, stop and wait for "
              "a republish rather than working from it."]
        return "\n".join(L) + "\n"

    # -- 01 02 09 10 -------------------------------------------------------
    def components_md(self):
        L = ["# Components", "",
             "`set` = derived or measured, commit it. "
             "`PROPOSED` = one analysis, unverified — confirm before "
             "committing. "
             "`PLACEHOLDER` = **no value exists; do not place a part**.", ""]
        label = {"set": "SET — commit these",
                 "proposed": "PROPOSED — confirm before committing",
                 "tbd": "PLACEHOLDER — DO NOT PLACE A PART"}
        comps = self.components()
        bad = sorted({c[3] for c in comps} - set(label))
        if bad:
            die(f"{self.bus_rel}: unknown status {bad} (set / proposed / tbd)")
        for st in ("set", "proposed", "tbd"):
            rows = [c for c in comps if c[3] == st]
            L += [f"## {label[st]}  ({len(rows)})", ""]
            for ref, fn, val, _, note in (c[:5] for c in rows):
                tag = "" if st == "set" else f"**{label[st].split(' —')[0]}.** "
                L += [f"### {ref} — {fn}", "", f"**{val}**", "", tag + note, ""]
            if not rows:
                L += ["None.", ""]
        return "\n".join(L)

    def nets_md(self):
        L = ["# Nets and their constraints", "",
             "A constraint here is a design requirement expressed as a wiring "
             "rule. Treat it as a rule, not commentary.", ""]
        on = self.netlist()["nets"]
        for name, src, dst, con in self.get("NETS", []):
            L += [f"### `{name}`", "", f"- **source:** {src}",
                  f"- **loads:** {dst}", f"- **constraint:** {con or '—'}"]
            if on.get(name):
                # the complete membership, from the data: the prose above says
                # why, and may name only the parts that matter to the reader
                L.append(f"- **every pin on it** (`netlist.json`): {_members(on[name])}")
            L.append("")
        if not self.get("NETS"):
            L += ["None published yet.", ""]
        return "\n".join(L)

    def connectors_md(self):
        L = ["# Connectors — everything that leaves this board", "",
             "One table per connector; these belong on the dedicated "
             "connectors sheet. A connector marked OPEN or NOT DEFINED is a "
             "hole the concept session owes you — draw nothing for it beyond "
             "a reservation. The board that OWNS a connector defines its pin "
             "order; every other board mirrors it.", ""]
        for name, status, intro, pins in self.get("CONNECTORS", []):
            L += [f"## {name} — {status}", "", intro, ""]
            off = (self.get("PIN_OFFSET") or {}).get(name)
            if off:
                L += [f"**Part pins:** this table's pin N is {name}'s own pin N {'+' if off > 0 else '−'} "
                      f"{abs(off)} (the symbol and footprint number the part; `netlist.json` carries the "
                      f"part's pins).", ""]
            if pins:
                L += ["| pin | net | dir | note |", "|---|---|---|---|"]
                L += [f"| {p} | `{n}` | {d} | {t} |" for p, n, d, t in pins]
            L.append("")
        if not self.get("CONNECTORS"):
            L += ["None published yet.", ""]
        return "\n".join(L)

    def layout_md(self):
        L = ["# Layout constraints", "",
             "These gate the PCB phase, not the schematic; at schematic time "
             "they are context for placement-relevant choices (sheet "
             "grouping, net classes). This list must be COMPLETE before "
             "layout starts — if routing raises a constraint not on it, that "
             "is a question.", ""]
        for i, (con, srcs) in enumerate(self.get("LAYOUT", []), 1):
            head = f"{i}. "
            L += [textwrap.fill(f"{con}  *({_joined(srcs)})*", width=LAYOUT_WRAP,
                                initial_indent=head, subsequent_indent=" " * len(head),
                                break_long_words=False, break_on_hyphens=False), ""]
        if not self.get("LAYOUT"):
            L += ["None published yet — layout must not start until this "
                  "list exists.", ""]
        Z = self.get("FLOORPLAN_ZONES", [])
        if Z:
            L += ["## Floorplan zones — `floorplan.json`", "",
                  "Reservations, in mm from the board outline's top-left corner (— = open on that side): "
                  "`floorplan.json` holds them and `tools/place/place.py seed` writes them into your "
                  "`placement.json` keep-outs — never type them.", "",
                  "| zone | x0 | y0 | x1 | y1 | side | may stand in it | note | source |",
                  "|---|---|---|---|---|---|---|---|---|"]
            for z in Z:
                r = ["—" if v is None else f"{v:g}" for v in z["rect"]]
                L.append(f"| {z['name']} | {' | '.join(r)} | {z.get('side', 'F')} | "
                         f"{', '.join(z.get('allow', [])) or '—'} | {z.get('note', '')} | {z.get('source', '')} |")
            L.append("")
        W = self.get("WORKMANSHIP", [])
        if W:
            L += ["## Routing workmanship — `rules.json`", "",
                  "The rules your routing tools read, as data: `rules.json` holds these rows, "
                  "`tools/route/guide.py` reads it before your guide's own table, and "
                  "`guide.py sync` writes it into `general_routing_guide.md` — never type them.", "",
                  "| rule | setting | source |", "|---|---|---|"]
            L += [f"| {r} | {v} | {s_} |" for r, v, s_ in W]
            L.append("")
        return "\n".join(L)

    def text_md(self, attr, title, empty):
        t = (self.get(attr) or "").strip()
        if not t:
            return f"# {title}\n\n{empty}\n"
        return (t if t.startswith("#") else f"# {title}\n\n{t}") + "\n"

    def answers_md(self):
        """Concept-owned answers. NEVER written into their QUESTIONS.md --
        that is the single-writer rule."""
        p = os.path.join(ROOT, self.answers_rel)
        if os.path.exists(p) and open(p).read().strip():
            return open(p).read()
        return ("# Answers\n\nNothing answered yet. Concept writes here; the "
                "board session reads and then curates its own "
                "`QUESTIONS.md`.\n")

    def reviews_md(self):
        """Concept-owned review verdicts and findings (the `review-board`
        skill). The board session replies in its own REVIEW.md, never here."""
        p = os.path.join(ROOT, self.reviews_rel)
        if os.path.exists(p) and open(p).read().strip():
            return open(p).read()
        return ("# Reviews\n\nNo review yet. When a schematic change is done, "
                "or the PCB reaches the review its mode calls for (release, the "
                "default: the fab release), and its own gates pass, request one "
                "in `../REVIEW.md` "
                "(format at its top); the verdict and the findings appear "
                "here.\n")

    def findings(self):
        """The checks the review findings carry, as data: every line

            Check RV4.5: cap reach | U1: 1.27 mm (C65)

        of the reviews file (the `review-board` skill writes one under a
        verdict for each must-fix finding a number decides) -> [{id, rule,
        setting, source}], validated by the board's own parser so a form the
        tools cannot read stops the publish. They are never removed when the
        finding closes: `route.py audit --findings` and the review snapshot
        run them all, and the one that comes back fails before a reviewer
        is asked."""
        p = os.path.join(ROOT, self.reviews_rel)
        if not os.path.exists(p):
            return []
        rows, head, fenced = [], "", False
        for ln in open(p).read().splitlines():
            if ln.lstrip().startswith("```"):
                fenced = not fenced
                continue
            if fenced:
                continue
            if ln.startswith("## "):
                head = ln[3:].strip()
            m = FINDING_CHECK.match(ln)
            if m:
                rows.append({"id": m.group(1), "rule": m.group(2).strip().lower(), "setting": m.group(3).strip(),
                             "source": "review " + (head.split(" — ")[0] if head else m.group(1))})
            elif re.match(r"\s*(?:[-*]\s*)?Check\b", ln) and "|" in ln:
                die(f"{self.reviews_rel}: a finding's check reads `Check RV4.5: <rule> | <setting>`, got: {ln.strip()[:120]}")
        if rows:
            sys.path.insert(0, os.path.join(ROOT, "kicad_project", "tools", "route"))
            import guide
            try:
                guide.validate_findings([(r["id"], r["rule"], r["setting"]) for r in rows])
            except SystemExit as e:
                die(f"{self.reviews_rel}: {e}")
            seen = {}
            for r in rows:
                if seen.setdefault((r["id"], r["rule"], r["setting"]), r) is not r:
                    die(f"{self.reviews_rel}: the check of {r['id']} is written twice: {r['rule']} | {r['setting']}")
        return rows

    def answers_gate(self):
        """(blocking, notes) for the answers file.

        The contract (RELAY_PROTOCOL.md section 5) sends a question that comes
        back after two answers to the user. Nothing enforced it, and a board
        got seven answers in five hours on one escape, each a narrow allowance
        that failed. So an answer names its `Topic:`, and the answers on a
        topic are counted against the user's autonomy switch
        (kicad_project/tools/session/autonomy.py, `bin/autonomy`):

          ON (the default), attempts = N (3): in question order, N answers in
          a row without an `Escalated:` line do not publish -- the Nth is the
          user's. An `Escalated:` answer is the user's own input on the
          problem and starts the count again: concept answers alone until the
          problem has again taken N-1 answers.
          OFF: a topic may hold two answers without an `Escalated:` line --
          the third, and every one after it, needs one (counted, not
          ordered: answers on a topic minus the escalated ones is at most
          two).

        An answer that is ALREADY in the published 07_answers.md
        without a topic is the old format and only a note: a live project
        keeps publishing. A NEW answer without a topic blocks -- otherwise
        leaving the line out would be the way round the check."""
        p = os.path.join(ROOT, self.answers_rel)
        if not os.path.exists(p):
            return [], []
        ans = answer_topics(open(p).read())
        old = os.path.join(self.handoff, "07_answers.md")
        had = {a["heading"] for a in answer_topics(open(old).read())} if os.path.exists(old) else set()
        topics, bare_old, block, notes = {}, [], [], []
        for a in ans:
            if a["topic"]:
                topics.setdefault(a["topic"], []).append(a)
            elif a["heading"] in had:
                bare_old.append(a)
            else:
                known = ", ".join(f"'{t}'" for t in sorted(topics)) or "none yet"
                block.append(f"{self.answers_rel}: '## {a['heading'][:60]}' names no topic -- add a line "
                             f"'Topic: <the problem it belongs to>' under the heading, reusing an existing "
                             f"topic when the question is the same problem coming back (topics so far: {known})")
        auto, cap = autonomy_policy()
        for t, rows in topics.items():
            open_ = [a for a in rows if not a["escalated"]]
            qn = lambda a: a["heading"].split(" ")[0].rstrip(",:")          # noqa: E731
            q = ", ".join(qn(a) for a in rows)
            if auto:
                rows = sorted(rows, key=lambda a: int((re.match(r"Q(\d+)", a["heading"]) or [0, 0])[1]))
                q = ", ".join(qn(a) for a in rows)
                run, over = [], None
                for a in rows:
                    run = [] if a["escalated"] else run + [a]
                    if len(run) >= cap and over is None:
                        over = list(run)
                esc = len(rows) - len(open_)
                if over:
                    block.append(f"{self.answers_rel}: topic '{t}' has {len(rows)} answers ({q}) and {esc} "
                                 f"'Escalated:' line(s) -- {', '.join(qn(a) for a in over)} are {cap} in a row "
                                 f"without the user, and a problem that takes {cap} answers is the user's "
                                 f"(RELAY_PROTOCOL.md section 5; the cap is `bin/autonomy attempts`): stop, put "
                                 f"the record and a ladder to the user, then add 'Escalated: <date, what the user "
                                 f"decided>' under {qn(over[-1])} -- the user's own answer on THIS problem, never "
                                 f"the standing rule to go with your recommendation")
                elif len(rows) >= cap - 1:
                    left = cap - 1 - len(run)
                    notes.append(f"answers: topic '{t}' has {len(rows)} answers ({q}"
                                 + (f"; {esc} escalated" if esc else "") + "); "
                                 + (f"{left} more without the user, then " if left else "") + "the next one on it "
                                 "is the user's: escalate first, and it carries an 'Escalated:' line")
            elif len(open_) > 2:
                block.append(f"{self.answers_rel}: topic '{t}' has {len(rows)} answers ({q}) and "
                             f"{len(rows) - len(open_)} 'Escalated:' line(s) -- a question that comes back "
                             f"after two answers goes to the user (RELAY_PROTOCOL.md section 5): escalate, "
                             f"then add 'Escalated: <date, what the user decided>' under the new answer")
            elif len(open_) == 2:
                esc = len(rows) - 2
                notes.append(f"answers: topic '{t}' has {len(rows)} answers ({q}"
                             + (f"; {esc} escalated" if esc else "") + "); the next one on it is "
                             "escalated to the user first and carries an 'Escalated:' line")
        if bare_old:
            notes.append(f"answers: {len(bare_old)} published answer(s) name no topic (old format, "
                         f"{bare_old[0]['heading'].split(' ')[0].rstrip(',:')}..): the third-answer check "
                         f"cannot see them; a new answer needs a 'Topic:' line")
        return block, notes

    # -- the rule gate ------------------------------------------------------
    def pcb_path(self):
        """The board's PCB once it holds at least one footprint, else None.
        An empty project file is not a board a rule can be proven on."""
        if not os.path.isdir(self.out):
            return None
        pcbs = sorted(f for f in os.listdir(self.out)
                      if f.endswith(".kicad_pcb") and not f.startswith(("_autosave-", "~")))
        if self.board + ".kicad_pcb" in pcbs:
            pcbs = [self.board + ".kicad_pcb"]
        if len(pcbs) != 1:
            return None
        p = os.path.join(self.out, pcbs[0])
        with open(p, errors="replace") as f:
            return p if '(footprint "' in f.read() else None

    def proof(self):
        """rulecheck.py's last result for this board, {} when there is none
        -- or when its `hash` is not the hash of its content: the file is
        generated, and one that was typed or edited proves nothing."""
        try:
            with open(os.path.join(ROOT, self.proof_rel)) as f:
                d = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(d, dict):
            return {}
        body = {k: v for k, v in d.items() if k != "hash"}
        return d if d.get("hash") == _hb(json.dumps(body, sort_keys=True).encode()) else {}

    def rule_states(self, rules=None):
        """(record, blocking, notes): each custom DRC rule's state, and what
        that means for a publish.

        WHY: eight of one board's must-fix review findings were a published
        rule that was wrong or could not be built -- a wildcard that matched
        no net, a rule that outranked the area classes. KiCad's DRC on the
        real board is the only proof and costs seconds, so a rule that is NEW
        or CHANGED against the handoff on disk, on a board that has a PCB,
        does not publish without it. The proof is rulechecks/boardN.json,
        written only by tools/review/rulecheck.py, keyed by the rule's exact
        text.

        A rule's state: `proven` (the proof holds this text and it matched),
        `fails: <why>` (the proof holds it and it did not), `waived: <why>`
        (FAB["unproven"] names it), `unproven` (no proof for this text:
        published before a PCB existed, or before this gate did). Blocking =
        new or changed, a PCB exists, and neither proven nor waived. An
        unchanged rule never blocks -- the handoffs of live projects keep
        publishing -- but it is a lint note until somebody runs the proof."""
        if not self.fab:
            return None, [], []
        if rules is None:
            rules = self.fab_tables()[4]
        now = rule_shas(rules)
        if not now:
            return None, [], []
        pcb = self.pcb_path()
        proof = self.proof()
        proved = proof.get("rules", {}) if isinstance(proof.get("rules"), dict) else {}
        try:
            with open(os.path.join(self.handoff, "MANIFEST.json")) as f:
                prev = (json.load(f).get("rulecheck") or {}).get("rules", {})
        except (OSError, ValueError):
            prev = {}
        page = os.path.join(self.handoff, "14_fab.md")
        had = page_rules(open(page).read()) if os.path.exists(page) else {}
        waived = self.B.FAB.get("unproven", {})
        cmd = RULECHECK_CMD.format(bid=self.id)
        rec, block, notes, unproven = {}, [], [], []
        for name, sha in now.items():
            pr = proved.get(name) or {}
            if pr.get("sha") == sha:
                state = "proven" if pr.get("ok") else f"fails: {pr.get('why') or 'see rulecheck'}"
            elif (prev.get(name) or {}).get("sha") == sha and prev[name].get("state") == "proven":
                state = "proven"            # proven at an earlier publish; the text has not moved
            else:
                state = "unproven"
            if state != "proven" and name in waived:
                state = f"waived: {waived[name]}"
            rec[name] = {"sha": sha, "state": state}
            if state == "proven" or not pcb:
                continue
            changed = had.get(name) != sha
            if state.startswith("waived"):
                notes.append(f"custom DRC rule '{name}' is published unproven -- {waived[name]} "
                             f"(FAB unproven); prove it and drop the waiver: {cmd}")
            elif state.startswith("fails"):
                (block if changed else notes).append(
                    f"custom DRC rule '{name}' {state} -- fix that, then: {cmd}")
            elif changed:
                block.append(f"custom DRC rule '{name}' is {'new' if name not in had else 'changed'} "
                             f"and {os.path.basename(pcb)} exists: prove it on the board before it is "
                             f"published -- run: {cmd}")
            else:
                unproven.append(name)
        if unproven:
            notes.append(f"{len(unproven)} custom DRC rule(s) were never proven on the PCB "
                         f"({', '.join(unproven[:4])}{', ..' if len(unproven) > 4 else ''}) -- run: {cmd}")
        for name in waived:
            if name not in now:
                notes.append(f"FAB unproven names '{name}', which is not a custom DRC rule: drop it")
            elif rec[name]["state"] == "proven":
                notes.append(f"FAB unproven names '{name}', which is proven: drop the waiver")
        return ({"result": proof.get("hash"), "pcb": proof.get("pcb"), "rules": rec}, block, notes)

    def escape_lines(self):
        """The Escape bounds block of 14_fab.md: one line per FAB["escape"]
        row, the number taken from the proof (rulecheck.py runs
        tools/route/escape_bound.py with exactly these arguments), never
        typed. A row the proof does not hold reads 'not computed yet', which
        is also what makes the page STALE after the proof is run."""
        rows = self.B.FAB.get("escape", [])
        if not rows:
            return []
        done = {}
        for e in self.proof().get("escape", []) or []:
            done[(e.get("ref"), e.get("layer"), tuple(e.get("args") or ()))] = e
        L = ["**Escape bounds** — the most nets each ball field can bring out on one layer "
             "under the rules above: a planar cut bound no router beats "
             "(`tools/route/escape_bound.py`, run on this board by the concept session before this "
             "page was published). Plan a fanout inside it; a rule or a via model that moves owes "
             "a new bound, which is a question.", ""]
        for e in rows:
            if e.get("waive"):
                L.append(f"- `{e['ref']}`: no bound — {e['waive']}")
                continue
            args = " ".join(e.get("args", []))
            d = done.get((e["ref"], e["layer"], tuple(e.get("args", []))))
            got = (f"**{d['bound']} of {d['of']}** — {d['verdict']}" if d and d.get("bound") is not None
                   else f"not computed yet (`{RULECHECK_CMD.format(bid=self.id)}`)")
            L.append(f"- `{e['ref']}` on `{e['layer']}`: {got}" + (f" (`{args}`)" if args else ""))
        return L + [""]

    # -- 14 ----------------------------------------------------------------
    def fab_tables(self):
        """The rule set as data: profile defaults, then the board's choices."""
        F, P = self.B.FAB, self.fab
        layers = F.get("layers")
        W, H = (F.get("outline") or (None, None))
        qty = F.get("quantity")
        size = (f"single board, {W:g} x {H:g} mm, {qty} pcs"
                if W and H and qty else None)
        order = [("Board size / quantity", size, F.get("size_why", "")),
                 ("Layers", layers, F.get("layers_why", ""))]
        for opt, choice, why in P.ORDER:
            if opt.lower().startswith("inner") and (layers or 0) <= 2:
                continue
            order.append((opt, choice, why))
        order = _override(order, F.get("order", []), "order")
        cons = _override(list(P.CONSTRAINTS), F.get("constraints", []), "constraints")
        ol = P.OUTLINE
        cons.append(("Board outline",
                     f"{W:g} x {H:g} mm, {ol[0]}" if W and H and ol[0] else None, ol[1]))
        stack = [list(r) for r in P.STACKUPS.get(layers, [])] or \
            [[None, None, f"the profile has no {layers}-layer stackup"]]
        carries = F.get("carries", {})
        for r in stack:
            if r[0] in carries:
                r[2] = carries[r[0]]
        unknown = set(carries) - {r[0] for r in stack}
        if unknown:
            die(f"{self.id}.py FAB carries names layers not in the stackup: {sorted(unknown)}")
        dc = P.DEFAULT_CLASS
        classes = [("Default", "everything not listed", dc[0], dc[1], dc[2], dc[3])]
        for row in F.get("netclasses", []):
            row = (row[0], _joined(row[1]), *row[2:])
            if row[0] == "Default":
                # board_setup.py recognises the Default row by this nets cell.
                classes[0] = (row[0], "everything not listed", *row[2:])
            else:
                classes.append(row)
        rules = self.fab_rules(cons, classes)
        return order, cons, stack, classes, rules

    def fab_rules(self, cons, classes):
        """Derived rules first, then the profile's, then the board's own. A
        board rule with a derived rule's NAME replaces it -- the way to
        state an exception (one net exempted from a no-via class)."""
        derived = []
        for name, val, basis in cons:
            if name.lower() == "hole to board edge" and val is not None:
                derived.append(("hole to board edge",
                                f'(rule "fab: hole to board edge"\n'
                                f'  (constraint physical_hole_clearance (min {val}mm))\n'
                                f'  (condition "B.Layer == \'Edge.Cuts\'"))',
                                f"{basis}. Board Setup has no field for it."))
        for cls, nets, trk, clr, via, _note in classes:
            m = re.search(r"inside ([A-Za-z0-9_]+)'s", nets)
            if m and clr is not None:
                ref = m.group(1)
                derived.append((f"{cls} class inside {ref}",
                                f'(rule "fab: {cls} class inside {ref}"\n'
                                f'  (constraint clearance (min {clr}mm))\n'
                                f'  (condition "A.intersectsCourtyard(\'{ref}\') && '
                                f'B.intersectsCourtyard(\'{ref}\')"))',
                                f"A net class cannot say 'inside {ref}', so the "
                                f"{cls} class carries no nets and its clearance "
                                f"applies where both items touch {ref}'s "
                                "courtyard. Custom rules outrank net classes."))
            if via and "none" in str(via).lower():
                derived.append((f"{cls} class has no vias",
                                f'(rule "fab: {cls} class has no vias"\n'
                                f'  (constraint disallow via)\n'
                                f'  (condition "A.NetClass == \'{cls}\'"))',
                                f"The {cls} class takes no via (Net classes table)."))
        own = list(self.fab.RULES) + list(self.B.FAB.get("rules", []))
        names = set()
        for title, r, _ in own:
            m = re.search(r'\(rule "([^"]+)"', r or "")
            if not m:
                die(f"{self.id}: custom rule '{title}' has no (rule \"<name>\" ...) text")
            names.add(m.group(1))
        return [d for d in derived if f"fab: {d[0]}" not in names] + own

    def fab_md(self):
        if not self.fab:
            return None
        F, P = self.B.FAB, self.fab
        order, cons, stack, classes, rules = self.fab_tables()
        cells = ([c for _, c, _ in order] + [v for _, v, _ in cons] +
                 [x for r in stack for x in r[:2]] +
                 [x for r in classes for x in r[2:5]])
        n_unset = sum(1 for c in cells if c is None or c == "")
        self.fab_unset = n_unset
        # board_setup.py parses these tables cell by cell.
        for tbl, name in ((order, "order"), (cons, "constraints"), (stack, "stackup"),
                          (classes, "netclasses")):
            for r in tbl:
                for c in r:
                    if "|" in str(c) or "\n" in str(c):
                        die(f"{self.id} FAB {name} row '{r[0]}': a cell holds '|' or a "
                            f"line break, which breaks the table board_setup.py reads")
        L = ["# Fabrication rules — what to order, and what KiCad must enforce", "",
             f"**Fab house and service:** {_v(P.HOUSE)}. "
             f"**Profile:** `{P.NAME}` — {_v(P.READ_NOTE)}.", "",
             "Every value below is the fab's own, with the page it came "
             "from, or ours with the reason. Nothing here is typed by hand: "
             "`tools/board_setup/board_setup.py` puts the Constraints, the "
             "Physical Stackup, the Net classes and the Custom DRC rules into "
             "KiCad, and refuses a page with an UNSET value. A rule that "
             "blocks the layout is a question in `../QUESTIONS.md`, never a "
             "local edit — do not loosen a number to make routing fit, and do "
             "not tighten one on the assumption the fab can do better.", ""]
        if getattr(P, "EXAMPLE", False):
            L += ["⚠ **EXAMPLE profile** — the numbers below are illustrative, not "
                  "any fab's own. Practise with them; do not order against them. "
                  "The concept session owes a profile of the real fab, and "
                  "`board_setup.py check` reports this as a QUESTION until it "
                  "exists.", ""]
        if n_unset:
            L += [f"⚠ **{n_unset} value(s) are UNSET.** The concept session "
                  "owes them; Board Setup cannot be applied until they are "
                  "filled.", ""]
        L += ["## What to choose on the order form", "",
              "| option | choice | why |", "|---|---|---|"]
        L += [f"| {o} | **{_v(c)}** | {w} |" for o, c, w in order]
        notes = F.get("order_notes") or self._order_notes(order, cons)
        L += ["", "**Order notes** (paste into the form's special requirements):",
              "", f"> {notes}", "",
              "## KiCad Board Setup → Design Rules → Constraints (mm)", "",
              "| constraint | value | basis |", "|---|---|---|"]
        L += [f"| {n} | **{_v(v)}** | {b} |" for n, v, b in cons]
        L += ["", "## KiCad Board Setup → Physical Stackup", "",
              "| layer | material / thickness | carries |", "|---|---|---|"]
        L += [f"| {_v(a)} | {_v(m)} | {c} |" for a, m, c in stack]
        L += ["", "## Net classes (recommended; the constraints above are the floor)", "",
              "| class | nets | track | clearance | via drill / pad | note |",
              "|---|---|---|---|---|---|"]
        L += [f"| {c} | {n} | {_v(t)} | {_v(k)} | {_v(v)} | {o} |"
              for c, n, t, k, v, o in classes]
        if rules:
            L += ["", "## Custom DRC rules — generated into `.kicad_dru`", "",
                  "A Board Setup constraint is board-wide. These are the rules "
                  "scoped to one net class, one area or one footprint, so they "
                  "live here and nowhere else. A relaxation goes down to the "
                  "fab's own floor and never below it.", ""]
            for title, rule, why in rules:
                L += [f"**{title}** — {why}", "", "```", rule, "```", ""]
            L += self.escape_lines()
        if F.get("why"):
            L += ["", "## Why these numbers", ""]
            L += [f"{i + 1}. {t}" for i, t in enumerate(F["why"])]
        L += ["", "## Sources", "", "| source | where | what it gave |", "|---|---|---|"]
        L += [f"| {n} | {w} | {g} |" for n, w, g in list(P.SOURCES) + list(F.get("sources", []))]
        L.append("")
        return "\n".join(L)

    @staticmethod
    def _order_notes(order, cons):
        """The order rows, restated as one paste-able line. Fab-agnostic: it
        says only what the table says, and nothing while a choice is UNSET."""
        if any(c is None or c == "" for _, c, _ in order):
            return ("UNSET -- the order-form table above still has UNSET "
                    "choices; there is nothing to paste yet.")
        return "; ".join(f"{k}: {v}" for k, v, _ in order) + "."

    # -- 03 08: pin accounting (only for a board with a PINOUT) -------------
    def pin_rows(self):
        """Rows of the pinout CSV. Columns used: Pin Number, Pin Name,
        Signal Name, Function (others are carried along)."""
        if not self.pinout:
            return []
        p = os.path.join(ROOT, self.pinout)
        if not os.path.exists(p):
            return []
        # A real CSV reader, not str.split: a Function cell with a comma in it
        # is quoted by the writer, and a naive split tears it into pieces.
        import csv
        lines = [ln for ln in open(p) if ln.strip() and not ln.startswith("#")]
        rows = list(csv.DictReader(lines))
        need = {"Pin Number", "Pin Name", "Signal Name", "Function"}
        if rows and not need <= set(rows[0]):
            die(f"{self.pinout}: columns {sorted(need - set(rows[0]))} missing")
        return [{k: (v or "").strip() for k, v in r.items()} for r in rows]

    def _classify(self, rows):
        """Unassigned pins, classified by PIN NAME. The Function column is
        the vendor's description and is only consulted where the board says
        so (SPARE_FUNCTION, SHARED_PADS)."""
        T, O = self.get("PIN_TREATMENT", {}), self.get("PIN_OPEN", {})
        spare_n = self.get("SPARE_PINS")
        spare_f = self.get("SPARE_FUNCTION")
        out = {"decided": [], "open": [], "unknown": [], "spare": [], "reserved": []}
        for r in rows:
            if r["Signal Name"]:
                continue
            nm, fn, pin = r["Pin Name"], r["Function"], r["Pin Number"]
            # Exact name first; then the name without its trailing digits
            # (VCC1, VCC2 ... share an answer); then the group up to the
            # first underscore (a hard macro's pads all get one answer).
            key = next((k for k in (nm, re.sub(r"\d+$", "", nm), nm.split("_")[0])
                        if k in T or k in O), None)
            if key in O:
                out["open"].append((pin, nm, O[key]))
            elif key in T:
                out["decided"].append((pin, nm, T[key]))
            elif re.match(self.get("RESERVED_FUNCTION") or r"RESERVED EMPTY", fn, re.I):
                out["reserved"].append((pin, nm, fn))
            elif (spare_n and re.search(spare_n, nm)) or (spare_f and re.search(spare_f, fn)):
                out["spare"].append(pin)
            else:
                out["unknown"].append((pin, nm, fn))
        return out

    def pins_md(self):
        """Every pin accounted for, or explicitly flagged as not."""
        rows = self.pin_rows()
        if not rows:
            return "# Pin accounting\n\nPinout not available — that is a hole, not an empty package.\n"
        sig = [r for r in rows if r["Signal Name"]]
        k = self._classify(rows)
        n = {x: len(v) for x, v in k.items()}
        tot = len(sig) + sum(n.values())
        L = ["# Pin accounting — every pin, or an explicit hole", "",
             "GENERATED from `03_pinout.csv`, so it cannot drift from the "
             "build. Anything below marked OPEN or UNKNOWN is a hole the "
             "concept session owes you -- **leave it unconnected and "
             "ERC-erroring.**", "",
             f"- **{len(sig)}** assigned signals (in `03_pinout.csv`)",
             f"- **{n['decided']}** unassigned pins with a decided treatment",
             f"- **{n['open']}** pins with an OPEN decision",
             f"- **{n['unknown']}** UNKNOWN — not classified by the generator",
             f"- **{n['spare']}** spare (no connect)",
             *([f"- **{n['reserved']}** RESERVED EMPTY — no connect, and "
                "NEVER to be assigned"] if n["reserved"] else []),
             f"- total {len(rows)} pins ({len(sig)}+{n['decided']}+{n['open']}"
             f"+{n['unknown']}+{n['spare']}+{n['reserved']} = {tot})", ""]
        pk = self.get("PKG_TOTAL")
        if pk and pk != len(rows):
            L += [f"⚠ The package has **{pk}** pins and the pinout lists "
                  f"**{len(rows)}**. Treat the difference as UNKNOWN.", ""]
        L += [f"## The {len(sig)} assigned signals", "",
              "> " + ", ".join(f"`{s}`" for s in _buses(r["Signal Name"] for r in sig)), "",
              "Enumerated because a hand count of a list like this comes back "
              "one short; counting is the generator's job, not yours.", ""]
        sh = self.get("SHARED_PADS")
        if sh:
            hits = [(r["Pin Number"], r["Pin Name"], r["Signal Name"])
                    for r in sig if re.search(sh[0], r["Function"])]
            if hits:
                L += ["## Signals on shared-function pads", "", sh[1], "",
                      "| pin | pad | signal |", "|---|---|---|"]
                L += [f"| {b} | `{nm}` | `{g}` |" for b, nm, g in sorted(hits, key=lambda x: _pin(x[0]))]
                L.append("")
        if k["reserved"]:
            L += ["## RESERVED EMPTY", "",
                  "Left empty ON PURPOSE (an escape channel, a keep-clear). Not "
                  "spare: a signal placed on one strands what it protects. "
                  "Draw them as no-connect.", "",
                  "| pin | pad | why |", "|---|---|---|"]
            L += [f"| {b} | `{nm}` | {f} |" for b, nm, f in k["reserved"]]
            L.append("")
        if k["open"]:
            L += ["## OPEN — decision owed to you", "", "| pin | pad | status |", "|---|---|---|"]
            L += [f"| {b} | `{nm}` | {t} |" for b, nm, t in sorted(k["open"], key=lambda x: _pin(x[0]))]
            L.append("")
        if k["unknown"]:
            L += ["## ⚠ UNKNOWN — the generator could not classify these", "",
                  "Treat exactly like OPEN: the concept session has not "
                  "considered the pin at all.", "",
                  "| pin | pad | function |", "|---|---|---|"]
            L += [f"| {b} | `{nm}` | {f} |" for b, nm, f in sorted(k["unknown"], key=lambda x: _pin(x[0]))]
            L.append("")
        L += ["## Decided", "", "| pin | pad | connects to |", "|---|---|---|"]
        L += [f"| {b} | `{nm}` | {t} |" for b, nm, t in sorted(k["decided"], key=lambda x: _pin(x[0]))]
        L += ["", f"## Spare ({n['spare']})", "",
              "No connect. " + ", ".join(sorted(k["spare"], key=_pin)), ""]
        return "\n".join(L)

    # -- netlist.json: the connectivity as data -----------------------------
    NC_TEXT = re.compile(r"^(unused:\s*)?(no[ -]connect|leave (it )?(unconnected|open|floating)|unconnected|NC\b)", re.I)

    def netlist(self):
        """Every part and every pin this handoff fixes, as data for the board
        session's tools (tools/sch): parts from the value bus; pin -> net from
        the pinout (PINOUT_REF), the connector tables and PINS. `nc` is a pin
        decided unconnected, `open` one the board must leave unconnected
        WITHOUT a no-connect flag (OPEN / UNKNOWN), `decided` an unassigned
        pin whose treatment is text. `prose_only` names the parts whose
        connections are still only words in 02_nets -- `complete` is true
        when there are none."""
        parts = {}
        for c in self.components():
            for ref in sorted(_refset([c[0]])):
                parts[ref] = dict(line=c[0], function=c[1], value=c[2], status=c[3],
                                  placeholder=c[3] == "tbd")
        pin_net, nc, open_, decided = {}, set(), set(), {}

        def put(ref, pin, net, where):
            k = (ref, str(pin))
            net = (net or "").strip()
            if not net or net in ("—", "-"):
                return
            if net.upper() == "NC":
                if k in pin_net:
                    die(f"netlist: {ref}.{pin} is {pin_net[k]} in one table and NC in {where}")
                nc.add(k)
                return
            if k in nc or (k in pin_net and pin_net[k] != net):
                die(f"netlist: {ref}.{pin} is {pin_net.get(k, 'NC')} in one table and {net} in {where}")
            pin_net[k] = net
        ref = self.get("PINOUT_REF")
        rows = self.pin_rows()
        if rows and ref:
            k = self._classify(rows)
            for r in rows:
                if r["Signal Name"]:
                    put(ref, r["Pin Number"], r["Signal Name"], "the pinout")
            for pin, _, text in k["decided"]:
                # "no connect but for the DNP strap R61" is a connection
                if self.NC_TEXT.match(text) and not re.search(r"\b(but|except|strap)\b", text.split(";")[0], re.I):
                    nc.add((ref, pin))
                else:
                    decided[f"{ref}.{pin}"] = text
            for pin, _, _ in k["open"] + k["unknown"]:
                open_.add((ref, pin))
            for pin in k["spare"] + [x[0] for x in k["reserved"]]:
                nc.add((ref, pin))
        offs = self.get("PIN_OFFSET") or {}
        for cref, _, _, pins in self.get("CONNECTORS", []):
            off = offs.get(cref, 0)
            for cell, net, _, _ in pins:
                for pin in _pins(cell):
                    put(cref, str(int(pin) + off) if off and pin.isdigit() else pin, net, f"connector {cref}")
        swap, through = {}, {}
        for pref, pins in (self.get("PINS") or {}).items():
            if isinstance(pins, (tuple, list)):
                if len(pins) != 2:
                    die(f"netlist: PINS {pref}: a tuple is a two-pin part either way round -- give two nets")
                pins = {"1": pins[0], "2": pins[1], "_swap": [["1", "2"]]}
            for pin, net in pins.items():
                if pin == "_swap":
                    swap[pref] = [list(map(str, g)) for g in net]
                elif pin == "_through":
                    through[pref] = net
                else:
                    put(pref, pin, net, "PINS")
        nets = {}
        for (r, pin), n in pin_net.items():
            nets.setdefault(n, []).append([r, pin])
        for n in nets:
            nets[n].sort(key=lambda x: (x[0], _pin(x[1])))
        # "_through": NC pins a track may run through (the vendor says so). Such
        # a pin stays in `nc` and may ALSO be drawn on one of the named nets.
        nc_through = {}
        for pref, t in through.items():
            tp = sorted({str(x) for x in t.get("pins", ())}, key=_pin)
            bad = [x for x in tp if (pref, x) not in nc]
            if bad or not tp:
                die(f"netlist: PINS {pref} _through: {', '.join(bad[:6]) or 'no pin'} -- every pin it names is 'NC' in PINS")
            lost = [n for n in t.get("nets", ()) if n not in nets]
            if lost or not t.get("nets"):
                die(f"netlist: PINS {pref} _through: {', '.join(lost[:6]) or 'no net'} -- every net it names has a pin in the netlist")
            if not t.get("source"):
                die(f"netlist: PINS {pref} _through needs its 'source': the vendor's page that lets a track through an NC pin")
            nc_through[pref] = dict(pins=tp, nets=list(t["nets"]), source=t["source"])
        covered = {r for r, _ in pin_net} | {r for r, _ in nc} | {r for r, _ in open_} \
            | set(self.get("PINS") or {})                # a fiducial is given, with no pins
        prose = sorted((r for r, p in parts.items() if not p["placeholder"] and r not in covered), key=_natkey)
        unknown = sorted(covered - set(parts), key=_natkey)
        return dict(board=self.board, title=self.B.TITLE, parts=parts, nets=nets,
                    nc=sorted([list(x) for x in nc], key=lambda x: (x[0], _pin(x[1]))),
                    open=sorted([list(x) for x in open_], key=lambda x: (x[0], _pin(x[1]))),
                    decided=decided,
                    rails=sorted(set(self.get("GROUND_NETS") or ("GND",)) | set(self.get("RAILS") or ())),
                    swap=swap, prose_only=prose, not_in_components=unknown,
                    complete=not prose and not open_ and not unknown,
                    # only where a board has one: an empty key would restale every other board
                    **({"nc_through": nc_through} if nc_through else {}))

    # -- lint -------------------------------------------------------------
    def lint(self, files):
        """Cross-checks that catch real gaps."""
        prob = []
        refs = _refset(c[0] for c in self.components())
        rows = self.pin_rows()
        pins = {r["Pin Number"] for r in rows}
        flat = " ".join(f"{s} {d} {n}" for _, s, d, n in self.get("NETS", []))
        netnames = {n for n, _, _, _ in self.get("NETS", [])}
        signames = ({r["Signal Name"] for r in rows if r["Signal Name"]}
                    | {r["Pin Name"] for r in rows})
        grounds = set(self.get("GROUND_NETS") or ("GND",))
        for m in _stray_designators(flat, refs | pins | netnames | signames | _decision_ids()):
            prob.append(f"net text references {m}, which has no COMPONENTS line")
        for cname, _, _, pinlist in self.get("CONNECTORS", []):
            for _, net, _, _ in pinlist:
                if net not in netnames and net not in grounds and net not in signames:
                    prob.append(f"{cname} pin net `{net}` is neither a NETS entry, "
                                f"a ground net, nor a pinout signal")
            if cname not in refs:
                prob.append(f"connector {cname} has no COMPONENTS line")
        for c in self.components():
            # 'C1, C2, C3' with '100 nF; 1 uF; 22 uF': netlist.json gives every
            # part all three, and the board session cannot set one Value.
            if len(_refset([c[0]])) > 1 and ";" in c[2]:
                prob.append(f"{c[0]}: one line, several parts, several values ({c[2]}) -- "
                            f"which part takes which? Give each its own line")
            # 'R39, R40' with '0 ohm: R39 fitted, R40 DNP': netlist.json gives
            # both parts the whole text, so a DNP test on it marks both DNP.
            named = _refset([c[0]]) & set(REFDES.findall(c[2]))
            if len(_refset([c[0]])) > 1 and named:
                prob.append(f"{c[0]}: one line, several parts, and the value names "
                            f"{', '.join(sorted(named))} ({c[2]}) -- every part gets the "
                            f"whole text; give each its own line")
        if rows:
            k = self._classify(rows)
            if k["unknown"]:
                prob.append(f"{len(k['unknown'])} pinout pins are UNKNOWN -- give each "
                            f"a PIN_TREATMENT or PIN_OPEN entry, or a spare pattern")
        for a in ("PINOUT", "DIAGRAM", "FLOORPLAN"):
            rel = self.get(a)
            if rel and not os.path.exists(os.path.join(ROOT, rel)):
                prob.append(f"{a} names {rel}, which does not exist -- run its generator")
        # a pair class whose gap is under its clearance: KiCad holds the pair's
        # own two nets at the clearance unless a rule lowers it (board1 Q15)
        fab = getattr(self.B, "FAB", None) or {}
        rules_text = " ".join(r[1] for r in fab.get("rules", []) if len(r) > 1)
        for row in fab.get("netclasses", []):
            m = re.search(r"\bgap ([\d.]+)", str(row[-1]))
            try:
                clear = float(row[3])
            except (ValueError, IndexError):
                continue
            if m and float(m.group(1).rstrip(".")) < clear and "isCoupledDiffPair" not in rules_text:
                prob.append(f"net class {row[0]}: pair gap {m.group(1)} < clearance {row[3]} and no "
                            f"rule lowers a pair's own clearance -- add one on A.isCoupledDiffPair()")
        if self.fab and getattr(self.fab, "EXAMPLE", False):
            prob.append(f"14_fab.md is built from the EXAMPLE profile {self.fab.NAME}: no "
                        "number on it is a real fab's (copy fabs/_blank.py for yours)")
        if getattr(self, "fab_unset", 0):
            prob.append(f"14_fab.md carries {self.fab_unset} UNSET value(s); "
                        "board_setup.py will refuse to apply it")
        if self.pinout and not self.get("PINOUT_REF"):
            prob.append("PINOUT has no PINOUT_REF: say which refdes it belongs to, or netlist.json "
                        "carries none of its pins")
        nl = self.netlist()
        if nl["not_in_components"]:
            prob.append(f"netlist.json gives pins for {', '.join(nl['not_in_components'][:6])}, "
                        f"which have no COMPONENTS line")
        if nl["prose_only"]:
            prob.append(f"netlist.json: {len(nl['prose_only'])} of {len(nl['parts'])} parts have their "
                        f"connections only in prose (PINS gives them as data)")
        # the two gates' notes: what did not block this publish and is still owed
        prob += self.rule_states()[2] + self.answers_gate()[1]
        if not os.path.exists(os.path.join(self.out, "QUESTIONS.md")):
            prob.append(f"kicad_project/{self.board}/QUESTIONS.md is missing -- the board "
                        "session has no channel back (tools/handoff/new_board.py creates it)")
        return prob

    # -- datasheets -----------------------------------------------------------
    def is_passive(self, mpn):
        """True when every COMPONENTS line naming this MPN is a resistor,
        capacitor or ferrite bead in a standard chip package. Deliberately
        conservative: an MPN that also appears on any other line keeps its
        datasheet. A passive datasheet needed for something else (a DC-bias
        curve, an ESR limit) goes in the board's DATASHEETS_EXTRA."""
        rows = [c for c in self.components() if mpn in c[2] or mpn in c[4]]
        return bool(rows) and all(PASSIVE_REF.match(r[0]) and PASSIVE_PKG.search(r[2])
                                  for r in rows)

    def datasheet_set(self, text):
        """Every indexed datasheet this handoff NAMES, plus the board's extras.

        WHY THE PDFs CROSS THE WALL: footprint work belongs to the board
        session, and its verify gate is a comparison against the vendor's
        recommended land pattern -- which lives in the datasheet, under
        reference/, which that session is denied. Quoting pad dimensions into
        an answer instead hands over numbers nobody on that side can re-check.
        So the document itself ships, hashed like every other source."""
        p = os.path.join(ROOT, DS_INDEX)
        if not os.path.exists(p):
            return []
        idx = json.load(open(p))
        extra = set(self.get("DATASHEETS_EXTRA", ()))
        want = extra | {k for k in idx if k in text and not self.is_passive(k)}
        out = []
        for k in sorted(want):
            m = idx.get(k)
            if not m:
                warn(f"{self.id} DATASHEETS_EXTRA names {k}, which is not in "
                     f"{DS_INDEX} -- fetch it with tools/parts/datasheet.py")
                continue
            if os.path.exists(os.path.join(ROOT, m["path"])):
                out.append((k, m))
            else:
                warn(f"{self.id}: {k} is indexed but {m['path']} is missing -- its "
                     "datasheet is NOT in this handoff (tools/parts/datasheet.py --refresh)")
        return out

    SIDECARS = (".pins.csv", ".tables.json", ".pages.json", ".land.json")

    @staticmethod
    def _sidecars(m):
        """tools/parts/extract.py's outputs beside a filed PDF: [(handoff name, repo path)].
        Candidates, never authority; published and hashed WITH the PDF so a reader's copy
        is the one the PDF's revision produced."""
        base = m["path"][:-4] if m["path"].lower().endswith(".pdf") else m["path"]
        return [(os.path.basename(base) + ext, base + ext) for ext in Board.SIDECARS
                if os.path.exists(os.path.join(ROOT, base + ext))]

    @staticmethod
    def _ds_name(m):
        """The file name in handoff/datasheets/: the filed PDF's own name, which
        datasheet.py already made path-safe (an MPN may contain '/')."""
        return os.path.basename(m["path"])

    @staticmethod
    def datasheets_md(ds):
        L = ["# Datasheets", "",
             "Every vendor document this handoff names, filed by MPN in "
             "`datasheets/`. Read a page with the Read tool's `pages` argument "
             "— do not go looking for these on the web, and do not re-download "
             "one: the copy here is the revision the design was decided "
             "against.", "",
             "**This is the authority a footprint is verified against.** "
             "`tools/fp/fp.py sign` records the sha256 below next to the "
             "footprint it verified, so a revision that moves under drawn work "
             "is caught by `tools/fp/fp.py check` rather than at fab.", "",
             "⚠ **Resistors, capacitors and ferrite beads in standard chip "
             "packages are deliberately not here.** 0201 through 2512: use "
             "KiCad's own stock footprint — do not fetch one, do not verify "
             "one, do not ask for the datasheet. **Everything else with two "
             "pads is normal work**: a diode's land is its own. A passive "
             "datasheet needed for something other than its footprint (a "
             "DC-bias curve, an ESR limit) IS a question.", "",
             "| MPN | manufacturer | file | sha256 | fetched | fetched from |",
             "|---|---|---|---|---|---|"]
        for mpn, m in ds:
            L.append(f"| `{mpn}` | {m.get('mfr') or '—'} | `datasheets/{Board._ds_name(m)}` | "
                     f"`{m['sha256']}` | {m.get('fetched', '—')} | {m.get('url') or '—'} |")
        if not ds:
            L += ["", "Nothing indexed yet."]
        L.append("")
        return "\n".join(L)

    # -- the changelog ------------------------------------------------------
    def new_answers(self):
        """The `## Qn` headings the answers file holds and the published
        07_answers.md does not (counted: a second answer under one Qn is new).
        A NEW ANSWER IS ITS OWN REVISION, never an amend of the head one: a
        board's tools reopen a walled routing group only on a revision AFTER
        the one its wall was written at, and a board that asked while working
        from the head revision would be answered under that same number (board
        1's Q97, 2026-11-23: written at rev 162, answered 12 minutes after rev
        162's first publish, amended into rev 162 -- the group stayed shut)."""
        p = os.path.join(ROOT, self.answers_rel)
        if not os.path.exists(p):
            return []
        qn = lambda text: collections.Counter(                       # noqa: E731
            m.group(0) for a in answer_topics(text) for m in [re.match(r"Q\d+", a["heading"])] if m)
        old = os.path.join(self.handoff, "07_answers.md")
        new, had = qn(open(p).read()), qn(open(old).read()) if os.path.exists(old) else collections.Counter()
        return sorted((new - had), key=lambda q: int(q[1:]))

    def changelog(self, pages):
        """Append-only publish log -- THE HANDOFF'S ONLY PUSH CHANNEL. It names
        the PAGES that changed (the board session can open those; it cannot
        open our sources). State lives in a JSON comment, never in the prose:
        `pages` (name -> hash), `note` (hash of the last RELEASE_NOTE), `moved`
        and `gone` (what the head revision lists) and `first` (when the head
        revision was FIRST published -- the amend window runs from there).
        A publish that carries a new answer is never an amend (new_answers)."""
        p = os.path.join(self.handoff, "CHANGELOG.md")
        prev, old = "", {}
        if os.path.exists(p):
            prev = open(p).read()
            m = re.search(r"<!--state (.*?)-->", prev)
            if m:
                old = json.loads(m.group(1))
        old_pages = old.get("pages", {})          # {} for a pre-"pages" state
        changed = sorted(k for k, v in pages.items() if old_pages.get(k) != v)
        # A page that DISAPPEARS has no key to differ -- and a handoff that
        # silently stops carrying a document is exactly the absence to name.
        gone = sorted(k for k in old_pages if k not in pages)
        if not changed and not gone and prev:
            return prev, False                    # nothing moved; log no noise
        amending = False
        earlier = ""
        now = datetime.datetime.now()
        stamp = now.strftime("%Y-%m-%d %H:%M")
        rev = prev.count("\n## rev ") + 1
        first = stamp
        m = re.search(r"## rev (\d+) -- ", prev)
        if m and old.get("first") and "moved" in old:
            age = (now - datetime.datetime.strptime(old["first"], "%Y-%m-%d %H:%M")).total_seconds()
            prior = set(old["moved"]) | set(old.get("gone", []))
            if age < AMEND_MIN * 60 and set(changed) | set(gone) <= prior and not self.new_answers():
                rev = int(m.group(1))
                rest = prev.split("-->\n", 1)[1].split("\n## rev ", 1)
                # the replaced entry's own note: kept below unless the new note
                # repeats it, so an amend never drops what the first publish said
                mo = re.search(r"### What actually changed\n\n(.*)", rest[0], re.S)
                earlier = mo.group(1).strip() if mo else ""
                prev = (prev.split("-->\n", 1)[0] + "-->\n" +
                        ("## rev " + rest[1] if len(rest) > 1 else ""))
                changed = sorted(set(old["moved"]) - set(gone))
                gone = sorted(set(old.get("gone", [])) | set(gone))
                first = old["first"]              # the window does not slide
                amending = True
        entry = [f"## rev {rev} -- {stamp}" + (" (amended)" if amending else ""), ""]
        if not prev and not amending:
            entry += ["First publish."]
        else:
            entry += ["Pages that changed since the previous revision:", ""]
            entry += [f"- `{k}`" for k in changed]
            if gone:
                entry += ["", "No longer published here:", ""]
                entry += [f"- `{k}`" for k in gone]
            entry += ["", "**Re-read them.** If you are mid-work, check "
                      "whether anything you have already drawn depends on these."]
            if "03_pinout.csv" in changed:
                entry += ["The pinout moved: a PIN MOVED (its regeneration "
                          "timestamp is normalised out of the hash)."]
        note = self.get("RELEASE_NOTE")
        nh = hashlib.blake2b(note.encode(), digest_size=8).hexdigest() if note else ""
        same = nh == old.get("note", old.get("_note"))
        # When amending, the replaced revision carried the note, so it is
        # always re-emitted -- but an UNCHANGED note on an amend describes the
        # first publish only, and the pages have moved since.
        if note and (amending or not same):
            entry += ["", "### What actually changed", "", note.strip()]
            if amending and same:
                warn(f"{self.id} amends rev {rev} with an UNCHANGED RELEASE_NOTE -- "
                     "it must describe every change since the previous revision.")
            if amending and earlier and earlier not in note:
                entry += ["", "Earlier in this revision (before the amend):", "", earlier]
        elif note:
            warn(f"{self.id} RELEASE_NOTE is unchanged since the previous "
                 "rev -- update or clear it; this rev lists pages only.")
        elif prev or amending:
            warn(f"{self.id} has no RELEASE_NOTE -- the board session gets "
                 "a bare page list and has to guess what moved.")
        state = {"pages": pages, "note": nh, "moved": changed, "gone": gone, "first": first}
        head = ("# Handoff changelog\n\nNewest first. Read this before "
                "resuming work; it is the only way you are told the handoff "
                "moved.\n\n")
        prev_body = prev.split("-->\n", 1)[1] if "-->" in prev else ""
        body = "\n".join(entry) + "\n\n"
        return head + f"<!--state {json.dumps(state)}-->\n" + body + prev_body, True

    # -- render, publish, check --------------------------------------------
    def render(self):
        """Everything the handoff folder holds except CHANGELOG and MANIFEST:
        (files: name -> text, copies: name -> repo-relative source,
        ds: [(mpn, index entry)]). publish() and check() both go through
        here, so they cannot disagree about what the handoff is."""
        files = {
            "01_components.md": self.components_md(),
            "02_nets.md": self.nets_md(),
            "04_deliberate.md": self.text_md("DELIBERATE", "Deliberate choices",
                                             "None recorded yet."),
            "05_open.md": self.text_md("OPEN", "Open questions",
                                       "Nothing open is recorded. If something "
                                       "you need is undecided, ask."),
            "07_answers.md": self.answers_md(),
            "15_reviews.md": self.reviews_md(),
            "09_connectors.md": self.connectors_md(),
            "10_layout.md": self.layout_md(),
        }
        if self.pinout:
            files["08_pin_accounting.md"] = self.pins_md()
        files["netlist.json"] = json.dumps(self.netlist(), indent=1, sort_keys=True) + "\n"
        if self.get("FLOORPLAN_ZONES"):
            files["floorplan.json"] = json.dumps(
                {"origin": "the board outline's top-left corner, mm; null = open on that side",
                 "zones": [{"name": z["name"], "rect": list(z["rect"]), "side": z.get("side", "F"),
                            "allow": list(z.get("allow", [])), "note": z.get("note", ""),
                            "source": z.get("source", "")} for z in self.get("FLOORPLAN_ZONES")]},
                indent=1) + "\n"
        if self.fab:
            order, cons, stack, classes, _rules = self.fab_tables()
            files["fab.json"] = json.dumps(
                {"profile": self.fab.NAME, "example": bool(getattr(self.fab, "EXAMPLE", False)),
                 "constraints": {n: {"value": v, "basis": b_} for n, v, b_ in cons},
                 "stackup": [{"layer": a_, "material": m_, "carries": c_} for a_, m_, c_ in stack],
                 "netclasses": [{"class": c_, "nets": n_, "track": t_, "clearance": k_, "via": v_, "note": o_}
                                for c_, n_, t_, k_, v_, o_ in classes]},
                indent=1) + "\n"
        if self.get("WORKMANSHIP"):
            files["rules.json"] = json.dumps([{"rule": r, "setting": v, "source": s_}
                                              for r, v, s_ in self.get("WORKMANSHIP")], indent=1) + "\n"
        found = self.findings()
        if found:
            files["findings.json"] = json.dumps(found, indent=1) + "\n"
        if self.get("BOOT"):
            files["12_boot.md"] = self.text_md("BOOT", "Boot sequence", "")
        fab = self.fab_md()
        if fab:
            files["14_fab.md"] = fab
        ds = self.datasheet_set("\n".join(files.values()))
        # AFTER the scan: this file lists every MPN and would match all of them.
        files["13_datasheets.md"] = self.datasheets_md(ds)
        files["00_READ_FIRST.md"] = self.read_first()
        copies = {}
        for attr, dst in (("PINOUT", "03_pinout.csv"), ("DIAGRAM", "06_block_diagram.svg"),
                          ("FLOORPLAN", "11_floorplan.svg")):
            rel = self.get(attr)
            if rel and os.path.exists(os.path.join(ROOT, rel)):
                copies[dst] = rel
        # DRAWINGS: something concept drew or measured that a rule cites, as
        # DATA beside the prose -- (file name, repo-relative source, what it
        # is). A rule that says "as drawn by concept" names its file here.
        drw = self.get("DRAWINGS") or ()
        if drw:
            L = ["# Drawings -- what concept drew, as data", "",
                 "Each file is the drawing a rule or an answer cites (`10_layout.md`, `07_answers.md`): the objects "
                 "themselves, in the routing plan's shape (tracks: net, layer, width, pts; vias: net, at, pad, drill; mm, "
                 "board coordinates). A drawing is evidence and a starting point, never copper to apply as it is: it was "
                 "checked against the board state its own header names.", "",
                 "| file | what it is |", "|---|---|"]
            for name, rel, what in drw:
                if not os.path.exists(os.path.join(ROOT, rel)):
                    die(f"{self.id} DRAWINGS names {rel}, which does not exist")
                self._drawing_checked(name, rel)
                copies["drawings/" + name] = rel
                L.append(f"| `drawings/{name}` | {what} |")
            files["16_drawings.md"] = "\n".join(L) + "\n"
        return files, copies, ds

    def _drawing_checked(self, name, rel):
        """A drawing that is new or changed since the published copy carries
        its proof: "checked": {"snapshot": "<id>-pcb", "gates": "PASS"} --
        the board's own gates, run on a scratch copy of that snapshot with
        the drawing applied (tools/review/README.md, 'A what-if drawing') --
        and that snapshot is the board's newest PCB snapshot when the
        snapshots are on this machine. Two drawings published on a typed rule
        list broke a fab rule the board's own copper showed within minutes."""
        src = os.path.join(ROOT, rel)
        pub = os.path.join(self.handoff, "drawings", name)
        if os.path.exists(pub) and open(pub, "rb").read() == open(src, "rb").read():
            return
        try:
            chk = (json.load(open(src)) or {}).get("checked") if rel.endswith(".json") else None
        except (ValueError, AttributeError):
            chk = None
        if not isinstance(chk, dict) or str(chk.get("gates", "")).upper() != "PASS" or not chk.get("snapshot"):
            die(f"{self.id} drawing {name} is new or changed and has no \"checked\": "
                "{\"snapshot\": \"<id>-pcb\", \"gates\": \"PASS\"} -- apply it to a scratch copy of the "
                "board's newest PCB snapshot and run the board's gates first (tools/review/README.md)")
        snaps = os.path.join(ROOT, "out", "reviews", self.board)
        if os.path.isdir(snaps):
            pcb = [d for d in os.listdir(snaps) if d.endswith("-pcb")]
            if pcb:
                newest = max(pcb, key=lambda d: os.path.getmtime(os.path.join(snaps, d)))
                if chk["snapshot"] != newest:
                    die(f"{self.id} drawing {name} was checked on {chk['snapshot']}; the board's newest "
                        f"PCB snapshot is {newest} -- re-run its gates there")

    def page_hashes(self, files, copies, ds):
        """name -> hash of every page as it will sit in the folder."""
        h = {n: _hb(t.encode()) for n, t in files.items()}
        h.update({n: _h(rel) for n, rel in copies.items()})
        h.update({"datasheets/" + self._ds_name(m): _hb(open(os.path.join(ROOT, m["path"]), "rb").read())
                  for _, m in ds})
        h.update({"datasheets/" + n_: _h(rel) for _, m in ds for n_, rel in self._sidecars(m)})
        return dict(sorted(h.items()))

    def publish(self):
        files, copies, ds = self.render()
        # The two gates, before anything is written: one line each, and the
        # line names what to run or to add.
        rulecheck, blocked, _ = self.rule_states()
        blocked = blocked + self.answers_gate()[0]
        if blocked:
            die("; ".join(blocked))
        pages = self.page_hashes(files, copies, ds)
        log, moved = self.changelog(pages)
        m = re.search(r"^## rev (\d+)", log, re.M)
        man = {"board": self.board, "rev": int(m.group(1)) if m else None,
               "pages": pages, "sources": self.manifest()}
        if rulecheck:
            # each rule's text hash and state, and the hash of the rulecheck
            # result that proved them: `--check` reads the same states back
            man["rulecheck"] = rulecheck
        manifest = json.dumps(man, indent=2) + "\n"
        # Build the whole folder beside the old one, then swap: a failure
        # anywhere above or below leaves the published handoff untouched.
        os.makedirs(self.out, exist_ok=True)
        new = tempfile.mkdtemp(prefix=".handoff-new-", dir=self.out)
        try:
            for n, t in {**files, "CHANGELOG.md": log, "MANIFEST.json": manifest}.items():
                with open(os.path.join(new, n), "w") as f:
                    f.write(t)
            for dst, rel in copies.items():
                os.makedirs(os.path.dirname(os.path.join(new, dst)), exist_ok=True)
                shutil.copy2(os.path.join(ROOT, rel), os.path.join(new, dst))
            os.makedirs(os.path.join(new, "datasheets"))
            for _, mm in ds:
                shutil.copy2(os.path.join(ROOT, mm["path"]),
                             os.path.join(new, "datasheets", self._ds_name(mm)))
                for n_, rel in self._sidecars(mm):
                    shutil.copy2(os.path.join(ROOT, rel), os.path.join(new, "datasheets", n_))
            os.chmod(new, 0o775)
            before = set(self._listing())
            old = None
            if os.path.isdir(self.handoff):
                old = self.handoff + ".old"
                shutil.rmtree(old, ignore_errors=True)
                os.rename(self.handoff, old)
            os.rename(new, self.handoff)
            if old:
                shutil.rmtree(old, ignore_errors=True)
        except BaseException:
            shutil.rmtree(new, ignore_errors=True)
            raise
        for f in sorted(before - set(self._listing())):
            print(f"   removed {f} (no longer published)")
        print(f"{self.id}: published rev {self.rev()} -> "
              f"{os.path.relpath(self.handoff, ROOT)}" + ("" if moved else " (nothing moved)"))
        for p in self.lint(files):
            print(f"  LINT: {p}")
        n_ph = sum(1 for c in self.components() if c[3] != "set")
        print(f"  {n_ph} placeholder/proposed component lines, {len(ds)} datasheets.")

    def _listing(self):
        """Relative paths of every file in the published folder."""
        out = []
        for d, _, fs in os.walk(self.handoff):
            out += [os.path.relpath(os.path.join(d, f), self.handoff) for f in fs]
        return out

    def check(self):
        """(fresh?, summary line, stale pages). Fresh = the folder on disk is
        exactly what the sources render to now."""
        p = os.path.join(self.handoff, "MANIFEST.json")
        if not os.path.exists(p):
            return False, f"{self.id}: STALE — never published", []
        files, copies, ds = self.render()
        now = self.page_hashes(files, copies, ds)
        disk = {}
        for rel in self._listing():
            if rel not in ("CHANGELOG.md", "MANIFEST.json"):
                disk[rel] = _hb(open(os.path.join(self.handoff, rel), "rb").read())
        bad = sorted(k for k in now if disk.get(k) != now[k])
        bad += sorted(f"{k} (on disk, not published)" for k in disk if k not in now)
        if bad:
            more = f" (+{len(bad) - 3} more)" if len(bad) > 3 else ""
            return False, f"{self.id}: STALE — {', '.join(bad[:3])}{more}", bad
        return True, f"{self.id}: fresh (rev {self.rev()})", []


def _override(rows, new, what):
    """Replace rows by their first cell (case-insensitive), append the rest."""
    rows = [tuple(r) for r in rows]
    idx = {r[0].lower(): i for i, r in enumerate(rows)}
    for r in new:
        i = idx.get(r[0].lower())
        if i is None:
            rows.append(tuple(r))
        else:
            rows[i] = tuple(r)
    return rows


def _refset(cells):
    """Every designator a COMPONENTS refdes cell names: 'R1..R24',
    'C3, C4', 'U5/U6' and plain 'J1' all expand."""
    out = set()
    for cell in cells:
        for tok in re.split(r"[,/\s]+", cell):
            m = re.fullmatch(r"([A-Z_]+)(\d+)\.\.(?:[A-Z_]+)?(\d+)", tok)
            if m:
                out |= {f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)}
            elif tok:
                out.add(tok)
    return out


def _members(pins):
    """[[ref, pin], ...] -> 'C18..C25, R40, U1 (13 pins)'."""
    n = {}
    for r, _ in pins:
        n[r] = n.get(r, 0) + 1
    runs, out = [], []
    for r in sorted(n, key=_natkey):
        m = re.fullmatch(r"([A-Z_]+)(\d+)", r)
        if m and runs and runs[-1][0] == m.group(1) and runs[-1][2] == int(m.group(2)) - 1 \
                and n[r] == 1 and runs[-1][3] == 1:
            runs[-1][2] = int(m.group(2))
        else:
            runs.append([m.group(1), int(m.group(2)), int(m.group(2)), n[r]] if m else [r, None, None, n[r]])
    for pre, a, b, k in runs:
        s = pre if a is None else f"{pre}{a}" if a == b else f"{pre}{a}..{pre}{b}" if b > a + 1 else f"{pre}{a}, {pre}{b}"
        out.append(s + (f" ({k} pins)" if k > 1 else ""))
    return ", ".join(out)


def _pins(cell):
    """The pins one table cell names: '7', 'A4, A9, B4, B9', 'S1..S4', '3..6'."""
    out = []
    for tok in re.split(r"[,/\s]+", str(cell).strip()):
        m = re.fullmatch(r"([A-Z_]*)(\d+)\.\.(?:[A-Z_]*)?(\d+)", tok)
        if m:
            out += [f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)]
        elif tok:
            out.append(tok)
    return out


def _natkey(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def _pin(p):
    """Sort key for a pin designator: BGA ball (row letters, then column
    number) or a plain pin number."""
    m = re.match(r"([A-Z]*)(\d+)$", p)
    return (m.group(1), int(m.group(2))) if m else (p, 0)


def _buses(names):
    """`d[0]`..`d[7]` -> `d[0..7]`; everything else sorted as is."""
    bus, out = {}, []
    for n in names:
        m = re.fullmatch(r"(.+)\[(\d+)\]", n)
        if m:
            bus.setdefault(m.group(1), []).append(int(m.group(2)))
        else:
            out.append(n)
    for b, ix in bus.items():
        ix.sort()
        if ix == list(range(ix[0], ix[-1] + 1)):
            out.append(f"{b}[{ix[0]}..{ix[-1]}]")
        else:
            out += [f"{b}[{i}]" for i in ix]
    return sorted(out)


def selftest(bid, timeout=1800):
    """The handoff-reader agent (.claude/agents/handoff-reader.md) on a COPY of the board's
    handoff, in a scratch folder outside the repository -- no CLAUDE.md, no other file of the
    project in reach: what a board session's first day would ask. Headless `claude -p`; the
    reply goes to out/selftest/<board>-rev<R>.md. Returns the number of questions, or None."""
    import shutil
    import tempfile
    b = Board(bid)
    agent = os.path.join(ROOT, ".claude", "agents", "handoff-reader.md")
    text = open(agent).read()
    m = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if not m:
        raise PublishError(f"{agent}: no frontmatter")
    desc = re.search(r"description:\s*>?\s*\n?(.*?)\n(?=\w+:)", m.group(1), re.S)
    desc = " ".join((desc.group(1) if desc else "Reads a board handoff.").split())
    if not shutil.which("claude"):
        raise PublishError("the claude CLI is not on PATH: spawn the handoff-reader agent from the session instead")
    tmp = tempfile.mkdtemp(prefix=f"selftest-{bid}-")
    try:
        shutil.copytree(b.handoff, os.path.join(tmp, "handoff"),
                        copy_function=lambda s_, d_: os.link(s_, d_) if s_.endswith(".pdf") else shutil.copy2(s_, d_))
        man = json.load(open(os.path.join(b.handoff, "MANIFEST.json")))
        rev = man.get("rev", "?")
        prompt = (f"Your handoff folder is ./handoff/ (board {bid}, revision {rev}). Read it as your "
                  "instructions say and reply in their format.")
        agents = {"handoff-reader": {"description": desc, "prompt": m.group(2), "tools": ["Read", "Grep", "Glob"]}}
        print(f"selftest {bid} rev {rev}: the handoff-reader agent, headless, on a copy in {tmp} ...", flush=True)
        r = subprocess.run(["claude", "-p", prompt, "--agents", json.dumps(agents), "--agent", "handoff-reader",
                            "--output-format", "text"], cwd=tmp, capture_output=True, text=True, timeout=timeout)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    out_dir = os.path.join(ROOT, "out", "selftest")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{bid}-rev{rev}.md")
    with open(out, "w") as f:
        f.write(r.stdout or "")
        if r.returncode:
            f.write(f"\n\n(claude exited {r.returncode}: {(r.stderr or '').strip()[-400:]})\n")
    if r.returncode:
        print(f"selftest {bid}: claude exited {r.returncode} -- {out}", file=sys.stderr)
        return None
    qs = re.findall(r"(?m)^###\s+Q\d+\s*[—-]\s*(.+)$", r.stdout or "")
    blocking = [q for q in qs if "BLOCKING" in q.upper() and "NOT BLOCKING" not in q.upper()]
    print(f"selftest {bid} rev {rev}: {len(qs)} question(s), {len(blocking)} blocking -> {os.path.relpath(out, ROOT)}")
    for q in qs:
        print(f"   {q.strip()}")
    return len(qs)


def main(argv):
    ap = argparse.ArgumentParser(
        description="Publish, or check, each board's handoff (see the module docstring).")
    ap.add_argument("--board", metavar="boardN", help="one board (board1, or its folder name)")
    ap.add_argument("--all", action="store_true", help="every board in tools/handoff/boards/")
    ap.add_argument("--check", action="store_true",
                    help="publish nothing: say whether each handoff is fresh; exit 1 if not")
    ap.add_argument("--selftest", action="store_true",
                    help="publish nothing: the handoff-reader agent reads the published handoff as a "
                         "board session's first day and lists every fact it lacks (headless claude -p; "
                         "spends tokens); exit 1 on any question")
    a = ap.parse_args(argv)
    ids = board_ids()
    if a.board:
        m = re.match(r"board\d+", a.board)
        want = m.group(0) if m else a.board
        if want not in ids:
            print(f"publish: no board '{want}' in tools/handoff/boards/ "
                  f"(have: {', '.join(ids) or 'none'})", file=sys.stderr)
            return 2
        ids = [want]
    elif not a.all and not a.check:
        ap.error("say which: --board boardN, or --all")
    if not ids:
        print("no boards: tools/handoff/boards/ is empty "
              "(create one with ./setup.sh new-board)")
        return 0
    rc = 0
    if a.selftest:
        n = [selftest(bid) for bid in ids]
        return 2 if any(x is None for x in n) else (1 if any(n) else 0)
    if a.check:
        res = []
        for bid in ids:
            try:
                b = Board(bid)
                ok, line, bad = b.check()
                res.append((ok, line, bad, [] if not ok else b.lint({})))
            except PublishError as e:
                res.append((False, f"{bid}: BROKEN — {e}", [], []))
        for _, line, _, _ in res:
            print(line)
        for ok, line, bad, lint in res:
            if not ok and bad:
                print(f"\n{line.split(':')[0]} — republish before answering any question:")
                print("\n".join(f"   {k}" for k in bad))
            for p in lint:
                print(f"  LINT {line.split(':')[0]}: {p}", file=sys.stderr)
        return 0 if all(r[0] for r in res) else 1
    for bid in ids:
        try:
            Board(bid).publish()
        except PublishError as e:
            print(f"publish: {bid}: {e}", file=sys.stderr)
            rc = 2
    # STATUS's generated block names each board's revision: a publish makes it
    # stale, and the doc lint then fails verify.sh long after the publish.
    status = os.path.join(ROOT, "tools", "status.py")
    if os.path.exists(status):
        r = subprocess.run([sys.executable, status], capture_output=True, text=True)
        if r.returncode:
            print(f"publish: tools/status.py failed: {r.stderr.strip()}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
