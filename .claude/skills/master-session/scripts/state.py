"""The master session's state file: its only writer, and the Stop decision read from it.

    python -X utf8 -I state.py [--state FILE] [--session ID] <command> ...

The owning master records what changed; the Stop hook (`stop`) and the panel only read, with one
exception: `stop` keeps the `resume` field (the owner's transcript path, and the one session it told to
`reclaim`), so the role survives a restarted conversation.
`stop` takes the app's Stop message on stdin and prints one JSON line:
{"decision": "allow"} or {"decision": "refuse", "reason": ...}, plus "warning" when
the state file is damaged or unreadable. With no state file (no master has run `init`
on this PC) it allows and says nothing. It always exits 0 and never refuses on a failure.
"""
import argparse
import contextlib
import copy
import io
import json
import os
import re
import shlex
import shutil
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

FLOOR_ENV = "WORKTREE_DISK_FLOOR_GB"  # the same floor RH's low-disk worktree hook reads
DEFAULT_FLOOR_GB = 5.0
STATE_ENV = "MASTER_SESSION_STATE"
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
NOW_ENV = "MASTER_SESSION_NOW"  # a fixed clock, for tests
RUN = "python -X utf8 -I scripts/"  # how the master runs a script of this skill, from the skill's folder
# On Windows a replace fails while a reader (the panel, the hook) has the file open: retry for about two seconds.
SAVE_TRIES = 40
SAVE_WAIT = 0.05

# Row ids and freeze reasons that lead.py writes and this store reads.
GO = "go:"                    # queue row: one go from RH for a group
BUILD = "build:"              # queue row: tickets under a spec, the master's to start
HELD = "held:"                # queue row: one held issue as one question
GRILL_OPEN = "grill open"     # frozen reason: "grill open: <session>"
GRILL_NEEDED = "grill needed"  # frozen reason: "grill needed: #n #m"
SPEC_CHECK = "spec check: "   # frozen reason while a published spec waits for its check
UNSORTED = "unsorted"         # the group of issues with no listed area: never frozen

# name -> (key field, other fields). Every row is a dict; `add` upserts by key.
COLLECTIONS = {
    "queue": ("id", ("text", "group", "kind", "state")),      # next items, ranked
    # running sessions; `command`: the one it is owed, or `no_command`: why it has none; `pr`: the PRs it opened
    # (`merged` and `landed` follow them); `wait`: {for, since} while its next step waits on the session's own turn
    "running": ("id", ("group", "kind", "deadline", "command", "no_command", "pr")),
    "prs": ("number", ("line", "rung", "checks", "approved", "head")),  # PRs waiting on RH (merges.py)
    "go": ("group", ("line",)),                               # groups waiting for RH's go
    "frozen": ("group", ("reason",)),                         # frozen groups
    "waiting": ("id", ("line",)),                             # sessions waiting on RH
    "jobs": ("id", ("line",)),                                # job asks
}
QUEUE_STATES = ("ready", "needs-rh", "blocked")
# Options parsed under another name: `state` is the file option's, `command` the subcommand's.
FLAG_DESTS = {("queue", "state"): "item_state", ("running", "command"): "owed_command"}
KINDS_HELP = "build (adds a PR, counts against both limits), triage (counts against the session cap) or any other word"
CAPPED_KINDS = ("build", "triage")  # sessions that work unattended: each takes a place under the session cap
OWED_KINDS = ("build", "triage", "grill", "wayfinder")  # Pocock routes: the work arrives as a command, the second message
# An `implement` for one issue or ticket (not `implement-spec`): refused while lead.py read that issue as blocked.
IMPLEMENT_ISSUE = re.compile(r"^/mattpocock-skills:implement\s+#?(\d+)\b")
RETRO = "/mattpocock-skills:retro"  # owed to every landed build session, after its cleanup and before its archive
RETRO_KINDS = ("build",)
RETRO_ISSUE = "Retro candidates"    # the repo's pinned issue the master writes the candidates on
# What the master does with a landed session, in order. `retro` and `candidates` only for a build session.
LANDED_STEPS = ("cleanup", "retro", "candidates", "archive")
# Closeout's recorded steps, in order. Its first step, start nothing new, holds from `closeout start` on.
CLOSEOUT_STEPS = ("question", "fixes", "landed", "handoff", "said")
CLOSEOUT_LINE = "Closeout done. Compact me or start a new master."
HANDOFF_DIR = r".scratch\handoffs"  # in the ledger repo
START_WAIT = "its start turn to end"  # the wait a session starts in: its command is due once that turn ended
RETRO_WAIT = "its retro report"       # the wait after its retro is sent: the candidates step is due with the report
DIGEST_HEAD = "Since I asked"
# A tracked session's place in the flow (`running step`), and what its blocker may wait on. `none`: no blocker.
STEPS = ("grill", "spec", "tickets", "build", "pr", "merge", "retro", "archive")
BLOCKERS = ("rh", "session", "pr", "check")
FINISHING_STEPS = ("retro", "archive")  # grey in the table, like a landed session
COLOURS = ("red", "amber", "green", "grey")  # the table's order
STALL_HOURS = 12  # a row on one step this long is stalled: the Stop hook sends the master back
# Commands `batch` takes no line of: they read, or they decide who owns the file.
NOT_IN_BATCH = ("stop", "show", "inbox", "handoff", "blocked", "room", "init", "take", "reclaim", "batch")
RESUMED_HINT = ("You were the master and the app restarted this conversation: end your turn, and the Stop hook "
                "tells you whether to run `reclaim`.")


class Refused(Exception):
    """A command the store will not run; the message is for the caller."""


def default_state_path():
    return Path(os.environ.get(STATE_ENV) or Path.home() / ".claude" / "master-session" / "state.json")


def new_state(owner=None):
    return {
        "version": 1,
        "owner": owner,
        "paused": False,
        "handover": None,            # {words, at, from}: RH's words that moved the role here (`take`)
        "question": None,            # {id, short, explain, explain_short, recommendation, asked_at, about}; before: `full`
        "question_seq": 0,           # the last question id given out: q1, q2, ...
        "displaced": [],             # questions a hard stop displaced, the last one comes back first
        "nothing_needed_said": None,  # the master's "Nothing needs you: ..." line, until the next change
        **{name: [] for name in COLLECTIONS},
        "digest": [],                # "since I asked" lines not yet delivered to RH
        "digest_delivered": None,    # {at, lines}: the lines the store last printed for delivery
        "limits": {"prs": 5, "sessions": 6, "lowered_sessions": None, "lowered_reason": None},
        "blocked_notified": False,
        "retro": {"issue": None, "count": 0},  # the Retro candidates issue and how many wait on it for RH
        "closeout": None,            # {words, started_at, asked, done: {step: note}} from `closeout start` to `closeout end`
        "handoff_note": None,        # {file, at}: the last handoff note a closeout wrote
        "blocked_issues": [],        # {number, by}: issues with an open Blocked-by issue, as lead.py last read them
        # {transcript, at, offer: {session, at}}: the owner's transcript file as its last Stop message named it,
        # and the session `stop` told to reclaim. The one field `stop` writes.
        "resume": None,
        "reclaims": [],              # {from, to, at, transcript}: each time a resumed conversation took its role back
    }


def _check(state):
    """Raise ValueError unless `state` has the shape this store writes."""
    if not isinstance(state, dict):
        raise ValueError("not a JSON object")
    for name in COLLECTIONS:
        rows = state[name]
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError(f"'{name}' is not a list of objects")
    if not isinstance(state["digest"], list):
        raise ValueError("'digest' is not a list")
    if state["question"] is not None and not isinstance(state["question"], dict):
        raise ValueError("'question' is not an object")
    if not isinstance(state["displaced"], list) or not all(isinstance(q, dict) for q in state["displaced"]):
        raise ValueError("'displaced' is not a list of objects")
    if not isinstance(state["paused"], bool):
        raise ValueError("'paused' is not true or false")
    limits = state["limits"]
    if not isinstance(limits, dict):
        raise ValueError("'limits' is not an object")
    for key in ("prs", "sessions"):
        if not isinstance(limits.get(key), int):
            raise ValueError(f"limit '{key}' is not a number")
    if limits.get("lowered_sessions") is not None and not isinstance(limits["lowered_sessions"], int):
        raise ValueError("limit 'lowered_sessions' is not a number")
    if not isinstance(state["retro"], dict) or not isinstance(state["retro"].get("count"), int):
        raise ValueError("'retro' is not an object with a count")
    closeout = state["closeout"]
    if closeout is not None and not (isinstance(closeout, dict) and isinstance(closeout.get("done"), dict)):
        raise ValueError("'closeout' is not an object with its done steps")


