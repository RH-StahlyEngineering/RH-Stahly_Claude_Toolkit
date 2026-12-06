# Sub-session brief template

The brief is the `prompt` of `start_session`; the why paragraph also goes in `background`. Pick one brief, then append the standing rules unchanged; a grill or wayfinder brief gets the route rule after them, as its last lines. Every brief ends with the same First turn line: the session replies "Received." and its work arrives as the second message.

## Pointer brief (every Pocock route: build, spec build, triage, grill, wayfinder, prototype)

Pointers only: where the work is, its limits, what done is. The work itself arrives as the session's second message, the route's command (SKILL.md Plan mode step 5), and that command's own flow finds the design and the steps. So every line here points or limits; the one instruction is the last line. Quote RH where his words carry the intent.

```
Master session: <self-contained one-line subject>
Work: <the issue numbers, or the spec path with its tickets folder and branch; for new work with no issue, RH's goal and why in his words>
Constraints: <hard limits: repo, deadline, clients, hard stops that apply (see below)>
Worktree setup: <for a session started with use_worktree: true, the repo's own setup command to run first when the work starts; Agisoft_Coding: "if web/node_modules is missing, run `bash scripts/worktree-deps.sh link <this worktree>`"; else omit>
Live Job: <for a session working a live Job: "When you file an issue from a live Job, add `found-in-use` only if it affected or blocked the Job's output; put the Job id on the body's first line."; else omit>
Decisions so far: <ledger gist + link to its home, one per line; "none">
Open for you to decide: <grill, wayfinder, prototype: the design questions left to this session; else omit>
Done looks like: <the checkable end, e.g. "PR open for #593, pushed, two-axis code-review run; report to Master"; grill, wayfinder: "tickets written and reported to Master; nothing built">
First turn: reply exactly "Received." and end your turn. Read nothing and plan nothing yet. Your next message is a command; the work starts there.
```

Test before you send it: apart from the Worktree setup line, the brief names no file to change, no mechanism and no numbered step. A session that could start the work from the brief alone got too much.

## Mechanical brief (a fix list, merge or cleanup RH approved in his words)

Only for work RH approved as a list in his own words. Anything that writes code for an issue takes the pointer brief and a Pocock route. The brief carries his approval verbatim (SKILL.md Control model) and the done condition, and ends with the same First turn line. Record the session with `running add <session> --kind mechanical --no-command "<his approval, in short>"`.

```
Master session: <self-contained one-line subject>
Scope: RH approved, his words: "<exact quote>" (<time>)
Done: <checkable end state>. Anything off the list: stop and report it.
First turn: reply exactly "Received." and end your turn. Read nothing and plan nothing yet. Your next message is the list; the work starts there.
```

The list is the second message, an ordinary message sent when the start turn ends. It is prescriptive: the exact steps, what to skip and report.

```
0. <use_worktree: true only: the repo's worktree setup, as in the pointer brief's Worktree setup line; else omit>
1. <exact step>
2. <exact step>
```

## Standing rules (append to every brief, unchanged)

The hard-stop list copies SKILL.md Control model word for word, because a sub-session never reads SKILL.md; keep the two in sync.

```
Rules for this session:
- Time box: none for the work itself.
- Reports: send Master one, with SendMessage, only when a ticket or phase (grill, spec, tickets, fix) finishes, fails or needs RH. A turn that is still running sends nothing.
- Pushed: when you have pushed, report it to Master ("pushed: #<PR> <sha>") and end your turn. Master watches the checks and tells you if one goes red.
- Build reports name the review that ran: the two-axis code-review (`/mattpocock-skills:code-review`, Standards and Spec) on the final diff. A self-review is not that review; if another review ran, say which.
- "Not possible" and limit claims: before you report one, have a research subagent check it, and name its sources in the report (docs, code, a test run).
- Production steps: after RH runs a production step for your ticket (migration, deploy, live flag), check its result at the source and report it to Master in the same turn.
- Hard stops: before any of these, say "holding for RH" and report to Master; RH decides.
  1. Production: deploy, prod migration, DNS, live flag, prod data write.
  2. Money or accounts: paid plans, upgrades, new accounts, keys, paid resources.
  3. Outside sends and public posts: mail or messages outside the company, public issues, posts, repos.
  4. Permanent deletes: files, DB rows, branches with unmerged work, emptied trash.
  5. Force pushes and other history rewrites.
  6. Anything another session was denied.
- PRs: when you open one, send Master one line: "PR opened: #<n>". After it merges, remove your worktree, your local branches and the merged remote branch, and tell Master.
- Retro: when Master sends `/mattpocock-skills:retro`, send its candidates to Master with SendMessage and implement none of them.
- Parallel work: fork yourself only when the thread needs your context; otherwise use a subagent.
- New sessions: never start one or propose one with a card. Send Master one line: "want session: <title> — <why>". Master asks RH and starts it.
- Decisions RH makes with you directly: record them at their home (issue comment, ADR, STATE.md), then send Master one line: "RH decided: <gist> — <link>".
- Missing tools: whenever a CLI, MCP, plugin or connector would help but is unreachable, send Master: "TOOLING GAP: <tool> — would speed <task> — RH must <do what>".
```

## Route rule (grill and wayfinder: append after the standing rules, unchanged)

A grilling session went from its tickets straight into building three times, on RH's "looks good" to the ticket list. So this rule is the last thing the session reads in its brief.

```
Rule for this route (grill, wayfinder):
- After to-tickets, report and stop. Build nothing. The master sends implement after RH's go.
- RH's "looks good" to the spec or the ticket list approves the spec or the tickets. It is not the go to build.
```
