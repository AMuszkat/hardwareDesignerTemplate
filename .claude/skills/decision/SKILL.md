---
name: decision
description: >
  Record a design decision and propagate it to every home in one pass: STATUS
  Decided row, SPECS, value buses, diagram generators (REFLECTS, OPEN_CLAIMS),
  the handoff, HISTORY. Triggers on "we decided", "go with option", "change the
  part", "rename the net", "close the open item", "sign off", "accept the
  deviation", "update the spec", "the user chose".
---

# A decision, propagated

A decision that changes the architecture, a spec value, a net name, a part or
a hard line is **not finished until every home moves in the same pass**. Do
the steps in this order; each one feeds the next.

## 0. Is it yours to make?

**The autonomy switch says** (`bin/autonomy status`; ON by default,
`RELAY_PROTOCOL.md` §5). ON: a decision that came from a board session's
question, a study result or your own recommendation is yours -- the row says
`concept, autonomy`, and the turn's report names it so the user can veto --
unless it significantly moves cost (money, the layer count, the fab class, a
respin; the fab order always), or the problem is at the cap (`attempts`
answers on its topic since the user last decided): those you put in front of
the user, options and recommendation, with a push notification, and stop
until they choose. OFF: only the user makes a new decision; put the options
and your recommendation in front of them and stop.

**A part that replaces another, or removes a circuit, is checked against
what the old one did, not only against the problem it solves.** List every
job the old part did, the implicit ones included (a start-up or fallback
clock, a default state at power-up, a level or edge its loads relied on),
and check the new one against each: every load's input spec (levels, edge
rate, timing), the power-up and reset sequence it sits in, and the fab's
and assembler's rules for its package (pitch, mask web, cleaning). One
oscillator chosen for its accuracy alone lost the PMIC's start-up clock,
broke a buffer's input edge-rate limit and fell under the mask web; it was
reversed an hour later.

## 1. `design/STATUS.md`

- Add a row to the **Decided** table: `| D<n> | YYYY-MM-DD | **THE DECISION
  IN CAPITALS** (who decided, on what). The reasoning in two sentences; the
  rest goes to HISTORY. |` — newest first, `D<n>` one more than the highest
  id so far and never reused. Lint check 6 compares every generator's
  `REFLECTS` to the newest id.
- If it closes an open item: **delete the item from the Open section, tag
  and all.** A struck-through item that keeps its `{open:tag}` still counts
  as open.
- If it opens one: add it to Open with a new `{open:<tag>}`.

## 2. `design/SPECS.md` and `design/IMPLEMENTATION.md`

Numbers go in SPECS (value, limit, source, **H** for a hard line); how it
works goes in IMPLEMENTATION. Each fact in one place — the lint fails a
heading that appears in two authored docs.

## 3. The value buses

`studies/designpoint.py` (model parameters, each with its source) and
`studies/components_boardN.py` (the physical parts: refdes, function, value,
status `set`/`proposed`/`tbd`, note). A part decision is a row moving to
`set` with the study or datasheet page that set it.

If a model parameter moved: `.venv/bin/python studies/run_all.py --check`.
A drift you intended is `--check --bless` — after you have looked at it.

## 4. The diagram generators — EDIT them, then run them

For **every** generator in `tools/diagrams/`:

1. Open it and read it against the decision. Does it draw the old part, the
   old net name, the deleted block, the killed option?
2. Edit what is wrong. A deleted part loses its box and gains the wire that
   replaced it; an absence is a line of text, never a box.
3. Bump `REFLECTS` to the new Decided row's id (`"D<n>"`) — **only after step 1**.
   Bumping without reading is the one failure no check can see.
4. Drop any `OPEN_CLAIMS` tag the decision closed; add one it opened.
5. Run it.

## 5. The handoff

For each board the decision touches: edit `tools/handoff/boards/boardN.py`
(nets, connectors, layout rules, open/deliberate text), set `RELEASE_NOTE`
saying **which drawn work is now wrong**. **A value that changed is
searched for as TEXT, not only by refdes** (`grep -n '100 nF'
tools/handoff/boards/boardN.py`): a layout rule can name parts by their
value alone ("the VCC and VCCQ 100 nF capacitors"), and no lint sees it
(board 1's RV58.1). A layout rule or a drawing the
decision adds is tried on the board's newest PCB snapshot first, with the
board's own copper in place (`answer-question` step 2, "A geometric rule or
a drawing"). A clearance, width or layer allowance it grants goes out as a
custom DRC rule in the same publish, proven with `rulecheck.py`, never as
prose alone (`answer-question` step 2). Then

    .venv/bin/python tools/handoff/publish.py --board boardN
    .venv/bin/python tools/handoff/publish.py --check --all

**Before a board session starts on it** (a new board, or a revision that
adds a page, a connector or a block), self-test the handoff:

    .venv/bin/python tools/handoff/publish.py --board boardN --selftest

The `handoff-reader` agent reads a copy of the published folder, outside the
repository, as a board session's first day would, and lists every fact it
lacks as QUESTIONS.md-shaped entries (`out/selftest/boardN-revR.md`; about
four minutes, headless `claude -p`, it spends tokens). Each one is a defect
in the generator, fixed the way the `answer-question` skill fixes a real
question — before the board session has to ask it.

## 6. `history/HISTORY.md`

Append `### Decision D<n>, YYYY-MM-DD — <title>`: what was decided, the options that
lost and why, the numbers it rested on with their sources. Nothing in HISTORY
is ever edited afterwards.

## 7. Prove it

    .venv/bin/python tools/status.py
    ./verify.sh          # headline regression, doc lint, diagram tests and text check

All clean, then tell the user — and, if the relay is on and a board's drawn
work moved, ring that board with the revision.