def load(path):
    """The state at `path` with defaults filled in. OSError or ValueError if unusable."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("not a JSON object")
    state = {**new_state(), **raw}
    if isinstance(raw.get("limits"), dict):
        state["limits"] = {**new_state()["limits"], **raw["limits"]}
    if isinstance(raw.get("retro"), dict):
        state["retro"] = {**new_state()["retro"], **raw["retro"]}
    _check(state)
    return state


def save(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")  # one per write
    try:
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        for attempt in range(SAVE_TRIES):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == SAVE_TRIES - 1:
                    raise
                time.sleep(SAVE_WAIT)
    finally:
        tmp.unlink(missing_ok=True)  # gone already when the replace landed


# --- the Stop decision -------------------------------------------------------

def session_cap(limits):
    lowered = limits.get("lowered_sessions")
    return limits["sessions"] if lowered is None else lowered


def room(state):
    """What may start now under the two limits, with the lines that say so."""
    limits = state["limits"]
    prs, pr_limit, cap = len(state["prs"]), limits["prs"], session_cap(limits)
    working = sum(1 for s in state["running"] if s.get("kind") in CAPPED_KINDS and not is_landed(s))
    closing = closeout_next(state) if state["closeout"] else None
    free = 0 if state["closeout"] else max(0, cap - working)
    pile_full = prs >= pr_limit
    lowered = limits.get("lowered_sessions") is not None
    lines = []
    if state["closeout"]:
        lines.append("Closeout is on: start nothing new. Running sessions keep running. The one new session is "
                     f"closeout's own, for the retro fixes. Next closeout step: {closing or 'none, all done'}.")
    lines.append(f"PRs waiting on RH: {prs} of {pr_limit}." + (" Start no new building." if pile_full else ""))
    if pile_full:
        lines.append("  Still yours: read-only checks, triage preparation, keeping waiting PRs current.")
    lines.append(f"Sessions working: {working} of {cap}"
                 + (f" (cap lowered from {limits['sessions']}: {limits.get('lowered_reason') or 'no reason given'})"
                    if lowered else "") + ".")
    if state["closeout"]:
        why = "no session (closeout)"
    elif pile_full:
        why = "no build session (PR pile full)"
    elif not free:
        why = "no session (cap reached)"
    else:
        why = _count(free, "session", "sessions")
    lines.append(f"May start now: {why}" + (f"; {_count(free, 'triage session', 'triage sessions')}"
                                            if pile_full and free else "") + ".")
    landed = [{"id": s.get("id"), "prs": s["pr"], "next": landed_next(s)} for s in landed_sessions(state)]
    lines += [landed_line(s) + "." for s in landed_sessions(state)]
    lines += [f"No command, no reason: {s.get('id')}. Add: running add {s.get('id')} --command \"<line>\" "
              "(or --no-command \"<reason>\")." for s in unsettled(state)]
    approved = [p for p in state["prs"] if p.get("approved")]
    yours = [f"#{p.get('number')}" for p in merge_steps(state)]
    checks = [f"#{p.get('number')} ({p.get('checks') or 'not read'})" for p in approved if p.get("checks") != "green"]
    if yours:
        lines.append(f"Approved by RH, yours to merge: {' '.join(yours)} (merges.py merge <n> --repo <owner/name>).")
    if checks:
        lines.append(f"Approved by RH, waiting on checks: {' '.join(checks)}.")
    lines += [wait_line(state, w) for w in waits(state)]
    boxes = time_boxes(state)
    lines += [box["line"] for box in boxes]
    question = state["question"]
    if question:
        lines.append(f"Open question {question_name(question)} (asked {question.get('asked_at')}). "
                     f"RH answered it: {answered_how(question)}.")
    retro = state["retro"]
    if retro["count"]:
        lines.append(f"Retro candidates: {retro['count']} on issue #{retro['issue']}. RH sees them at closeout.")
    return {"prs": prs, "pr_limit": pr_limit, "sessions": working, "cap": cap,
            "lowered_reason": limits.get("lowered_reason") if lowered else None,
            "build_starts": 0 if pile_full else free, "other_starts": free, "lines": lines,
            "owed": [{"id": s.get("id"), "command": s.get("command")} for s in owed_commands(state)],
            "landed": landed, "closeout": closing, "closeout_on": bool(state["closeout"]),
            "waits": waits(state), "unsettled": [s.get("id") for s in unsettled(state)], "table": table(state),
            "overdue": [{"id": b["id"], "deadline": b["deadline"], "minutes": b["minutes"]}
                        for b in boxes if b["minutes"] is not None]}


def table(state):
    """The panel's session table: one row per running session with its colour, in order. Red: blocked on RH;
    amber: blocked on something else, or step or blocker not recorded (a row from an older master has neither);
    green: no blocker; grey: landed or finishing. Inside a colour, longest wait first."""
    rows = []
    for s in state["running"]:
        blocker = s.get("blocker") if isinstance(s.get("blocker"), dict) else None
        unknown = not s.get("step") or "blocker" not in s
        if is_landed(s) or s.get("step") in FINISHING_STEPS:
            colour = "grey"
        elif blocker and blocker.get("on") == "rh":
            colour = "red"
        elif blocker or unknown:
            colour = "amber"
        else:
            colour = "green"
        stalled = colour != "grey" and not unknown and _stalled(s.get("step_since"))
        rows.append({"id": s.get("id"), "name": s.get("name"), "link": s.get("link"), "step": s.get("step"), "blocker": blocker,
                     "colour": colour, "unknown": unknown, "stalled": stalled,
                     "explain": s.get("explain"), "recommendation": s.get("recommendation"),
                     "since": (blocker or {}).get("since") or s.get("step_since")})
    # Unknown rows have no time: they sort as the oldest, so a gap in the records is seen first.
    return sorted(rows, key=lambda r: (COLOURS.index(r["colour"]), r["since"] or ""))


def owed_commands(state):
    """Running sessions whose recorded command is not confirmed run: each is the master's step, never RH's.

    A row with no `command` (a mechanical session, or one written by a master on the older skill text) owes nothing.
    """
    return [s for s in state["running"] if s.get("command") and not s.get("command_sent")]


def unsettled(state):
    """Running sessions this store recorded with neither a command nor a reason for none: the master's step.
    A row written before that rule (no mark) is left alone."""
    return [s for s in state["running"] if s.get("command_missing")]


def is_waiting(row):
    """True while the row's next step is recorded as waiting on something that is not the master's to do."""
    return isinstance(row.get("wait"), dict)


def waits(state):
    """Every recorded wait, sessions first then PRs: {id, for, since}. Shown by `room` and the panel, so none is silent."""
    out = [{"id": s.get("id"), "for": s["wait"].get("for"), "since": s["wait"].get("since")}
           for s in state["running"] if is_waiting(s)]
    return out + [{"id": f"PR #{p.get('number')}", "for": p["wait"].get("for"), "since": p["wait"].get("since")}
                  for p in state["prs"] if is_waiting(p)]


def wait_line(state, wait):
    sid = wait["id"]
    if str(sid).startswith("PR #"):
        return f"Waiting on {sid} since {wait['since']}: {wait['for']}. Over: prs wake {sid[4:]}."
    row = next((s for s in state["running"] if s.get("id") == sid), {})
    start = row.get("command") and not row.get("command_sent") and not is_landed(row)  # then its command is due
    return (f"Waiting on session {sid} since {wait['since']}: {wait['for']}. "
            f"Over: running {'started' if start else 'wake'} {sid}.")


def merge_steps(state):
    """PRs RH approved whose checks were green when last read: the merge is the master's step, never RH's."""
    return [p for p in state["prs"] if p.get("approved") and p.get("checks") == "green" and not is_waiting(p)]


def _now():
    return os.environ.get(NOW_ENV) or datetime.now().isoformat(timespec="seconds")


def question_name(question):
    """`q7: Merge PR 12?`, or the short form alone for a question recorded before ids."""
    return f"{question['id']}: {question.get('short')}" if question.get("id") else str(question.get("short"))


def answered_how(question):
    return f"answered {question['id']}" if question.get("id") else f"answered \"{question.get('short')}\""


def _due(session):
    """When the session's time box ends, or None when its `deadline` text is no time this store reads.
    A time of day alone ("14:30") is on the day the deadline was recorded (`deadline_at`), else today."""
    text = str(session.get("deadline") or "").strip()
    try:
        return datetime.fromisoformat(text) if len(text) > 8 else datetime.combine(
            datetime.fromisoformat(session.get("deadline_at") or _now()).date(),
            datetime.strptime(text, "%H:%M").time())
    except (TypeError, ValueError):
        return None


def _span(minutes):
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 1440:
        return f"{minutes // 60} h {minutes % 60} min"
    return f"{minutes // 1440} d {minutes % 1440 // 60} h"


def time_boxes(state):
    """One entry per running session whose time box is over, or whose deadline cannot be compared with the
    clock: {id, deadline, minutes (None when unreadable), line}. A landed session has no time box left."""
    out, now = [], datetime.fromisoformat(_now())
    for s in state["running"]:
        if not s.get("deadline") or is_landed(s):
            continue
        sid, due = s.get("id"), _due(s)
        if due is None:
            out.append({"id": sid, "deadline": s["deadline"], "minutes": None, "line": (
                f"Time box of {sid} until \"{s['deadline']}\": not a time this store reads (HH:MM or "
                "YYYY-MM-DDTHH:MM). Compare it with the clock yourself.")})
            continue
        try:
            over = int((now - due).total_seconds() // 60)
        except TypeError:  # one of the two carries a time zone
            over = int((now.replace(tzinfo=None) - due.replace(tzinfo=None)).total_seconds() // 60)
        if over > 0:
            out.append({"id": sid, "deadline": s["deadline"], "minutes": over, "line": (
                f"Time box over: {sid} was due {s['deadline']}, {_span(over)} ago. No report yet: its open asks are "
                f"UNKNOWN until it reports; get what you can read-only and move on. It reported: running add {sid} "
                "--deadline none.")})
    return out


def _stalled(since):
    try:
        return (datetime.fromisoformat(_now()) - datetime.fromisoformat(since)).total_seconds() > STALL_HOURS * 3600
    except (TypeError, ValueError):
        return False


def owed_line(session):
    return f"Command not sent: {session.get('id')} is owed `{session.get('command')}`"


# --- landed sessions and closeout --------------------------------------------

def is_landed(session):
    """True once every PR the session recorded is merged. A row with no `pr` (a session with no PR, or one
    written by a master on the older skill text) never lands: archiving it stays a question to RH."""
    prs = session.get("pr")
    return bool(prs) and isinstance(prs, list) and set(prs) <= set(session.get("merged") or [])


def landed_sessions(state):
    return [s for s in state["running"] if is_landed(s)]


def landed_next(session):
    """The landed session's next step: the first of LANDED_STEPS not done."""
    done = session.get("landed") or []
    steps = LANDED_STEPS if session.get("kind") in RETRO_KINDS else ("cleanup", "archive")
    return next(step for step in steps if step not in done)


def _prs(numbers):
    return ("PR " if len(numbers) == 1 else "PRs ") + " ".join(f"#{n}" for n in numbers)


def landed_line(session):
    return f"Landed: {session.get('id')} ({_prs(session['pr'])} merged), next: {landed_next(session)}"


def mark_merged(state, number):
    """Record that PR `number` is merged on each running session that opened it. Returns one line per such
    session: that it has landed, or how many of its PRs are still open."""
    said = []
    for session in state["running"]:
        prs = session.get("pr")
        if not isinstance(prs, list) or number not in prs:
            continue
        was = is_landed(session)
        session["merged"] = sorted({*(session.get("merged") or []), number})
        if is_landed(session):
            if not was:
                session.pop("wait", None)  # what it waited on is behind it: its landed steps start now
                _no_longer_waiting(state, session.get("id"))
            said.append(f"session {session.get('id')} has landed, next: {landed_next(session)}"
                        + ("" if was else f" (its steps are yours, in order: {', '.join(LANDED_STEPS)})"))
        else:
            left = [n for n in prs if n not in session["merged"]]
            said.append(f"session {session.get('id')} has not landed yet: {_prs(left)} still open")
    return said


def landed_reason(state, session):
    """What the master does now for a landed session, and how it records it."""
    sid, step, run = session.get("id"), landed_next(session), f"{RUN}state.py"
    more = len(landed_sessions(state)) - 1
    head = (f"session {sid} has landed ({_prs(session['pr'])} merged) and its next step is yours, untouched"
            + (f" ({more} more landed after it)" if more > 0 else "") + ": ")
    wait = (" You can only wait on the session (its turn still runs, or its report has not come): "
            f"`{run} running wait {sid} --for \"<what you wait for>\"`, then end your turn; its note brings you back.")
    if step == "cleanup":
        return head + (
            "confirm its cleanup: its worktree, its local branches and the merged remote branch are gone "
            f"(the after-merge rule). All gone: `{run} landed {sid} cleanup`. Something left: tell the session to "
            "clean it up and report." + wait)
    if step == "retro":
        return head + (
            f"send it `{RETRO}` through peer-slash as the whole message, confirm it ran "
            f"(references/pocock-flow.md, Sending), then `{run} running sent {sid}`. The session reports its "
            "candidates to you and implements nothing." + wait)
    if step == "candidates":
        return head + (
            f"write the candidates its retro reported on the pinned \"{RETRO_ISSUE}\" issue (one line each with the "
            "session and the date; a repeat raises that line's count), then "
            f"`{run} landed {sid} candidates <how many> --issue <the issue's number>`. "
            "None of this is a question to RH." + wait)
    return head + (
        f"archive it without asking RH (`archive_session`), move its roster row to Archive, then "
        f"`{run} landed {sid} archived --title \"<its title>\"`: that adds the digest line." + wait)


