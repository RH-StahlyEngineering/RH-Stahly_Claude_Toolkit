# Merging

Section names in this file are SKILL.md's. Every script command here is run from this skill's folder in the full form `python -X utf8 -I scripts/<script> <arguments>`: `python -X utf8 -I scripts/merges.py list --repo <owner/name>`, `python -X utf8 -I scripts/state.py prs drop <n>`. `merges.py list`, `approve` and `check` only read GitHub; `merges.py merge` is the one command that merges, and only for a repo whose `merge_guard` setting RH has set (Merging one PR). Every command takes `--repo <owner/name>`.

## The waiting list

`merges.py list` reads every PR in the state file's `prs` rows on GitHub and prints one line each: number, rung, check state, what it does. A PR behind its base says so on its line (`green, 3 behind master`): that is information and asks nothing of you. Show RH those lines as printed, above the question, whenever a merge is what you ask him. It also writes each PR's check state back to the state file, and prints what needs you:

| Line | Do |
|---|---|
| `WENT RED  #n: <check> failed <link>` | Tell RH this turn, in one line with the check and the link, even while another question is open: his pile changed. Tell the owning session what to fix. The line prints once per PR. |
| `CONFLICT  #n: GitHub reports a merge conflict with <base>` | Tell the owning session to merge the base in and resolve it. The resolution is new work: when it is green, ask RH again. |
| `GONE  #n is merged (session <id> has landed, next: cleanup)` | `prs drop <n>`. The session that recorded the PR has landed: its steps are yours, unasked (SKILL.md Landed sessions and closeout). No session named: none recorded this PR. |
| `GONE  #n is closed` | `prs drop <n> --closed`. No session lands; a session named on the line still has work, or its archive is RH's question. |
| `GATE LABEL  #n changes gate files (...)`, then a `gh pr edit ...` line | See Gate-file PRs below. |
| `MASTER IS RED  #n` | See Red master below. |
| `GATE PROBLEMS  comment on #n` | See Gate problems below. |

Run it at the start of a turn in which you will ask about, or act on, a waiting PR, and whenever a session reports a push to one. A session reports its push and ends its turn (standing rules): confirming green is your step, here, and a red check goes back to the owning session.

## RH's approval

- **One message can approve several PRs** ("merge 12 and 14, not 15 yet"). Record it once, whole and unchanged: `merges.py approve 12 14 --words "<his whole message>"`, naming only the PRs it approves. A PR he left out or held back stays unapproved; ask about it in its turn.
- **Quote, never retell.** Anything you tell a session about the approval carries the line `approve` printed (`RH: "<his words>" (<time>)`), then your own instructions on separate lines below. His conditions ("after 8pm", "not 15") travel inside the quote and bind you.
- **An approval covers that PR's change as he saw it.** `approve` records the commit the PR is on with his words and the date and time. Not the next PR of the same session, and not a commit pushed later.
- **It carries over merges of the base.** When every commit since is a merge of the base and the PR's own change against its base is the same patch as before, his approval stands; `check` works that out from GitHub's compares and says `RH's approval of <commit> carries: only merges of <base> since.` Any other commit, or a compare that cannot be read, ends it.
- **Leave a behind PR alone.** Don't run `gh pr update-branch` before a merge question or before a merge; only when RH asks for it.

## Merging one PR

There are two paths. The repo's `merge_guard` setting in `lead.json` picks one (Gate-file PRs, Settings). The setting is RH's: never write it yourself, and never set "none" to get a merge through.

**`merge_guard` not set: the shell path.** `merges.py merge` merges nothing here: it runs `gh` where the repo's merge guard cannot see it, so it is off until RH names that guard. Run `merges.py check <n> --repo <owner/name>`. On `MERGE #n: yes`, in the same step, type this line in the shell with the repo as a literal name, never a shell variable (the guard misreads one):

`gh pr merge <n> --repo <owner/name> --merge --delete-branch`

Then `prs drop <n>`: that lands the session that recorded the PR. The repo's guard reads the line and may refuse it; tell RH what it said and never work around it.

**`merge_guard` set: `merges.py merge <n> --repo <owner/name>`.** It runs the same check as `merges.py check <n>` and prints one line per step:

- `MERGE #n: yes ...`, then `MERGED #n: gh pr merge <n> --repo <owner/name> --merge --delete-branch`, then `RECORDED #n: ...`: it merged the PR in one `gh` call with the repo as a literal argument, and dropped it from the state file as `prs drop <n>` does. That lands the session that recorded the PR (SKILL.md Landed sessions and closeout).
- `MERGE #n: no ...`: it merged nothing; the line gives the reason and the next step (below).
- `GUARD #n: ok ...` or `GUARD #n: none ...`: the repo's guard allowed the literal `gh pr merge` line, or RH set "none" for a repo with no guard.
- `GUARD #n: no ...`: the repo's guard refused, failed or could not be run, or no `merge_guard` is set. Nothing merged. A refusal: tell RH what it said; never work around it. Not set: the shell path above.
- `GATE FILES #n: not checked ...`: no `gate_paths` is set, so this run did not look for gate files (Gate-file PRs).
- `MERGE FAILED #n ...`: `gh` could not merge. The state file is untouched; read the PR and run it again.

