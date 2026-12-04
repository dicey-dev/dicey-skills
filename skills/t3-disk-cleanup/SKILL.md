---
name: t3-disk-cleanup
description: Trigger this if the user says 't3 cleanup time'.
---

# T3 Disk Cleanup

Free disk space by finding and removing unneeded git worktrees across all
projects without losing any work.

Discovery and asking owners are read-only: never edit files, commit, delete, or
alter any thread's work while investigating. Change nothing on disk until the
user approves the removal plan; that approval covers only what the table lists
(worktree removals, listed branch deletions, and any stashes, backups, or
copies needed to preserve work).

## Steps

1. **Inventory worktrees.**
   - List T3 projects (`t3_project_list`) and run `git worktree list --porcelain`
     in each repo.
   - Find worktrees outside `~/.t3/worktrees/<repo>/` by searching `$HOME` for
     `.git` *files* pointing to `worktrees/` (not `.git` directories or
     submodules), pruning heavy trees (`node_modules`, `.venv`, `.cache`)
     during the search. Resolve each repo via `git rev-parse --git-common-dir`.
   - Record stale `prunable` entries and `locked` worktrees (with their lock
     reason). Keep locked worktrees by default. Skip main checkouts and the
     worktree you are running in.

2. **Inspect git state.** For each candidate worktree, collect:
   - Branch name or detached `HEAD`.
   - Uncommitted and untracked changes (`git status --porcelain`).
   - Non-regenerable ignored files (`git status --porcelain --ignored=matching`),
     such as `.env`, local configs, local DBs, or notes; skip rebuildable trees
     like `node_modules`, `.venv`, `target`, or `dist`.
   - Commits not on any remote (`git rev-list HEAD --not --remotes`).
   - Commits whose patches are not in the upstream default branch
     (`git cherry <upstream> HEAD`).
   - Last commit date and most recent file-change date.

3. **Check PR state.**
   - Inside each repo, run
     `gh pr list --head <branch> --state all --json number,state,mergedAt,headRefOid,url`.
   - For merged PRs, compare the PR's final commit (`headRefOid`) with local
     `HEAD` (if a branch name was reused, match the latest PR or `headRefOid`).
     A squash- or rebase-merged branch whose remote was deleted looks unpushed
     to git even though its work is already merged.

4. **Map each worktree to its owner thread.**
   - Open `~/.t3/userdata/statev2.sqlite` **read-only** (`file:...?mode=ro`).
   - Match `worktreePath` in `orchestration_v2_projection_threads.payload_json`
     (treat rows with `deleted_at` set as unowned).
   - For worktrees T3 did not create, query the full-text message index with a
     double-quoted FTS5 phrase (quoting avoids syntax errors on `/` and `-`):
     `SELECT DISTINCT m.thread_id FROM orchestration_v2_message_search s JOIN orchestration_v2_projection_messages m ON m.rowid = s.rowid WHERE s.text MATCH '"<path-or-branch>"'`.
   - For a delegated child thread, resolve its parent via
     `payload_json.lineage.parentThreadId` or
     `orchestration_v2_projection_subagents` (`child_thread_id` → `thread_id`) —
     the parent owns the decision. Avoid calling `t3_thread_read` on a child
     thread, because reading a child's final result marks it delivered.
   - Read the owner's recent messages (`t3_thread_read`) for context metadata
     misses, such as paused work or changed scope.
   - If no live thread owns a worktree, mark it unowned and carry its findings
     to the approval gate.

5. **Measure real disk savings.**
   - Check the filesystem with `stat -f -c %T <path>`.
   - On btrfs, `du` overstates savings because virtualenvs and similar trees
     share storage through reflinks. Run `btrfs filesystem du -s <path>` and
     report the **exclusive** size as the guaranteed saving next to the apparent
     size.
   - On other filesystems, use `du -sh <path>`.

6. **Check live use.**
   - Inspect `/proc/*/cwd` (and open handles via `/proc/*/fd` or `lsof +D` if
     available) for processes using any candidate worktree (editors, language
     servers, dev servers, shells). Flag active processes and keep those
     worktrees unless the user explicitly approves otherwise.

7. **Ask the owners.**
   - Before contacting a thread, snapshot its full state from
     `orchestration_v2_projection_threads.payload_json` (settled, snoozed and
     until when, and so on).
   - Send each owner your findings (including any non-regenerable ignored
     files) via `t3_thread_send` with an `outputSchema` returning
     `{path, verdict: "safe_to_remove" | "keep", reason}`, then wait with
     `t3_thread_wait` (`untilOutput: true`; if it times out, call it again or
     follow `next`). Note that `outputSchema` queues rather than steering a
     running turn.
   - Tell each owner to **answer only**: no edits, commits, pushes, or
     deletions; if idle with paused work, answer and stop without resuming it.
   - Afterwards, restore every contacted thread to its exact original state
     (e.g., via `t3_thread_organize`). A thread that was mid-task must pause,
     answer, then carry on with its own work. Contacting a thread must never
     leave it changed or derailed.

8. **Approval gate.**
   - Present one table of removal candidates: worktree, exclusive size freed
     (plus apparent size), owner's verdict and reason, what will be preserved
     (stashes, backup branches, copied non-regenerable ignored files, kept
     branches), and which branches (if any) will be deleted.
   - Total the guaranteed savings (and apparent size).
   - List every worktree you are keeping and why (including locked ones and
     their lock reason).
   - Change nothing until the user approves, and honor every exclusion.

9. **Remove approved worktrees safely.**
   - Record `df` before starting removals.
   - For each approved worktree:
     - Copy out any flagged non-regenerable ignored files to the agreed
       location first (git stashes skip ignored files, while `git worktree
       remove` deletes them).
     - If uncommitted or untracked changes exist, stash them from inside the
       worktree: `git stash push -u -m "<tag>: <worktree> (<branch>)"`. Stashes
       live in the shared repo and survive removal; record each stash's SHA via
       `git stash list --format='%H %gs'`.
     - If `HEAD` is detached and `git rev-list HEAD --not --branches --tags --remotes`
       is non-empty, create a `backup/<name>` branch at `HEAD` first.
     - Run `git worktree remove <path>` **without** `--force` so git refuses if
       anything was missed (including submodules). On any refusal, stop and
       report to the user instead of forcing.
   - Run `git worktree prune -v` in each affected repo.

10. **Clean up approved safe branches only.**
    - Delete an approved local branch only when its PR is merged, the PR's
      final commit equals the local branch tip, and no stash was made from it.
    - Use `git branch -D`, because squash-merged branches fail `-d`.
    - Keep every other branch — exploration, paused, unmerged, stashed, and
      `backup/*` branches. Branches cost almost no disk, and some hold the only
      copy of work.

11. **Verify and report.**
    - Re-run `git worktree list` and `git stash list --format='%H %gs'` in each
      affected repo.
    - Compare `df` before and after (on btrfs, space reclamation may lag or be
      held by snapshots — report the measured delta).
    - Confirm every queried thread's state (ignoring activity timestamps such as
      `updatedAt`) matches its pre-contact snapshot in
      `orchestration_v2_projection_threads.payload_json`.
    - Report what was removed, disk space freed, and everything preserved
      (stash SHAs and messages, backup branches, copied ignored files, kept
      worktrees, kept branches).