def closeout_next(state):
    """The first closeout step not recorded done, or None when all are (or closeout is off)."""
    if not state["closeout"]:
        return None
    return next((step for step in CLOSEOUT_STEPS if step not in state["closeout"]["done"]), None)


def closeout_verdict(state):
    """The Stop decision while closeout is on: its next step, ahead of the queue."""
    step, run, retro = closeout_next(state), f"{RUN}state.py", state["retro"]
    if step is None:
        return {"decision": "allow", "why": "closeout done"}
    head = f"Master session: Closeout is on and its next step is yours ({step}): "
    if step == "question":
        asked = [q for q in [state["question"], *state["displaced"]] if q and q.get("closeout")]
        if state["question"] and asked:
            return {"decision": "allow", "why": "closeout waits on RH's retro answer"}
        if state["closeout"].get("asked"):
            return {"decision": "refuse", "reason": head + (
                f"RH answered the retro question. Record his answer on the \"{RETRO_ISSUE}\" issue, "
                f"then `{run} closeout done question`.")}
        how = "ask --closeout --displace" if state["question"] else "ask --closeout"
        return {"decision": "refuse", "reason": head + (
            f"ask RH ONE question that lists the retro candidates on issue #{retro['issue']} "
            f"({retro['count']} recorded), each repeat as one line with its count, with your pick of the ones to fix. "
            f"Record it with `{run} {how} --short ... --explain ... --explain-short ... --pick ...`, then end your "
            f"turn. No candidates on the issue: `{run} closeout done question --skip \"no candidates\"`.")}
    if step == "fixes":
        return {"decision": "refuse", "reason": head + (
            "start ONE new sub-session for the retro fixes RH chose: pointer brief with the chosen list and the "
            f"\"{RETRO_ISSUE}\" issue, \"Received.\", then its route's command (references/pocock-flow.md). Build "
            f"nothing here or in a landed session. Then `{run} closeout done fixes --session <its id>`. "
            f"RH chose none: `{run} closeout done fixes --skip \"<why>\"`.")}
    if step == "landed":
        landed = landed_sessions(state)
        due = [s for s in landed if not is_waiting(s)]
        if due:
            return {"decision": "refuse", "reason": "Master session: Closeout, finish every landed session: "
                    + landed_reason(state, due[0])}
        if landed:
            return {"decision": "allow", "why": "closeout waits on a landed session's turn"}
        return {"decision": "refuse", "reason": head + f"no landed session is left. Record it: `{run} closeout done landed`."}
    if step == "handoff":
        return {"decision": "refuse", "reason": head + (
            "bring the state file and the ledger up to date, then write the handoff note in the ledger repo at "
            f"`{HANDOFF_DIR}\\<date>-<time>.md`: paste what `{run} handoff` prints and fill in each TO ADD line. "
            f"Then `{run} closeout done handoff --file <the note's path>`.")}
    return {"decision": "refuse", "reason": head + (
        f"end with the one line `{CLOSEOUT_LINE}` and record it with `{run} closeout done said`.")}


def handoff_text(state, now=None):
    """The state-derived part of the handoff note, as Markdown. TO ADD lines are the master's to fill in."""
    now = now or datetime.now().isoformat(timespec="minutes")

    def part(title, lines, to_add=None):
        return [f"## {title}", "", *(lines or ["None."]), *([f"TO ADD: {to_add}"] if to_add else []), ""]

    running = []
    for s in state["running"]:
        bits = [str(s.get("group") or "no group"), str(s.get("kind") or "no kind")]
        if isinstance(s.get("pr"), list) and s["pr"]:
            bits.append(_prs(s["pr"]))
        if is_landed(s):
            bits.append(f"landed, next: {landed_next(s)}")
        if s.get("command") and not s.get("command_sent"):
            bits.append(f"command not sent: {s['command']}")
        if s.get("no_command"):
            bits.append(f"no command: {s['no_command']}")
        if is_waiting(s):
            bits.append(f"the master waits on {s['wait'].get('for')} since {s['wait'].get('since')}")
        if s.get("deadline"):
            bits.append(f"time box until {s['deadline']}")
        running.append(f"- {s.get('id')}: {', '.join(bits)}. TO ADD: last verified state, with the time")
    question = []
    if state["question"]:
        q = state["question"]
        question = [f"- {q.get('short')} (asked {q.get('asked_at')}; pick: {q.get('recommendation') or 'none given'})"]
        question += [f"- comes back after it: {old.get('short')}" for old in reversed(state["displaced"])]
    out = [f"# Master session handoff, {now}", "",
           f"Owner: {state['owner']}. Paused: {'yes' if state['paused'] else 'no'}. "
           "Printed from the state file; the TO ADD lines are filled in by the master that wrote this note.", ""]
    out += part("Running", running)
    out += part("Waiting on RH", [f"- {line}" for line in waiting_on_rh(state)])
    approved = [p for p in state["prs"] if p.get("approved")]
    if approved:  # the master's: `merges.py merge`
        out += part("PRs RH approved, yours to merge",
                    [f"- PR {p.get('number')}: checks {p.get('checks') or 'not read'}; approved {p['approved']}"
                     for p in approved])
    out += part("Open question", question)
    out += part("Monitors and timers to re-arm",
                [f"- time box of {s.get('id')} until {s['deadline']}" for s in state["running"] if s.get("deadline")],
                "every other timer, monitor or scheduled task you set, with what it watches; or \"none\"")
    hand = state.get("handover")
    out += part("RH's hand-over words",
                [f"- \"{hand.get('words')}\" ({hand.get('at')}), role taken from {hand.get('from') or 'no one'}"]
                if hand else [],
                "his words naming the next master, word for word with the time; or \"none\"")
    retro = state["retro"]
    out += part("Retro candidates", [f"- {retro['count']} waiting on issue #{retro['issue']}"] if retro["issue"] else [])
    out += part("Since I asked (digest not yet delivered)", [f"- {line}" for line in state["digest"]])
    out += part("Frozen groups", [f"- {f.get('group')}: {f.get('reason')}" for f in state["frozen"]])
    out += part("Job asks", [f"- {j.get('line') or j.get('id')}" for j in state["jobs"]])
    limits = state["limits"]
    lowered = (f"; session cap lowered to {limits['lowered_sessions']}: {limits.get('lowered_reason')}"
               if limits.get("lowered_sessions") is not None else "")
    out += part("Limits", [f"- PRs {limits['prs']}, sessions {limits['sessions']}{lowered}"])
    closeout = state["closeout"]
    if closeout:
        done = ", ".join(f"{step} ({note})" for step, note in closeout["done"].items()) or "none"
        out += part("Closeout", [f"- started {closeout.get('started_at')} on RH's words \"{closeout.get('words')}\"; "
                                 f"done: {done}; next: {closeout_next(state) or 'none'}"])
    return "\n".join(out)


def disk_report(path, lowered):
    """Free disk at `path` against the worktree floor, and the limit command it calls for."""
    try:
        floor = float(os.environ.get(FLOOR_ENV, DEFAULT_FLOOR_GB))
    except ValueError:
        floor = DEFAULT_FLOOR_GB
    free = shutil.disk_usage(path).free / 1024**3
    low = free < floor
    shown = int(floor) if floor == int(floor) else floor
    line = f"Disk: {free:.1f} GB free at {path}, {'under' if low else 'above'} the {shown} GB worktree floor."
    if low and not lowered:
        line += f' Run: limit lower --reason "disk {free:.1f} GB free", and tell RH the line it prints.'
    elif lowered and not low:
        line += " If the cap was lowered for disk, run: limit restore."
    return {"free_gb": round(free, 1), "floor_gb": floor, "low": low, "line": line}


def untouched_steps(state):
    """Ready queue items the master may take now, within the two limits."""
    now = room(state)
    frozen = {f.get("group") for f in state["frozen"]}
    steps = []
    for item in state["queue"]:
        if item.get("state") != "ready":
            continue
        if item.get("kind") == "build" and (not now["build_starts"] or item.get("group") in frozen):
            continue
        if item.get("kind") in CAPPED_KINDS and not now["other_starts"]:
            continue
        steps.append(item)
    return steps


def waiting_on_rh(state):
    """One line per item that waits on RH, in the order to ask them.

    Sessions waiting on him first (a hard stop needs his yes); then, when the PR pile is full, a merge;
    then the plan's `needs-rh` rows, top row first. SKILL.md gives the same order (Ending a turn).
    A PR he approved is not his any more: its merge is the master's step (`merge_steps`), or it waits on its checks.
    """
    lines = [f"session {s.get('id')}: {s.get('line') or 'waiting on him'}" for s in state["waiting"]]
    prs = [f"PR {p.get('number')}: {p.get('line') or 'waiting on his decision'}"
           for p in state["prs"] if not p.get("approved")]
    if prs and len(state["prs"]) >= state["limits"]["prs"]:
        prs[0] = f"merge, the PR pile is full ({RUN}merges.py list shows it): {prs[0]}"
        lines, prs = lines + prs, []
    lines += [f"{i.get('text') or i.get('id')}" for i in state["queue"] if i.get("state") == "needs-rh"]
    asked = {i.get("id") for i in state["queue"]}  # a go the plan put in the queue is one item, not two
    lines += [f"go for group {g.get('group')}" for g in state["go"] if f"{GO}{g.get('group')}" not in asked]
    return lines + prs


def _count(n, one, many):
    return f"{n} {one if n == 1 else many}"


def blocked_report(state):
    """Whether every remaining step waits on RH, the line that tells him what waits, and whether to send it.

    Blocked: something waits on RH, no step is the master's to take, no session is still
    running and RH has not paused. `send` is true once per block: `notified` records it
    and only `answered` clears it.
    """
    offers = {f"{GO}{g.get('group')}" for g in state["go"]}  # a go the plan put in the queue counts as a group
    questions = sum(1 for i in state["queue"] if i.get("state") == "needs-rh" and i.get("id") not in offers)
    questions += len(state["waiting"])
    parts = []
    asks = [p for p in state["prs"] if not p.get("approved")]  # an approved PR is the master's merge, or waits on checks
    if asks:
        parts.append(_count(len(asks), "PR to approve", "PRs to approve"))
    if state["go"]:
        parts.append(_count(len(state["go"]), "group waiting for your go", "groups waiting for your go"))
    if questions or (state["question"] and not parts):
        parts.append(_count(questions or 1, "question", "questions"))
    blocked = (bool(parts) and not state["paused"] and not state["running"] and not owed_commands(state)
               and not untouched_steps(state) and not merge_steps(state))
    notified = bool(state.get("blocked_notified"))
    line = None
    if blocked:
        line = "Waiting on you: " + (parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}") + "."
    return {"blocked": blocked, "line": line, "notified": notified, "send": blocked and not notified}