`merge` adds no authority: the check still needs RH's recorded approval. `check` alone answers "may it merge now?" without merging.

The check says yes when RH's approval still covers the commit the PR is on now, every check is green on that commit, GitHub reports no merge conflict, and master is not red. Anything else, a failed read of GitHub included, is a no. How far the PR is behind its base is printed in the yes and never makes a no.

- **`no`, checks red, pending or missing:** no merge. Red: tell RH which check and its link, and tell the owning session what to fix. Pending: wait for the session's or the app's next report, then check again; no timer. A carried approval changes nothing here: the checks must be green on the new commit.
- **`no`, his approval does not cover the commit it is on:** `check` names the two commits and why. When the reason is that the commits could not be read, run `check` once more. Otherwise read what was pushed (`gh pr view <n> --json commits`), tell RH in one line and ask again; on his yes run `approve` again.
- **`no`, merge conflict:** tell the owning session to merge the base in and resolve it. When it is green, tell RH what was resolved and ask again; on his yes run `approve` again.
- **`no`, GitHub has not said whether it conflicts:** it works that out shortly after a push. Run `check` again; never merge on a guess.
- Never re-run, skip or bypass a check or branch protection to get a yes.

## Gate-file PRs

Some repos let only the CI owner change their gate files, and their merge guard refuses a PR that touches one unless it carries the CI owner's label, applied after the PR's head commit (Agisoft_Coding ADR 0007: label `ci-owner-ok`, the files listed in `.github/gate-files.txt`, problems reported on #1079). A session cannot add that label; RH can. A push after the label needs it again.

- **Settings.** `merges.py` reads the repo's gate files from `lead.json` beside the state file, or from `--gate-paths <file>` for one run. With no list it detects nothing. For Agisoft_Coding:

  ```
  {"repo": "RH-StahlyEngineering/Agisoft_Coding",
   "gate_paths": "C:\\Users\\rharbach\\Desktop\\Agisoft_Coding\\.github\\gate-files.txt",
   "merge_guard": "C:\\Users\\rharbach\\Desktop\\Agisoft_Coding\\.claude\\hooks\\guard-pr-merge.py"}
  ```

  `gate_paths` is that file's name (kept current by the checkout on master) or the list itself: `[".github/gate-files.txt", ".github/workflows/", ".claude/hooks/", "scripts/quality-gate.sh", "tests/known_failures.txt", ...]`. A line ending in `/` is a folder; any other is a glob on the whole path. `gate_label` names another label than `ci-owner-ok`. Changing `lead.json` is RH's word.
- **The label line.** For a waiting PR that changes a gate file, `list` and `check` print `GATE LABEL  #n ...` and under it the paste-ready line, when the label is missing or older than the head commit:

  `gh pr edit <n> --repo <owner/name> --add-label ci-owner-ok` (older label: `--remove-label` first, in the same line)

  When the PR is green, give RH that line as printed, with the merge question. After any new commit run `list` again and give him the new line. Until the label is fresh, `check` and `merge` say no; his approval stands.
- **The repo's guard.** `merge` runs `gh` itself, so the repo's merge guard (a hook on your own shell commands) does not see it. So `merge` works only with `merge_guard` set: the guard script's path (it is shown the literal `gh pr merge` line first, and its refusal or failure merges nothing), or "none" for a repo that has no guard. Not set: the shell path (Merging one PR). RH sets it; ask him once per repo, with the path you found.
- **No `gate_paths`.** `list` and `check` print no label line, and `merge` prints `GATE FILES #n: not checked`: the repo's guard is then the only gate-file check.
- Never add the label yourself, and never tell a session to.

## Red master

Some repos stop merges while their main branch is red (Agisoft_Coding ADR 0005): an issue titled "Master is red", labelled `master-red`, is open, and only the PR the CI owner labels `fixes-master` may merge.

- `merges.py` reads that issue. While it is open, `check` says no for every PR but the labelled fix, RH's approval or not. Tell RH once that merges are held and by which issue; his approvals stand and you merge when the issue closes.
- The fix still needs RH's approval and green checks like any PR.
- Never add or remove `fixes-master` or `master-red`, and never close the issue: they are the CI owner's.

## Gate problems

A gate problem is a check, hook or push gate that fails for a reason outside the change under test: the date, another PR, the machine, a test already red on master (ADR 0007).

- It goes to the issue `merges.py list` names on its `GATE PROBLEMS` line: the standing gate-problem issue, or the "Master is red" issue while that is open. Tell the session that met it to comment there with the symptom, the log and its branch, and to carry on with other work.
- Nobody but the CI owner changes gate files (workflows, hooks, the push gate, known-failure lists). Never tell a session to patch, skip or re-run its way past a gate, and don't do it yourself.
- No such issue in the repo: tell RH.
