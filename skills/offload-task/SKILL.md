---
name: offload-task
description: Trigger this if the user says 'big task'. They may also name a model and reasoning effort.
---

# Big Task

Split the work across subagents to finish sooner and to record how each model
performs. You plan, decide, verify, and report. The children execute.

`scripts/offload.py` below means the script in this skill's folder.

## Steps

1. **Break the task down.** Answer these before doing any of the work yourself:
   - Can I break this task into smaller tasks? If not, it is one piece. Keep
     going with the questions below.
   - If yes, how? Split along lines that don't overlap:
     - by question: separate things to find out, each a read-only search or audit;
     - by area: changes to files or modules that don't touch each other;
     - by phase: investigate, implement, test, review.
   - Which pieces don't depend on each other? Those run in parallel.
   - Which pieces need another piece's result first? Those wait for it.
   - Which pieces are mine? Keep decisions, work that needs the user, and small
     steps that would take longer to brief than to do. Delegate the rest.
   - Which pieces need less intelligence? Searches, test runs, log triage and
     short scripts can go to a smaller model.
   - Can I write a "done when" for each piece? If not, clarify its outcome or
     split it further.

2. **Open the task and check the trial arm.** Once you have the plan (with no
   work done yet), run
   `python scripts/offload.py task-start --size <S|M|L> --pieces <N>` (S = under
   about 30 minutes of work, M = up to about two hours, L = more; `--pieces N` =
   every piece in the plan, yours included, or 1 if it can't be split). Add
   `--arm skill` if the user's message names models or explicitly asks for
   subagents (a forced arm is logged but kept out of the comparison). Never pick
   or re-roll the arm yourself. It prints a task id and an arm:
   - **direct**: tell the user in one line that this task is a trial task done
     without the skill. Do the whole task yourself in this thread with no
     delegation, no model picking and no recording, then finish with step 8.
   - **skill**: post the plan as a short list (each piece, who does it, and what
     it waits on) and carry on without waiting, unless a piece needs a decision
     from the user. If the whole task is one piece you can finish yourself in
     about 10 minutes, and the user did not name a model or ask for subagents,
     do it directly instead of delegating, then finish with step 8. If new work
     turns up later in the task, break it down as in step 1, under the same task
     id.

3. **Pick an agent for each delegated attempt.** Call
   `orchestrator_capabilities` once per thread before `next`, and map what it
   can run to the script's labels. Use `gpt-6.1-sol` for GPT-6.1 Sol and
   `gpt-6.3-astra` for GPT-6.3 Astra. The other labels are `opus-5.5`,
   `sonnet-5.5`, `haiku-5.5` and `gemini-4-neon`. Run
   `python scripts/offload.py next --available <labels>` (comma-separated) once
   per piece attempt, retries included (an explore pair is one call), before
   choosing a model. If it prints labels under `unknown`, correct them for later
   calls; do not re-run this one. Add `--user` when the user named the model. It
   prints the branch:
   - **user**: use the model the user named. If they gave no effort, use high.
   - **exploit**: run `python scripts/offload.py history` and pick the
     cheapest-tier row (model and effort) for an available model with at least 3
     runs and at least 80% accepted under this piece's shape (shapes are listed
     in step 7; the legacy lines don't count). Otherwise default to Haiku 5.5 on
     medium for searches, test runs, log triage and short scripts, Sonnet 5.5 on
     high for code and technical work, and GPT-6.1 Sol on high for research and
     audits (Opus 5.5 on high if Sol is not available).
   - **explore**: the output lists two `agents` from different providers at one
     effort; run both on the same piece from the same starting state (the script
     prints `exploit` instead when nothing is left to explore).

4. **Start the pieces.**
   - Resolve each label from `orchestrator_capabilities` to its exact provider
     instance, model ID and effort option. If a chosen model is unavailable,
     tell the user. Never substitute quietly.
   - Call `delegate_task` once per agent, with the effort in `target.options`.
     Start every piece whose inputs are ready in the same turn.
   - Give `isolation: "worktree"` to both explore runs when they edit files, and
     to any child that edits files while another child runs. A worktree starts
     from the last commit, so make sure the changes a piece depends on are
     there first.
   - The children can't see this thread, so write a self-contained brief:

     ```text
     Goal: <one piece>
     Context: <key facts, absolute paths in the child's own checkout, commands>
     Scope: <allowed tools and paths; no commits, pushes or sub-delegation unless stated>
     Done when: <acceptance criteria>
     Report: outcome, evidence (exit codes, citations, file paths), blockers. Be brief.
     ```

5. **Work while they run.** Do your own pieces. Follow the returned `next`
   exactly, including ending your turn when it says to; a child's completion
   wakes you. Cancel runs you no longer need with `task_cancel`.

6. **Verify each result as it arrives.**
   - Check the evidence: the decisive test output, the diff, or the cited
     sources. A failed run, or a finished run missing its report or required
     evidence, is a failure. A wait timeout is not; the child is still running.
   - Judge each run on what it delivered before your fixes, and record it in
     step 7.
   - For explore, wait for both results. Keep the better acceptable one and
     discard the other run's changes.
   - If no result for the piece is acceptable, retry it once through steps 3
     to 7, with a corrected brief if needed. If the retry also fails, finish the
     piece yourself.
   - Apply each accepted worktree diff to your checkout. A dependent piece that
     edits files must see those changes: commit them first if it runs in a
     worktree, or run it in your checkout when no other child is running.

7. **Record each child attempt.** Record each attempt exactly once, on what it
   delivered before your fixes:

   ```sh
   python scripts/offload.py record <model> <effort> <accepted|reworked|failed> \
     --shape <shape> --task <id> --child <childThreadId> \
     [--peer <model> --won|--lost] [--note "<one line>"]
   ```

   - Outcomes: `accepted` = usable as delivered, `reworked` = usable only after
     your fixes, `failed` = not usable. Judge an explore run on its own work: a
     good run you discarded because its peer was better is still `accepted`,
     with `--lost`.
   - Shapes (`--shape`): `audit`, `debugging`, `implementation`, `small-edit`,
     `test-triage`, `diff-review`, `research`, `script`, `ui`.
   - Pass `--task <id>` from `task-start` and `--child <childThreadId>` from
     `delegate_task`.
   - For explore runs, record each run separately with `--peer <model>`, plus
     `--won` or `--lost` when one beat the other.
   - `--note` is optional: one line, 160 characters max, written for someone
     choosing a model on another project. No file, product or company names, and
     no findings.
   - Use the script's model label (such as `sonnet-5.5`), not the provider's
     model ID, and the effort actually used. For a model outside the pool, reuse
     its existing label in `history` if it has one.
   - Do not record a run that infrastructure blocked, or one that failed because
     your brief was wrong.

8. **Put it together and report.** Run the final checks on the combined result.
   Just before sending the final report (in both arms), run
   `python scripts/offload.py task-end <id> --thread <parentThreadId>` once per
   task, using `parentThreadId` from `orchestrator_capabilities` (call it now if
   you have not yet). Report the outcome, the evidence, any child thread links
   and any open issues. Do not forward raw logs. End the final report with one
   line asking the user to rate the task, for example:
   - **skill**: `Rate t007: usable | fixed | redone, and better | same | worse than without the skill.`
   - **direct**: `Rate t007: usable | fixed | redone.`

   If the user replies with more work instead of a rating, do it and repeat the
   rating line without a second `task-end`. When they reply with a rating, run
   `python scripts/offload.py rate <id> <usable|fixed|redone> [better|same|worse]`
   (the last word is required for a skill task and left out for a direct one).
   If a skill-task rating leaves out the comparison, ask for it; never fill it
   in yourself.

## Data

The data lives in `~/.local/share/offload-task/` (`$XDG_DATA_HOME/offload-task`
if set, or `$OFFLOAD_DATA` to override), so updating the skill keeps it:
- `state.json`: call counters and the trial's assignment block.
- `runs.jsonl`: one line per child attempt.
- `tasks.jsonl`: task start, end and rating events.
- `history.csv`: read-only legacy per-model averages from before `runs.jsonl`.

Do not edit these files by hand. Run `python scripts/offload.py report` to
compare the two trial arms.