def decide(state, message):
    """Allow or refuse a stop: the turn-end rule over one state and one Stop message."""
    if message.get("session_id") != state["owner"] or not state["owner"]:
        return {"decision": "allow", "why": "not the owner"}
    if state["paused"]:
        return {"decision": "allow", "why": "paused"}
    if message.get("stop_hook_active"):
        return {"decision": "allow", "why": "already sent back this turn"}
    # A step recorded as waiting on its session's turn is not untouched. A landed session's retro is its own step, below.
    owed = [s for s in owed_commands(state) if not is_landed(s) and not is_waiting(s)]
    if owed:
        first = owed[0]
        more = f" ({len(owed) - 1} more after it)" if len(owed) > 1 else ""
        return {"decision": "refuse", "reason": (
            f"Master session: session {first.get('id')} is owed its command and it is not confirmed run{more}: "
            f"`{first.get('command')}`. Send that line through peer-slash as the "
            "whole message, confirm it ran (references/pocock-flow.md, Sending), then record it: "
            f"`{RUN}state.py running sent {first.get('id')}`. Its turn still runs and you can only wait: "
            f"`{RUN}state.py running wait {first.get('id')} --for \"<what you wait for>\"`, then end your turn; "
            "its turn-end note brings you back."
        )}
    if state["closeout"]:
        return closeout_verdict(state)
    landed = [s for s in landed_sessions(state) if not is_waiting(s)]
    if landed:
        return {"decision": "refuse", "reason": "Master session: " + landed_reason(state, landed[0])}
    merges = merge_steps(state)
    if merges:
        n = merges[0].get("number")
        more = f" ({len(merges) - 1} more after it)" if len(merges) > 1 else ""
        return {"decision": "refuse", "reason": (
            f"Master session: RH approved PR #{n} and its checks were green{more}: the merge is your step, not a "
            f"question for him. Run `{RUN}merges.py merge {n} --repo <owner/name>`: it checks, merges on a yes and "
            f"records the drop; with no `merge_guard` set it merges nothing and names the shell path. It says no and you can only wait (checks, a red master): "
            f"`{RUN}state.py prs wait {n} --for \"<what you wait for>\"`."
        )}
    steps = untouched_steps(state)
    if steps:
        step = steps[0]
        more = f" ({len(steps) - 1} more after it)" if len(steps) > 1 else ""
        return {"decision": "refuse", "reason": (
            f"Master session: a ready step is untouched: {step.get('text') or step.get('id')}{more}. "
            f"Take it now (Ending a turn), then record it: `{RUN}state.py queue drop "
            f"{step.get('id')}` once started or done, or `{RUN}state.py queue add {step.get('id')} --state needs-rh` "
            "(or blocked) if it turns out not to be yours to take."
        )}
    bare = unsettled(state)  # after the ready steps: the session runs, only its record is short
    if bare:
        sid = bare[0].get("id")
        more = f" ({len(bare) - 1} more after it)" if len(bare) > 1 else ""
        return {"decision": "refuse", "reason": (
            f"Master session: session {sid} is recorded with no command and no reason for none{more}. Work that "
            f"writes code for an issue goes down a Pocock route: `{RUN}state.py running add {sid} --command "
            "\"<its route's command>\"`, then send it after its \"Received.\". Only a fix list, merge or cleanup RH "
            f"approved in his words has none: `{RUN}state.py running add {sid} --no-command \"<reason>\"`."
        )}
    # a stalled red row waits on RH, not on you: the table flags it, the hook lets it be
    flagged = [r for r in table(state) if r["colour"] != "grey"
               and (r["unknown"] or (r["stalled"] and r["colour"] != "red"))]
    if flagged:
        r = flagged[0]
        more = f" ({len(flagged) - 1} more after it)" if len(flagged) > 1 else ""
        why = ("its step or blocker is unknown" if r["unknown"]
               else f"it is stalled: on step {r['step']} over {STALL_HOURS} h")
        return {"decision": "refuse", "reason": (
            f"Master session: session {r['id']} {why}{more}. Find where it stands and push it along, then record it: "
            f"`{RUN}state.py running step {r['id']} --step <step> --on <rh|session|pr|check|none> --what \"...\"`. "
            "A new step clears a stall."
        )}
    report = blocked_report(state)
    tell = (f"the first line of your closing message must be `{report['line']}` (the app's turn-end notification "
            f"carries it to RH's phone); record it with `{RUN}state.py notified`") if report["send"] else ""
    if state["question"]:
        if tell:
            return {"decision": "refuse", "reason": (
                f"Master session: every remaining step waits on RH and he has not been told. End this turn once more: "
                f"{tell}, then the open question as before. Start no timer."
            )}
        return {"decision": "allow", "why": "one question open, nothing untouched"}
    waiting = waiting_on_rh(state)
    if waiting:
        return {"decision": "refuse", "reason": (
            f"Master session: RH has no open question and {len(waiting)} item(s) wait on him; the first: "
            f"{waiting[0]}. Ask him that one question with your pick, in the next-step box, and record it with "
            f"`{RUN}state.py ask --short ... --explain ... --explain-short ... --pick ...`."
            + (f" Every remaining step waits on him: {tell}." if tell else "")
        )}
    if not state["nothing_needed_said"]:
        return {"decision": "refuse", "reason": (
            "Master session: no question is open and nothing waits on RH. End with the one line "
            f"`Nothing needs you: <what is running>.` and record it with `{RUN}state.py idle \"<what is running>\"`."
        )}
    return {"decision": "allow", "why": "nothing needs RH, and the master said so"}


def stop_verdict(path, stdin_text):
    """`decide` with every failure turned into allow-with-a-warning: never trap the session.

    No state file is not a failure: no master has run `init` here, so the stop is allowed in silence.
    """
    try:
        state = load(path)
    except FileNotFoundError:
        return {"decision": "allow", "why": "no state file"}
    except (OSError, ValueError, KeyError, TypeError) as err:
        return {"decision": "allow",
                "warning": f"master-session Stop hook: state file {path} is damaged or unreadable ({err}); stop allowed."}
    try:
        message = json.loads(stdin_text)
        if not isinstance(message, dict):
            raise ValueError("not a JSON object")
        told = _resume_step(path, state, message)
        return told or decide(state, message)
    except Exception as err:  # noqa: BLE001 - any failure allows the stop
        return {"decision": "allow",
                "warning": f"master-session Stop hook: could not decide ({type(err).__name__}: {err}); stop allowed."}


# --- a restarted conversation ------------------------------------------------
# The app can restart the master's conversation under a new session id. The transcript file stays the same,
# and a fork gets a file of its own, so the file tells the resumed owner from a fork. The evidence is the
# app's own Stop message: `stop` records the owner's transcript, and the one session with another id that
# stopped on that same file. `reclaim` takes no path from its caller.

def _same_file(a, b):
    def norm(p):
        return os.path.normcase(os.path.normpath(str(p).replace("\\", "/")))
    return bool(a) and bool(b) and norm(a) == norm(b)


def _resume_step(path, state, message):
    """Keep `resume` current from one Stop message. Returns the refusal that tells a resumed owner to reclaim
    (once per session id), else None. A failed write is ignored: the stop is never held for it."""
    session, transcript = message.get("session_id"), message.get("transcript_path")
    if not state["owner"] or not session or not isinstance(transcript, str) or not transcript:
        return None
    resume = state["resume"] if isinstance(state.get("resume"), dict) else None
    if session == state["owner"]:
        if resume and _same_file(resume.get("transcript"), transcript):
            return None
        new, told = {"transcript": transcript, "at": _now(), "offer": None}, None
    else:
        if not resume or not _same_file(resume.get("transcript"), transcript):
            return None
        if (resume.get("offer") or {}).get("session") == session:
            return None  # told already
        new = {**resume, "offer": {"session": session, "at": _now()}}
        told = {"decision": "refuse", "reason": (
            f"Master session: this conversation is the master's, restarted by the app under a new session id "
            f"(the state file names {state['owner']}; your transcript file is the one it stopped on). Take the "
            f"role back: `{RUN}state.py reclaim`. Then go on as the master (Start here, After a compact). "
            "You are told this once.")}
    try:
        fresh = load(path)  # the newest content: only this field is changed
        fresh["resume"] = new
        save(path, fresh)
    except Exception:  # noqa: BLE001
        return None
    return told


def reclaim(path, session):
    """Move ownership to `session`, the owner's conversation under a new id. Raises Refused unless `stop` saw
    this session stop on the transcript file the owner last stopped on. Returns the line to print."""
    if not session:
        raise Refused(f"no session id: pass --session or set {SESSION_ENV}")
    try:
        state = load(path)
    except (OSError, ValueError, KeyError, TypeError) as err:
        raise Refused(f"state file {path} is missing or damaged ({err}); run `init` as the master") from None
    old = state["owner"]
    if old == session:
        return f"Session {session} is the owner already: nothing to reclaim."
    resume = state["resume"] if isinstance(state.get("resume"), dict) else {}
    hand_over = "If RH named you the master, run `take --words \"<his words>\"`; else you are a side conversation."
    if not resume.get("transcript"):
        raise Refused(f"no transcript is recorded for the owner ({old}): it has not ended a turn under this "
                      f"store, so nothing shows you are that conversation. {hand_over}")
    if (resume.get("offer") or {}).get("session") != session:
        raise Refused(
            f"session {session} has not ended a turn on the owner's transcript ({resume['transcript']}): a fork "
            "or another session has a transcript file of its own and does not take the role this way. The "
            f"restarted master is told to reclaim when its first turn ends. {hand_over}")
    state["owner"] = session
    state["resume"] = {"transcript": resume["transcript"], "at": _now(), "offer": None}
    state.setdefault("reclaims", []).append(
        {"from": old, "to": session, "at": _now(), "transcript": resume["transcript"]})
    save(path, state)
    return (f"Role reclaimed: owner moved from {old} to {session} (same conversation, restarted by the app; "
            f"transcript {resume['transcript']}). The content is kept.")


def _no_longer_waiting(state, session, args=None):
    """Drop the `waiting` row of a session that moved on: RH answered it, or its step or blocker changed."""
    rows = state.get("waiting")
    if not isinstance(rows, list) or not any(str(w.get("id")) == str(session) for w in rows):
        return
    state["waiting"] = [w for w in rows if str(w.get("id")) != str(session)]
    if args is not None:
        _say(args, f"Session {session} no longer waits on RH: its waiting row is dropped.")


# --- writing -----------------------------------------------------------------

def _upsert(rows, key, value, fields):
    for row in rows:
        if str(row.get(key)) == str(value):
            row.update(fields)
            return
    rows.append({key: value, **fields})


def blocked_ticket(state, command):
    """(number, open blockers) when `command` is an `implement` for an issue lead.py last read as blocked, else None.

    `implement-spec` runs a whole spec and orders its own tickets, so it is never refused here.
    """
    found = IMPLEMENT_ISSUE.match(str(command or ""))
    rows = state.get("blocked_issues")
    for row in rows if found and isinstance(rows, list) else ():
        if isinstance(row, dict) and row.get("number") == int(found.group(1)) and row.get("by"):
            return row["number"], row["by"]
    return None


def _no_implement_while_blocked(state, command):
    blocked = blocked_ticket(state, command)
    if blocked:
        number, by = blocked
        blockers = ", ".join(f"#{n}" for n in by)
        raise Refused(
            f"#{number} is blocked by {blockers}, still open when lead.py last read the repo: send no implement for "
            f"it and start no session (the implement gate, Blocked-by). When {blockers} is closed, run `{RUN}lead.py` "
            "again and record the session then.")


def _one_grill_per_group(running, session, fields):
    """Refuse a second grill in a group with one open. `unsorted` issues share no area, so it is exempt."""
    row = {**next((r for r in running if str(r.get("id")) == session), {}), **fields}
    if row.get("kind") != "grill" or row.get("group") in (None, UNSORTED):
        return
    for other in running:
        if str(other.get("id")) != session and other.get("kind") == "grill" and other.get("group") == row["group"]:
            raise Refused(
                f"a grill is already open in {row['group']} (session {other.get('id')}): two grills never run in "
                "one group at once. Tell RH; start this one after that grill's spec is checked.")


def _pr_number(key):
    """A PR's number from `12` or `#12`. Raises Refused for anything else."""
    text = str(key).lstrip("#")
    if not text.isdigit():
        raise Refused(f"a PR is named by its number (`prs add 12`), not '{key}'")
    return int(text)


def _spec_check_groups(rows, group):
    """The frozen groups the same grill froze as `group`: its spec is checked against each of them."""
    reason = next((str(r.get("reason") or "") for r in rows if r.get("group") == group), "")
    if reason.startswith(GRILL_OPEN):  # "grill open: <session>": the same session's grill
        return [r["group"] for r in rows if r.get("reason") == reason and r.get("group") != group]
    if reason.startswith(GRILL_NEEDED):  # "grill needed: #n #m": a grilled issue in common
        issues = set(re.findall(r"#\d+", reason))
        return [r["group"] for r in rows if r.get("group") != group
                and str(r.get("reason") or "").startswith(GRILL_NEEDED)
                and issues & set(re.findall(r"#\d+", r["reason"]))]
    return []


def _say(args, text, first=False):
    """Add `text` to what the command prints, each on a line of its own."""
    had = getattr(args, "said", None)
    args.said = "\n".join(part for part in ((text, had) if first else (had, text)) if part)


def _deliver_digest(state, args):
    """Hand the pending digest to the master for this message to RH: printed under its heading, recorded as
    delivered, cleared. Delivery is the store's step, so the master has none to remember."""
    lines = [str(line) for line in state["digest"]]
    if not lines:
        return
    state["digest_delivered"] = {"at": _now(), "lines": lines}
    state["digest"] = []
    _say(args, "\n".join([DIGEST_HEAD, *(f"- {line}" for line in lines),
                          "Put the block above, heading included, in your message to RH this turn (above the "
                          "question, when you ask one). It is now recorded as delivered and cleared."]), first=True)


def _row_or_refuse(rows, key, value, what, how):
    row = next((r for r in rows if str(r.get(key)) == str(value)), None)
    if row is None:
        raise Refused(f"no {what} '{value}' is recorded: {how}")
    return row


def apply(state, args):
    """Change `state` as one writing command asks. Raises Refused."""
    cmd = args.command
    if cmd == "pause":
        state["paused"] = True
    elif cmd == "resume":
        state["paused"] = False
    elif cmd == "retro":
        if args.issue is not None:
            state["retro"]["issue"] = _pr_number(args.issue)
        if args.count is not None:
            state["retro"]["count"] = args.count
    elif cmd == "landed":
        _landed_step(state, args)
    elif cmd == "closeout":
        _closeout(state, args)
    elif cmd == "ask":
        if state["question"] and not (args.displace or args.replace):
            raise Refused(
                f"a question is open ({state['question'].get('short')}). RH answered it: `answered` first. "
                "A hard stop that goes ahead of it: `ask --displace` (the open one is kept and comes back). "
                "The same question reworded: `ask --replace`.")
        if state["question"] and args.displace:
            state["displaced"].append(state["question"])
        explain, explain_short = (text if text and text.strip() else None
                                  for text in (args.explain, args.explain_short))
        if args.replace and state["question"] and state["question"].get("id"):
            qid, about = state["question"]["id"], args.about or state["question"].get("about")
        else:  # a new question (or one from before ids, reworded): the next id
            state["question_seq"] = int(state.get("question_seq") or 0) + 1
            qid, about = f"q{state['question_seq']}", args.about
        state["question"] = {"id": qid, "short": args.short, "explain": explain or args.short,
                             "explain_short": explain_short, "recommendation": args.pick,
                             "asked_at": args.at or _now()}
        if about:
            state["question"]["about"] = about
        if args.closeout:
            if not state["closeout"]:
                raise Refused("closeout is not on: it starts only on RH's word, with `closeout start --words ...`")
            state["question"]["closeout"] = True
            state["closeout"]["asked"] = True
        missing = [flag for flag, text in (("--explain", explain), ("--explain-short", explain_short)) if not text]
        if missing:  # recorded all the same: a master on the older wording must not be stopped
            args.said = (f"Recorded, but missing: {' and '.join(missing)}. The panel shows RH both explanations, in "
                         "wait-what style: --explain is the full one (a little context, the decision, the options and "
                         "what each causes, the pick and why), --explain-short the same in three to five sentences. "
                         "Give both: `ask --replace --short ... --explain ... --explain-short ... --pick ...`.")
        _say(args, f"Question {qid}. When RH answers it: `answered {qid}`.", first=True)
        if not args.replace:  # a new question: the digest goes above it
            _deliver_digest(state, args)
    elif cmd == "answered":
        closed, which = state["question"], getattr(args, "which", None)
        if which is not None:
            if not closed:
                raise Refused(f"no question is open, so '{which}' is not closed here. `show` prints the state.")
            names = [str(closed.get(k)).strip().casefold() for k in ("id", "short") if closed.get(k)]
            if which.strip().casefold() not in names:
                raise Refused(f"the open question is {question_name(closed)}, not '{which}'. Nothing was closed. "
                              f"RH answered the open one: `{answered_how(closed)}`.")
        state["question"] = state["displaced"].pop() if state["displaced"] else None
        if closed and which is None:  # a master on the older skill text: closed all the same, and told which
            _say(args, f"Closed {question_name(closed)}. Name the question you close: `{answered_how(closed)}`.")
        if closed and closed.get("about"):
            _no_longer_waiting(state, closed["about"], args)
        elif closed and state["waiting"]:
            _say(args, "Still recorded as waiting on RH: " + ", ".join(str(w.get("id")) for w in state["waiting"])
                 + ". This answer was for one of them: `waiting drop <id>`.")
        if state["question"]:
            _say(args, f"Open again, the question this one displaced: {question_name(state['question'])}")
        else:
            _deliver_digest(state, args)
        state["blocked_notified"] = False
    elif cmd == "idle":
        state["nothing_needed_said"] = args.text
        _deliver_digest(state, args)
    elif cmd == "notified":
        state["blocked_notified"] = True
    elif cmd == "digest":
        if args.action == "add":
            state["digest"].append(args.line)
        else:
            state["digest"] = []
    elif cmd == "limit":
        limits = state["limits"]
        if args.action in ("prs", "sessions"):
            name = "PR limit" if args.action == "prs" else "Session cap"
            args.said = f"{name} is now {args.n} (was {limits[args.action]})"
            limits[args.action] = args.n
            if args.action == "sessions" and limits.get("lowered_sessions") is not None:
                args.said += f"; still lowered to {limits['lowered_sessions']}: {limits.get('lowered_reason')}"
            args.said += "."
        elif args.action == "lower":
            # With no number: hold what runs, start nothing new.
            n = room(state)["sessions"] if args.n is None else args.n
            limits["lowered_sessions"], limits["lowered_reason"] = n, args.reason
            args.said = (f"Session cap lowered from {limits['sessions']} to {n}: {args.reason}. "
                         "Nothing new starts until it clears.")
        else:
            limits["lowered_sessions"], limits["lowered_reason"] = None, None
            args.said = f"Session cap back to {limits['sessions']}."
    elif cmd in COLLECTIONS:
        key, fields = COLLECTIONS[cmd]
        rows = state[cmd]
        if cmd == "prs" and args.action in ("add", "drop", "wait", "wake"):
            args.key = str(_pr_number(args.key))
        if args.action in ("wait", "wake", "started"):
            row = _row_or_refuse(rows, key, args.key, "running session" if cmd == "running" else "waiting PR",
                                 f"`{cmd} add {args.key} ...` first")
            row.pop("wait", None)
            if cmd == "running" and args.action in ("wait", "started"):
                _no_longer_waiting(state, args.key, args)  # it works again: it does not wait on RH
            if args.action == "wait":
                row["wait"] = {"for": args.wait_for, "since": args.at or _now()}
            elif args.action == "started":
                if row.get("command") and not row.get("command_sent"):
                    _say(args, f"Session {args.key}'s start turn ended: send `{row['command']}` through peer-slash "
                               f"as the whole message now, confirm it ran, then `running sent {args.key}`.")
                else:
                    _say(args, f"Session {args.key} is owed no command now: nothing to send.")
        if args.action == "step":
            row = _row_or_refuse(rows, key, args.key, "running session", f"`running add {args.key} ...` first")
            at = args.at or _now()
            if args.on not in (None, "none") and not args.what:
                raise Refused(f"a blocker on {args.on} needs --what: what the session waits for")
            old = row.get("blocker") if isinstance(row.get("blocker"), dict) else {}
            same = bool(args.on) and (old.get("on"), old.get("what")) == (args.on, args.what)
            on = args.on or old.get("on")  # the blocker after this call
            if on != "rh" and (args.explain or args.recommendation):
                raise Refused("--explain and --pick go only with a blocker on rh: add `--on rh --what ...`")
            if args.on == "rh":  # RH decides from the wait-what text: a new blocker on him needs it fresh
                for flag, field in (("--explain", "explain"), ("--pick", "recommendation")):
                    if not getattr(args, field) and not (same and row.get(field)):
                        raise Refused(f"a blocker on rh needs {flag}: the /wait-what text in plain English "
                                      "(glossary words: what is decided, why) and your recommendation")
            moved = row.get("step") != args.step or (bool(args.on) and not same)
            if moved and on != "rh":  # its step or blocker changed and RH does not block it: it waits on him no more
                _no_longer_waiting(state, args.key, args)
            if row.get("step") != args.step:  # the stall clock runs from the step's start
                row["step"], row["step_since"] = args.step, at
            if args.on and not same:  # an old blocker's explanation must not show under a new one
                row.pop("explain", None)
                row.pop("recommendation", None)
            if args.on == "none" or (not args.on and "blocker" not in row):  # a first step with no --on: none
                row["blocker"] = None
            elif args.on:
                row["blocker"] = {"on": args.on, "what": args.what, "since": old["since"] if same else at}
            for field in ("link", "name", "explain", "recommendation"):
                if getattr(args, field) is not None:
                    row[field] = getattr(args, field)
        if cmd == "prs" and args.action == "drop" and not args.closed:
            landed = mark_merged(state, int(args.key))  # dropped after its merge: the session that built it lands
            if landed:
                args.said = f"PR #{args.key} merged: " + "; ".join(landed) + "."
        if cmd == "running" and args.action == "drop":
            gone = next((r for r in rows if str(r.get(key)) == args.key), None)
            if gone and is_landed(gone):
                raise Refused(
                    f"session {args.key} has landed and its steps are not done (next: {landed_next(gone)}). It leaves "
                    f"the list with `landed {args.key} archived --title \"<its title>\"`, after its steps; a session "
                    "that is gone: add `--skip \"<why>\"`.")
            _no_longer_waiting(state, args.key, args)
        if args.action == "add":
            value = int(args.key) if cmd == "prs" else args.key
            # `--state` on `queue add` is parsed as item_state: the file option owns `state`.
            flags = {f: getattr(args, FLAG_DESTS.get((cmd, f), f)) for f in fields}
            given = {f: v for f, v in flags.items() if v is not None}
            if cmd == "running" and "deadline" in given:  # `none` clears a time box; a time of day needs its day
                clear = str(given["deadline"]).strip().lower() in ("", "none")
                given["deadline"], given["deadline_at"] = (None, None) if clear else (given["deadline"], _now())
            if cmd == "running" and "pr" in given:  # the PRs it opened: each `--pr` adds one
                had = next((r.get("pr") for r in rows if str(r.get(key)) == args.key), None)
                given["pr"] = sorted({*(had if isinstance(had, list) else []), *(_pr_number(n) for n in given["pr"])})
            if cmd == "queue" and not any(str(r.get(key)) == args.key for r in rows):
                if "kind" not in given:
                    raise Refused(f"a new queue item needs --kind: {KINDS_HELP}")
                given = {"text": args.key, "group": None, "state": "ready", **given}
            is_new = not any(str(r.get(key)) == args.key for r in rows)
            if cmd == "running":
                _one_grill_per_group(rows, args.key, given)
                if "command" in given and "no_command" in given:
                    raise Refused("a session has its command (`--command`) or the reason it has none "
                                  "(`--no-command`), not both")
                if "command" in given:
                    _no_implement_while_blocked(state, given["command"])
                    given["command_sent"] = False
            also = []
            if cmd == "frozen" and str(given.get("reason") or "").startswith(SPEC_CHECK):
                also = _spec_check_groups(rows, args.key)
            for group in [value, *also]:
                _upsert(rows, key, group, given)
            if also:
                args.said = (f"Spec check recorded for {args.key} and for {', '.join(also)}: the same grill froze "
                             "them. Each gets its own spec-check row; drop each freeze when its check is settled.")
            if cmd == "prs":
                next(r for r in rows if str(r.get(key)) == args.key).pop("wait", None)  # a write about it: it waits no more
            if cmd == "running":
                row = next(r for r in rows if str(r.get(key)) == args.key)
                row.pop("wait", None)  # a write about the session: what the master waited on has moved
                if "command" in given:  # owed, and waiting: the master sends it when the start turn ends
                    row["wait"] = {"for": START_WAIT, "since": _now()}
                    row.pop("no_command", None)
                    _no_longer_waiting(state, args.key, args)
                elif "no_command" in given:
                    row.pop("command", None)
                    row.pop("command_sent", None)
                settled = row.get("command") or row.get("no_command")
                if settled:
                    row.pop("command_missing", None)
                elif is_new:  # a row from before this rule is left as it was
                    row["command_missing"] = True
                if not settled and (is_new or row.get("command_missing") or row.get("kind") in OWED_KINDS):
                    # recorded all the same: a master on the older wording must not be stopped
                    args.said = (f"Recorded, but with no command and no reason for none: the Stop hook holds you "
                                 f"for it. A session gets its route's command as its second message: `running add "
                                 f'{args.key} --command "/mattpocock-skills:<skill> <args>"`, then `running sent` '
                                 "once it ran. Only a fix list, merge or cleanup RH approved in his words has none: "
                                 f'`running add {args.key} --no-command "<reason>"`.')
        elif args.action == "sent":
            row = _row_or_refuse(rows, key, args.key, "running session", f"`running add {args.key} ...` first")
            row.pop("wait", None)
            _no_longer_waiting(state, args.key, args)
            if row.get("command"):
                row["command_sent"] = True
                if is_landed(row) and row["command"] == RETRO and "cleanup" in (row.get("landed") or []):
                    if "retro" not in row["landed"]:  # its report wakes the master: candidates wait on it
                        row["landed"] = [*row["landed"], "retro"]
                        row["wait"] = {"for": RETRO_WAIT, "since": _now()}
            else:
                _say(args, f"Session {args.key} has no owed command recorded: nothing to confirm.")
        elif args.action == "drop":
            state[cmd] = [r for r in state[cmd] if str(r.get(key)) != args.key]
        elif args.action == "clear":
            if cmd == "running":
                for gone in rows:
                    _no_longer_waiting(state, gone.get("id"))
            state[cmd] = []
        elif args.action == "set":
            try:
                new_rows = json.loads(args.stdin_text)
            except ValueError as err:
                raise Refused(f"`{cmd} set` needs a JSON list on stdin ({err})") from None
            if not isinstance(new_rows, list) or not all(isinstance(r, dict) and key in r for r in new_rows):
                raise Refused(f"`{cmd} set` needs a JSON list of objects, each with '{key}'")
            state[cmd] = new_rows
    if cmd != "idle":
        state["nothing_needed_said"] = None


def _landed_step(state, args):
    """Record one step of a landed session, in order. Raises Refused."""
    sid = args.key
    row = next((r for r in state["running"] if str(r.get("id")) == sid), None)
    if row is None:
        raise Refused(f"no running session '{sid}' is recorded")
    if not is_landed(row):
        raise Refused(
            f"session {sid} has not landed: its PR is not merged, or it recorded none (`running add {sid} --pr <n>`). "
            "Archiving a session whose PR is not merged, or that still has work, is a question to RH (Archive offer).")
    step = "archive" if args.step == "archived" else args.step
    done, due = row.setdefault("landed", []), landed_next(row)
    row.pop("wait", None)  # a write about the session: it waits no more (a refused write saves nothing)
    if step == "archive":
        _no_longer_waiting(state, sid)
    if step == "archive" and args.skip:  # the session is gone: its remaining steps cannot run
        state["running"] = [r for r in state["running"] if r is not row]
        state["digest"].append(f"archived: {args.title} (steps skipped: {args.skip})")
        return
    if step in done:
        raise Refused(f"session {sid}: {step} is already recorded; its next step is {due}")
    if step == "candidates" and row.get("kind") not in RETRO_KINDS:
        raise Refused(f"session {sid} owes no retro: only a build session gets one. Its next step is {due}.")
    if step != due:
        how = (f"send it `{RETRO}` and confirm it ran: `running sent {sid}`" if due == "retro"
               else f"`landed {sid} {due}" + (" <how many>`" if due == "candidates" else "`"))
        raise Refused(f"session {sid}: {due} comes first ({how}). The steps go in order: {', '.join(LANDED_STEPS)}.")
    if step == "cleanup":
        done.append("cleanup")
        if row.get("kind") in RETRO_KINDS:  # owed like a route command: named until `running sent`
            row["command"], row["command_sent"] = RETRO, False
            args.said = (f"Cleanup recorded. Session {sid} is owed `{RETRO}`: send it through peer-slash as the "
                         f"whole message, confirm it ran, then `running sent {sid}`.")
    elif step == "candidates":
        if args.n is None or args.n < 0:
            raise Refused(f"say how many candidates its retro reported: `landed {sid} candidates <n>` (0 for none)")
        if args.issue is not None:
            state["retro"]["issue"] = _pr_number(args.issue)
        if args.n and state["retro"]["issue"] is None:
            raise Refused(
                f"the candidates go on the repo's pinned \"{RETRO_ISSUE}\" issue first (none yet: create it with that "
                f"title and pin it), then name it once: `landed {sid} candidates {args.n} --issue <its number>`")
        state["retro"]["count"] += args.n
        done.append("candidates")
    else:
        if not args.title:
            raise Refused(f"give the session's title for the digest line: `landed {sid} archived --title \"<title>\"`")
        state["running"] = [r for r in state["running"] if r is not row]
        state["digest"].append(f"archived: {args.title}")


def _closeout(state, args):
    """Start closeout, record one of its steps in order, or end it. Raises Refused."""
    if args.action == "start":
        if state["closeout"]:
            args.said = f"Closeout is already on. Next step: {closeout_next(state) or 'none, all done'}."
            return
        state["closeout"] = {"words": args.words, "started_at": args.at or _now(),
                             "asked": False, "done": {}}
        args.said = ("Closeout is on: start nothing new; running sessions keep running. Steps, in order, each "
                     "recorded with `closeout done <step>`: question (one retro question to RH, with your pick), "
                     "fixes (one new sub-session for what he chose), landed (every landed session finished), "
                     "handoff (state and ledger current, the handoff note written), said (the one closing line).")
        return
    if args.action == "end":
        state["closeout"] = None
        return
    if not state["closeout"]:
        raise Refused("closeout is not on: it starts only on RH's word, with `closeout start --words ...`")
    step, due = args.step, closeout_next(state)
    if step != due:
        raise Refused(f"closeout step {step} is " + ("already recorded" if step in state["closeout"]["done"]
                      else "not next") + f"; the next step is {due or 'none: all are done'}.")
    note = "done"
    if step == "question":
        if any(q.get("closeout") for q in [state["question"], *state["displaced"]] if q):
            raise Refused("the retro question is still open: RH has not answered it. After his answer: `answered`, "
                          f"his answer recorded on the \"{RETRO_ISSUE}\" issue, then this.")
        if args.skip:
            note = f"skipped: {args.skip}"
        elif not state["closeout"].get("asked"):
            raise Refused("the retro question was not asked (`ask --closeout ...`). No candidates to ask about: "
                          "`closeout done question --skip \"no candidates\"`.")
        else:
            state["retro"]["count"] = 0  # RH has seen them; his answer is on the issue
    elif step == "fixes":
        if bool(args.session_id) == bool(args.skip):
            raise Refused("name the one sub-session started for the fixes (`closeout done fixes --session <id>`), "
                          "or why none was (`--skip \"<why>\"`)")
        note = f"session {args.session_id}" if args.session_id else f"skipped: {args.skip}"
    elif step == "landed":
        left = landed_sessions(state)
        if left:
            raise Refused("landed sessions are not finished: " + "; ".join(landed_line(s) for s in left)
                          + ". Finish each (cleanup, retro, candidates, archive), then this.")
    elif step == "handoff":
        if not args.file or not Path(args.file).is_file():
            raise Refused(f"the handoff note is not there: {args.file or 'no --file given'}. Write it in the ledger "
                          f"repo under {HANDOFF_DIR} from `handoff`'s output, then `closeout done handoff --file <path>`.")
        note = str(args.file)
        state["handoff_note"] = {"file": str(args.file), "at": _now()}
    state["closeout"]["done"][step] = note
    if step == "said":
        args.said = "Closeout recorded done. After the compact, or as the new master: read the state file and the handoff note, then `closeout end`."


def write_command(path, session, args):
    if not session:
        raise Refused(f"no session id: pass --session or set {SESSION_ENV}")
    cmd = args.command
    try:
        state = load(path)
    except (OSError, ValueError, KeyError, TypeError) as err:
        if cmd != "init":
            raise Refused(f"state file {path} is missing or damaged ({err}); run `init` as the master") from None
        state = None
    if cmd in ("init", "take"):
        owner = state["owner"] if state else None
        if cmd == "init" and owner and owner != session:
            raise Refused(
                f"session {owner} already leads as master. Ask RH which of the two he wants (One master); "
                "after his hand-over run `take --words \"<his words>\"`.")
        if state is None or args.fresh:
            state = new_state()
        if owner != session:
            state["closeout"] = None  # a new owner starts past the old master's closeout; its handoff note stays
            state["resume"] = None    # the old owner's transcript is not the new owner's
        if cmd == "take":
            state["handover"] = {"words": args.words, "at": args.at or _now(),
                                 "from": owner}
            args.said = f'Role taken from {owner or "no one"} on RH\'s words: "{args.words}" ({state["handover"]["at"]}).'
        state["owner"] = session
        state["nothing_needed_said"] = None
    else:
        if state["owner"] != session:
            raise Refused(
                f"only the master writes the state: session {session} is not the owner ({state['owner']}). "
                "A side conversation reads (`show`) and writes nothing. " + RESUMED_HINT)
        apply(state, args)
    save(path, state)


def _batch_line(parser, line):
    """One batch line as parsed arguments. Raises Refused for a line that does not parse or does not write."""
    lex = shlex.shlex(line, posix=True)
    lex.whitespace_split, lex.escape, lex.commenters = True, "", ""  # a backslash is a plain character: Windows paths
    try:
        words = list(lex)
    except ValueError as err:
        raise Refused(f"the line does not parse ({err}): check its quotes") from None
    told = io.StringIO()
    try:
        with contextlib.redirect_stderr(told), contextlib.redirect_stdout(io.StringIO()):
            args = parser.parse_args(words)
    except SystemExit:
        why = (told.getvalue().strip().splitlines() or ["it asks for help, which writes nothing"])[-1]
        raise Refused(f"the line does not parse ({why})") from None
    if args.command in NOT_IN_BATCH:
        raise Refused(f"`{args.command}` is not a writing command: run it by itself")
    if args.command in COLLECTIONS and args.action == "set":
        raise Refused(f"`{args.command} set` reads its rows from stdin: run it by itself")
    return args


def batch(path, session, text, out=print):
    """Apply the sub-command lines in `text` in order under one load and one save. Stops at the first refused
    line: the lines before it are kept, it and the lines after it are not run. Returns the exit code."""
    state = owned_state(path, session)
    lines = [line.strip() for line in text.lstrip("﻿").splitlines()]
    lines = [line for line in lines if line and not line.startswith("#")]
    parser, applied, refused = build_parser(), 0, False
    for n, line in enumerate(lines, 1):
        out(f"[{n}] {line}")
        try:
            args = _batch_line(parser, line)
            trial = copy.deepcopy(state)  # a refused line leaves nothing of itself behind
            apply(trial, args)
        except Refused as err:
            out(f"[{n}] refused: {err}")
            refused = True
            break
        state, applied = trial, n
        if getattr(args, "said", None):
            out(args.said)
    if applied:
        save(path, state)
    if not refused:
        out(f"Applied all {_count(len(lines), 'line', 'lines')}." if lines else "No line to apply.")
        return 0
    kept = "no line" if not applied else "line 1" if applied == 1 else f"lines 1-{applied}"
    rest = len(lines) - applied - 1
    left = "" if not rest else (f"; line {applied + 2} not run" if rest == 1
                                else f"; lines {applied + 2}-{len(lines)} not run")
    out(f"Applied {kept} of {len(lines)}; line {applied + 1} refused{left}. Correct it and run the rest again.")
    return 2


def set_rows(path, session, collections):
    """Replace whole collections ({name: rows}) in one write, as the owner. Raises Refused."""
    state = owned_state(path, session)
    for name, rows in collections.items():
        state[name] = rows
    state["nothing_needed_said"] = None
    save(path, state)


def owned_state(path, session):
    """The state at `path` when `session` is its owner. Raises Refused otherwise."""
    if not session:
        raise Refused(f"no session id: pass --session or set {SESSION_ENV}")
    try:
        state = load(path)
    except (OSError, ValueError, KeyError, TypeError) as err:
        raise Refused(f"state file {path} is missing or damaged ({err}); run `init` as the master") from None
    if state["owner"] != session:
        raise Refused(
            f"only the master writes the state: session {session} is not the owner ({state['owner']}). "
            "A side conversation reads (`show`) and writes nothing. " + RESUMED_HINT)
    return state


# --- the answer inbox --------------------------------------------------------
# RH's answers from the panel. A file next to the state file, only ever appended to: the panel adds an answer
# line, the master adds a handled line. So neither rewrites what the other wrote, and the state file keeps
# one writer.

INBOX_KINDS = ("accept", "text")


def inbox_path(path):
    path = Path(path)
    return path.with_name(f"{path.stem}.inbox.jsonl")


def _inbox_add(path, line):
    target = inbox_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def inbox_append(path, session, kind, text, since=None):
    """Append one answer; returns it. `since` is the blocker it answers, so a new blocker leaves it behind."""
    if kind not in INBOX_KINDS:
        raise ValueError(f"kind must be one of {INBOX_KINDS}")
    entry = {"id": uuid.uuid4().hex[:12], "session": str(session), "kind": kind, "text": str(text),
             "since": since, "at": _now(), "status": "sent"}
    _inbox_add(path, entry)
    return entry


def inbox(path):
    """Every answer in sent order, each with status sent or handled. A damaged line is skipped."""
    try:
        lines = inbox_path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    entries, handled = [], set()
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and "handled" in item:
            handled.add(item["handled"])
        elif isinstance(item, dict) and "id" in item:
            entries.append(item)
    for e in entries:
        e["status"] = "handled" if e["id"] in handled else "sent"
    return entries


def inbox_handled(path, session, entry_id):
    """Mark one answer handled, as the master. Raises Refused."""
    state = owned_state(path, session)
    entry = next((e for e in inbox(path) if e["id"] == entry_id), None)
    if entry is None:
        raise Refused(f"no answer {entry_id} in the inbox: `inbox list` shows them")
    _inbox_add(path, {"handled": entry_id, "at": _now()})
    if any(str(w.get("id")) == entry["session"] for w in state["waiting"]):  # RH answered it: it waits no more
        _no_longer_waiting(state, entry["session"])
        save(path, state)
        return f"Session {entry['session']} no longer waits on RH: its waiting row is dropped."
    return None


# --- command line ------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", help=f"state file (default: ${STATE_ENV} or ~/.claude/master-session/state.json)")
    parser.add_argument("--session", help=f"this session's id (default: ${SESSION_ENV})")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("stop", help="decide a stop: the app's Stop message on stdin, a JSON verdict out")
    sub.add_parser("show", help="print the state (anyone may read)")
    p = sub.add_parser("inbox", help="RH's answers from the panel, next to the state file")
    isub = p.add_subparsers(dest="action", required=True)
    isub.add_parser("list", help="every answer in the order RH sent them, JSON (anyone may read)")
    isub.add_parser("handled", help="you acted on this answer: its row leaves Sent").add_argument("id")
    sub.add_parser("handoff", help="print the state-derived part of the handoff note, as Markdown (anyone may read)")
    p = sub.add_parser("retro", help="the Retro candidates issue and how many candidates wait on it")
    p.add_argument("--issue", help="the pinned issue's number")
    p.add_argument("--count", type=int, help="set the count to match the issue")
    p = sub.add_parser("landed", help="record one step of a landed session, in order: cleanup, (retro: `running "
                                      "sent`), candidates, archived")
    p.add_argument("key", metavar="SESSION")
    p.add_argument("step", choices=("cleanup", "candidates", "archived"))
    p.add_argument("n", type=int, nargs="?", help="candidates: how many its retro reported (0 for none)")
    p.add_argument("--issue", help="candidates: the Retro candidates issue's number (once)")
    p.add_argument("--title", help="archived: the session's title, for the digest line")
    p.add_argument("--skip", metavar="WHY", help="archived: the session is gone and its remaining steps cannot run")
    p = sub.add_parser("closeout", help="the fixed process before a compact or a new master; starts only on RH's word")
    osub = p.add_subparsers(dest="action", required=True)
    op = osub.add_parser("start", help="RH said to close out")
    op.add_argument("--words", required=True, help="RH's message, word for word")
    op.add_argument("--at", help="when he said it (default: now)")
    op = osub.add_parser("done", help="record a closeout step, in order")
    op.add_argument("step", choices=CLOSEOUT_STEPS)
    op.add_argument("--session", dest="session_id", metavar="ID", help="fixes: the one sub-session started for them")
    op.add_argument("--skip", metavar="WHY", help="question: no candidates; fixes: RH chose none")
    op.add_argument("--file", help="handoff: the note's path")
    osub.add_parser("end", help="after the compact: clear the closeout mark")
    sub.add_parser("blocked", help="whether every remaining step waits on RH, the line that tells him, and whether "
                                   "to send it. `room` gives the same answer: no need to run both")
    sub.add_parser("batch", help="record a whole step in one call: sub-command lines on stdin, same syntax as here, "
                                 "one per line (quotes as in a shell, a backslash is a plain character, `#` starts "
                                 "a comment line). Applied in order under one write; stops at the first refused "
                                 "line and keeps the lines before it")
    p = sub.add_parser("room", help="what may start now under the two limits, what waits on which session, and "
                                    "the blocked answer (anyone may read)")
    p.add_argument("--json", action="store_true", help="the counts as JSON instead of lines")
    p.add_argument("--disk", metavar="PATH", help=f"also check free disk at PATH (the repo) against the worktree floor "
                                                  f"(${FLOOR_ENV}, default {DEFAULT_FLOOR_GB:g} GB)")
    for name, text in (("init", "become the owner of a new or unowned state file"),
                       ("take", "take the role over on RH's hand-over, keeping the content")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--fresh", action="store_true", help="start from an empty state")
        if name == "take":
            p.add_argument("--words", required=True, help="RH's hand-over message, word for word")
            p.add_argument("--at", help="when he said it (default: now)")
    sub.add_parser("reclaim", help="the app restarted your conversation under a new session id: take the role "
                                   "back. Works only after the Stop hook saw you stop on the owner's transcript "
                                   "file, so a fork (its own transcript) is refused")
    sub.add_parser("pause", help="RH said pause: the Stop rule is suspended")
    sub.add_parser("resume", help="RH said resume: the Stop rule applies again")
    p = sub.add_parser("ask", help="record the one open question to RH")
    p.add_argument("--short", required=True, help="the next-step box form (100 characters at most)")
    p.add_argument("--explain", "--full", dest="explain",
                   help="the full explanation in wait-what style: a little context, the decision, the options and "
                        "what each causes, the pick and why (--full is the older name)")
    p.add_argument("--explain-short", help="the same in three to five sentences: context, the decision, the pick "
                                           "with its reason")
    p.add_argument("--pick", help="your recommendation")
    p.add_argument("--at", help="when asked (default: now)")
    over = p.add_mutually_exclusive_group()
    over.add_argument("--displace", action="store_true",
                      help="a hard stop goes ahead of the open question, which is kept and comes back on `answered`")
    over.add_argument("--replace", action="store_true", help="the open question, reworded")
    p.add_argument("--closeout", action="store_true", help="closeout's one retro question")
    p.add_argument("--about", metavar="SESSION", help="the session whose hard stop this question puts to RH (its "
                                                      "`waiting` row): `answered` then drops that row")
    p = sub.add_parser("answered", help="RH answered: the question it displaced is open again, else none is")
    p.add_argument("which", nargs="?", metavar="ID-OR-SHORT",
                   help="the question RH answered: the id `ask` printed (q7) or its short form. Refused when the "
                        "open question is another one. Left out: closes whichever is open and says which")
    p = sub.add_parser("idle", help="record that you told RH `Nothing needs you: <text>`")
    p.add_argument("text")
    sub.add_parser("notified", help="the blocked notification was sent (cleared by `answered`)")
    p = sub.add_parser("digest", help="the 'since I asked' lines")
    dsub = p.add_subparsers(dest="action", required=True)
    dsub.add_parser("add").add_argument("line")
    dsub.add_parser("clear")
    p = sub.add_parser("limit", help="the two limits")
    lsub = p.add_subparsers(dest="action", required=True)
    lsub.add_parser("prs", help="PRs waiting on RH").add_argument("n", type=int)
    lsub.add_parser("sessions", help="sessions building").add_argument("n", type=int)
    lp = lsub.add_parser("lower", help="lower the session cap for now")
    lp.add_argument("n", type=int, nargs="?", help="default: the sessions working now, so nothing new starts")
    lp.add_argument("--reason", required=True)
    lsub.add_parser("restore", help="the lowered cap is lifted")
    helps = {"queue": "next items in ranked order", "running": "running sessions",
             "prs": "PRs waiting on RH", "go": "groups waiting for RH's go", "frozen": "frozen groups",
             "waiting": "sessions waiting on RH", "jobs": "job asks"}
    for name, (key, fields) in COLLECTIONS.items():
        p = sub.add_parser(name, help=helps[name])
        csub = p.add_subparsers(dest="action", required=True)
        add = csub.add_parser("add", help=f"add a row, or change the row with this {key}")
        add.add_argument("key", metavar=key.upper())
        for field in fields:
            if (name, field) == ("queue", "state"):
                add.add_argument("--state", dest="item_state", choices=QUEUE_STATES,
                                 help="ready: yours to take now; needs-rh: waits on RH; blocked: waits on something else")
            elif (name, field) == ("queue", "kind"):
                add.add_argument("--kind", help=KINDS_HELP)
            elif (name, field) == ("running", "command"):
                add.add_argument("--command", dest="owed_command", metavar="LINE",
                                 help="the slash command line this session is owed as its second message, e.g. "
                                      '"/mattpocock-skills:implement #593". It starts waiting on the start turn: '
                                      "`running started` when that turn ended, `running sent` once the command ran")
            elif (name, field) == ("running", "no_command"):
                add.add_argument("--no-command", dest="no_command", metavar="REASON",
                                 help="why this session is owed no command: only a fix list, merge or cleanup RH "
                                      "approved in his words. One of --command and --no-command is needed")
            elif (name, field) == ("running", "pr"):
                add.add_argument("--pr", action="append", metavar="N",
                                 help="a PR this session opened; repeat for more, a later call adds to them")
            elif (name, field) == ("running", "deadline"):
                add.add_argument("--deadline", metavar="TIME",
                                 help="the end of a time box you gave it: HH:MM (today) or YYYY-MM-DDTHH:MM. `room` "
                                      "prints it once it is over; `none` clears it")
            else:
                add.add_argument(f"--{field}")
        if name == "running":
            csub.add_parser("sent", help="the session's owed command is confirmed run").add_argument(
                "key", metavar=key.upper())
            csub.add_parser("started", help="the session's start turn ended: its owed command is due now").add_argument(
                "key", metavar=key.upper())
            step = csub.add_parser("step", help="the session's step, blocker and app link, for the panel's table; "
                                                "record it at every change")
            step.add_argument("key", metavar=key.upper())
            step.add_argument("--step", required=True, choices=STEPS)
            step.add_argument("--on", choices=(*BLOCKERS, "none"),
                              help="what blocks it: rh, session, pr or check; none: nothing (left out: kept)")
            step.add_argument("--what", help="what it waits for (needed with a blocker)")
            step.add_argument("--link", help="its claude:// app link, from get_session")
            step.add_argument("--name", help="its title in the Claude app, the table's link text")
            step.add_argument("--explain", help="the wait-what text for a blocker on RH")
            step.add_argument("--pick", dest="recommendation", help="your recommendation for a blocker on RH")
            step.add_argument("--at", help="since when (default: now)")
        if name in ("running", "prs"):
            what = "session's turn or report" if name == "running" else "PR's checks or a red master"
            wait = csub.add_parser("wait", help=f"your next step for it can only wait on the {what}: the Stop hook "
                                                "does not hold you for it; `room` and the panel list it")
            wait.add_argument("key", metavar=key.upper())
            wait.add_argument("--for", dest="wait_for", required=True, metavar="WHAT", help="what you wait for")
            wait.add_argument("--at", help="since when (default: now)")
            csub.add_parser("wake", help="the wait is over: the step is yours again (any other write about it "
                                         "does the same)").add_argument("key", metavar=key.upper())
        drop = csub.add_parser("drop", help="remove a row")
        drop.add_argument("key", metavar=key.upper())
        if name == "prs":
            drop.add_argument("--closed", action="store_true",
                              help="closed without a merge: the session that opened it does not land")
        csub.add_parser("clear", help="remove every row")
        csub.add_parser("set", help="replace all rows with the JSON list on stdin")
    return parser


def main(argv=None, stdin=None):
    """Run one command. Anything unexpected is one line and a non-zero exit; `stop` still allows."""
    args = build_parser().parse_args(argv)
    try:
        return run(args, stdin or sys.stdin)
    except Exception as err:  # noqa: BLE001 - a traceback tells the master nothing it can act on
        what = f"{type(err).__name__}: {err}"
        if args.command == "stop":
            print(json.dumps({"decision": "allow",
                              "warning": f"master-session Stop hook: could not decide ({what}); stop allowed."}))
            return 0
        print(f"state.py {args.command} failed ({what}). It may not have been recorded: run it again.", file=sys.stderr)
        return 1


def run(args, stdin):
    path = Path(args.state) if args.state else default_state_path()

    if args.command == "stop":
        try:
            text = stdin.read()
        except Exception as err:  # noqa: BLE001
            text = f"unreadable: {err}"
        verdict = stop_verdict(path, text)
        if "warning" in verdict:
            print(verdict["warning"], file=sys.stderr)
        print(json.dumps(verdict, ensure_ascii=False))
        return 0
    if args.command == "blocked":
        try:
            print(json.dumps(blocked_report(load(path)), ensure_ascii=False))
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"state file {path} is missing or damaged ({err})", file=sys.stderr)
            return 1
        return 0
    if args.command == "room":
        try:
            state = load(path)
            now = room(state)
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"state file {path} is missing or damaged ({err})", file=sys.stderr)
            return 1
        if args.disk:
            now["disk"] = disk_report(args.disk, now["lowered_reason"] is not None)
            now["lines"].append(now["disk"]["line"])
        waiting = {w["id"] for w in now["waits"]}  # those have their own line: what they wait on, and since when
        now["lines"] += [f"{owed_line(s)}. " + ("It waits on its start turn (above)." if s["id"] in waiting else
                                               f"Send it, confirm it ran, then: running sent {s['id']}.")
                         for s in now["owed"]]
        now["blocked"] = blocked_report(state)  # the answer `blocked` gives: no need to run both
        if now["blocked"]["send"]:
            now["lines"].append(f"Blocked on RH and he has not been told: open your closing message with "
                                f"`{now['blocked']['line']}`, then run: notified.")
        print(json.dumps(now, ensure_ascii=False) if args.json else "\n".join(now["lines"]))
        return 0
    if args.command == "handoff":
        try:
            print(handoff_text(load(path)))
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"state file {path} is missing or damaged ({err})", file=sys.stderr)
            return 1
        return 0
    if args.command == "show":
        try:
            print(json.dumps(load(path), indent=2, ensure_ascii=False))
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"state file {path} is missing or damaged ({err})", file=sys.stderr)
            return 1
        return 0
    if args.command == "inbox":
        if args.action == "list":
            print(json.dumps(inbox(path), ensure_ascii=False))
            return 0
        try:
            said = inbox_handled(path, args.session or os.environ.get(SESSION_ENV), args.id)
        except Refused as err:
            print(f"refused: {err}", file=sys.stderr)
            return 2
        if said:
            print(said)
        return 0
    if args.command == "reclaim":
        try:
            print(reclaim(path, args.session or os.environ.get(SESSION_ENV)))
        except Refused as err:
            print(f"refused: {err}", file=sys.stderr)
            return 2
        return 0
    if args.command == "batch":
        try:
            return batch(path, args.session or os.environ.get(SESSION_ENV), stdin.read())
        except Refused as err:
            print(f"refused: {err}", file=sys.stderr)
            return 2
    if args.command in COLLECTIONS and args.action == "set":
        args.stdin_text = stdin.read()
    try:
        write_command(path, args.session or os.environ.get(SESSION_ENV), args)
    except Refused as err:
        print(f"refused: {err}", file=sys.stderr)
        return 2
    if getattr(args, "said", None):
        print(args.said)  # the one line to pass on to RH
    return 0


if __name__ == "__main__":
    sys.exit(main())
