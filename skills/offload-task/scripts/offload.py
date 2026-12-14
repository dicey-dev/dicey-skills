#!/usr/bin/env python3
"""Pick models for the offload-task skill, log each child run, and run the utility trial.

  offload.py next [--user] [--available opus-5.5,haiku-5.5,...]
  offload.py history [--days 60]
  offload.py record <model> <effort> <accepted|reworked|failed> --shape <shape>
                    [--task t001] [--child <thread id>] [--peer <model>] [--won|--lost]
                    [--note "<one line>"]
  offload.py task-start [--size S|M|L] [--pieces N] [--arm skill|direct]
  offload.py task-end <task> [--thread <thread id>]
  offload.py rate <task> <usable|fixed|redone> [better|same|worse]
  offload.py report

Data lives in $OFFLOAD_DATA, else $XDG_DATA_HOME/offload-task, else
~/.local/share/offload-task:
  state.json    call counters and the trial's assignment block
  runs.jsonl    one line per child attempt (append-only)
  tasks.jsonl   one line per task event: start, end, rate (append-only)
  history.csv   legacy per-model averages from before runs.jsonl (read-only)

With --child (record) or --thread (task-end, read by report), minutes, tokens
and your follow-up messages come from T3 Code's local state
($T3_STATE_DB, else ~/.t3/userdata/statev2.sqlite), opened read-only. Anything
missing there is left out; it never blocks a record.
"""
import argparse
import csv
import fcntl
import json
import os
import random
import sqlite3
import statistics
import sys
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = Path(os.environ.get("OFFLOAD_DATA") or Path(
    os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "offload-task")
STATE = DATA / "state.json"
RUNS = DATA / "runs.jsonl"
TASKS = DATA / "tasks.jsonl"
LEGACY = DATA / "history.csv"
T3_DB = Path(os.environ.get("T3_STATE_DB") or Path.home() / ".t3/userdata/statev2.sqlite")

# Explore pool, grouped by provider. Names are labels: resolve exact IDs with
# orchestrator_capabilities, and pass the ones it can run with --available.
MODELS = {
    "anthropic": ["opus-5.5", "sonnet-5.5", "haiku-5.5"],
    "openai": ["gpt-6.1-sol", "gpt-6.3-astra"],
    "google": ["gemini-4-neon"],
}
# Relative price, cheapest first. A rough guide for exploit; edit when prices move.
TIERS = {"haiku-5.5": 1, "sonnet-5.5": 2, "gemini-4-neon": 2,
         "opus-5.5": 3, "gpt-6.1-sol": 3, "gpt-6.3-astra": 3}
EFFORTS = ["medium", "high"]
CYCLE = ["exploit", "exploit", "explore", "exploit", "exploit"]  # 1 in 5 explores
EXPLORE_CAP = 5  # a model and effort with this many runs is no longer explored
SHAPES = ["audit", "debugging", "implementation", "small-edit", "test-triage",
          "diff-review", "research", "script", "ui"]
OUTCOMES = ["accepted", "reworked", "failed"]
TRIAL_TASKS = 30  # randomised tasks before the trial ends
BLOCK = ["skill", "skill", "direct"]  # one in three trial tasks runs without the skill
RESULT_POINTS = {"usable": 3, "fixed": 2, "redone": 1}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


@contextmanager
def locked():
    DATA.mkdir(parents=True, exist_ok=True)
    fd = os.open(DATA, os.O_RDONLY)  # lock the folder; no lock file left behind
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def write_atomic(path, text):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def load_state():
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    state.setdefault("calls", 0)
    state.setdefault("decisions", 0)
    state.setdefault("block", [])
    return state


def save_state(state):
    write_atomic(STATE, json.dumps(state, indent=2) + "\n")


def read_jsonl(path):
    if not path.exists():
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def append_jsonl(path, row):
    with open(path, "a") as f:
        f.write(json.dumps(row) + "\n")


def load_legacy():
    if not LEGACY.exists():
        return {}
    with open(LEGACY, newline="") as f:
        return {(r["model"], r["effort"]): r for r in csv.DictReader(f)}


# --- T3 Code state (read-only, best effort) -------------------------------

def t3_connect():
    if not T3_DB.exists():
        return None
    try:
        return sqlite3.connect(f"file:{T3_DB}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return None


def turn_tokens(con, thread, lo=None, hi=None):
    """Fresh input and output tokens over a thread's turns that overlap lo..hi.

    Returns (fresh, out, complete); complete is False while an overlapping turn
    is still running, because its usage is not written yet.
    """
    sql = ("select completed_at, json_extract(payload_json,'$.turnTokenUsage') from "
           "orchestration_v2_projection_provider_turns where thread_id=?")
    args = [thread]
    if lo:
        sql += " and started_at<=? and coalesce(completed_at, ?)>=?"
        args += [hi, hi, lo]
    fresh = out = 0
    complete = True
    for done, raw in con.execute(sql, args):
        complete = complete and bool(done)
        u = json.loads(raw) if raw else {}
        other = u.get("otherUsage") or {}  # the harness's own subagents
        fresh += max((u.get("inputTokens") or 0) - (u.get("cachedInputTokens") or 0), 0)
        fresh += other.get("inputTokens") or 0
        out += (u.get("outputTokens") or 0) + (other.get("outputTokens") or 0)
    return fresh, out, complete


def child_stats(child):
    con = t3_connect()
    if not con:
        return {}
    try:
        row = con.execute("select started_at, completed_at from orchestration_v2_projection_subagents "
                          "where child_thread_id=?", (child,)).fetchone()
        stats = {}
        if row and row[0] and row[1]:
            stats["minutes"] = round((parse_ts(row[1]) - parse_ts(row[0])).total_seconds() / 60, 1)
        fresh, out, complete = turn_tokens(con, child)
        if complete and (fresh or out):
            stats["fresh_tokens"], stats["out_tokens"] = fresh, out
        return stats
    except (sqlite3.Error, ValueError):
        return {}
    finally:
        con.close()


def thread_stats(t):
    """Follow-ups and tokens for a closed task, read when the report runs.

    Tokens cover the parent's turns that overlap the task plus the children it
    started; they are left out while any of those turns is still running.
    Follow-ups are your messages after task-start up to the rating, not counting
    the rating message itself.
    """
    con = t3_connect()
    if not con:
        return {}
    thread, start, end = t["thread"], t["start"], t["end"]
    try:
        stats = {}
        if t.get("rated"):
            sent = con.execute(
                "select count(*) from orchestration_v2_projection_messages where thread_id=? "
                "and role='user' and created_at>? and created_at<=? "
                "and json_extract(payload_json,'$.createdBy')='user' "
                "and json_extract(payload_json,'$.delegatedCompletion') is null "
                "and json_extract(payload_json,'$.notification') is null",
                (thread, start, t["rated"])).fetchone()[0]
            stats["followups"] = max(sent - 1, 0)
        fresh, out, complete = turn_tokens(con, thread, start, end)
        for (child,) in con.execute(
                "select child_thread_id from orchestration_v2_projection_subagents "
                "where thread_id=? and started_at>=? and started_at<=? and child_thread_id is not null",
                (thread, start, end)):
            f, o, c = turn_tokens(con, child)
            fresh, out, complete = fresh + f, out + o, complete and c
        if complete:
            stats["tokens"] = fresh + out
        return stats
    except (sqlite3.Error, ValueError):
        return {}
    finally:
        con.close()


# --- model choice -----------------------------------------------------------

def run_counts():
    counts = defaultdict(int)
    for key, r in load_legacy().items():
        counts[key] += int(r["runs"])
    for r in read_jsonl(RUNS):
        counts[(r["model"], r["effort"])] += 1
    return counts


def explore_agents(available):
    """Two least-tried models from different providers at one effort, under the cap."""
    counts = run_counts()
    options = []
    for effort in EFFORTS:
        picks = []
        for models in MODELS.values():
            pool = [m for m in models if (not available or m in available)
                    and counts[(m, effort)] < EXPLORE_CAP]
            if not pool:
                continue
            fewest = min(counts[(m, effort)] for m in pool)
            model = random.choice([m for m in pool if counts[(m, effort)] == fewest])
            picks.append((fewest, random.random(), model))
        if len(picks) < 2:
            continue
        picks.sort()
        chosen = picks[:2]
        options.append((sum(c for c, _, _ in chosen), random.random(), effort,
                        random.sample([m for _, _, m in chosen], 2)))
    if not options:
        return None
    _, _, effort, models = min(options)
    return [{"model": m, "effort": effort} for m in models]


def cmd_next(args):
    available = {m.strip() for m in args.available.split(",") if m.strip()} if args.available else None
    unknown = sorted(available - {m for ms in MODELS.values() for m in ms}) if available else []
    with locked():
        state = load_state()
        state["calls"] += 1
        if args.user:
            branch = "user"
        else:
            branch = CYCLE[state["decisions"] % len(CYCLE)]
            state["decisions"] += 1
        save_state(state)
    out = {"call": state["calls"], "branch": branch}
    if branch == "explore":
        agents = explore_agents(available)
        if agents:
            out["agents"] = agents
        else:
            out["branch"] = "exploit"
            out["note"] = (f"explore skipped: no two providers have an available model "
                           f"with under {EXPLORE_CAP} runs")
    if unknown:
        out["unknown"] = unknown
    print(json.dumps(out, indent=2))


def cmd_history(args):
    state = load_state()
    print(f"calls: {state['calls']}, next branch: "
          f"{CYCLE[state['decisions'] % len(CYCLE)]}, data: {DATA}")
    since = datetime.now(timezone.utc) - timedelta(days=args.days)
    runs = [r for r in read_jsonl(RUNS) if parse_ts(r["at"]) >= since]
    by_shape = defaultdict(lambda: defaultdict(list))
    for r in runs:
        by_shape[r["shape"]][(r["model"], r["effort"])].append(r)
    if not runs:
        print(f"no runs logged in the last {args.days} days")
    for shape in sorted(by_shape):
        print(f"\n{shape}")
        rows = by_shape[shape]
        for (model, effort), rs in sorted(rows.items(), key=lambda kv: (TIERS.get(kv[0][0], 9), kv[0])):
            n = len(rs)
            acc = sum(r["outcome"] == "accepted" for r in rs)
            rew = sum(r["outcome"] == "reworked" for r in rs)
            mins = [r["minutes"] for r in rs if r.get("minutes") is not None]
            toks = [r["fresh_tokens"] + r["out_tokens"] for r in rs if r.get("fresh_tokens") is not None]
            h2h = [r for r in rs if r.get("won") is not None]
            parts = [f"  {model}/{effort} tier {TIERS.get(model, '?')}: {n} runs, "
                     f"{acc / n:.0%} accepted, {rew / n:.0%} reworked"]
            if mins:
                parts.append(f", {statistics.median(mins):.0f} min")
            if toks:
                parts.append(f", {statistics.median(toks) / 1000:.0f}k tok")
            if h2h:
                parts.append(f", h2h {sum(r['won'] for r in h2h)}-{sum(not r['won'] for r in h2h)}")
            print("".join(parts))
            notes = [r["note"] for r in rs if r.get("note")][-2:]
            for note in notes:
                print(f"    - {note}")
    legacy = load_legacy()
    if legacy:
        print("\nlegacy averages, 0-5 over seven scores (before runs.jsonl):")
        for (model, effort), r in sorted(legacy.items()):
            scores = [float(v) for k, v in r.items() if k not in ("model", "effort", "runs", "review")]
            guard = r["review"].split("Guard against:")[-1].strip() if "Guard against:" in r["review"] else ""
            print(f"  {model}/{effort}: {r['runs']} runs, {statistics.mean(scores):.2f}"
                  + (f". Guard: {guard if len(guard) <= 140 else guard[:139] + '…'}" if guard else ""))


def cmd_record(args):
    note = " ".join((args.note or "").split())
    if len(note) > 160:
        sys.exit("error: keep the note to one line of 160 characters or fewer")
    if (args.won or args.lost) and not args.peer:
        sys.exit("error: --won and --lost need --peer")
    row = {"at": now(), "model": args.model, "effort": args.effort.lower(), "outcome": args.outcome,
           "shape": args.shape}
    for key in ("task", "child", "peer"):
        if getattr(args, key):
            row[key] = getattr(args, key)
    if args.won or args.lost:
        row["won"] = bool(args.won)
    if note:
        row["note"] = note
    if args.child:
        row.update(child_stats(args.child))
    with locked():
        append_jsonl(RUNS, row)
    print(json.dumps(row))


# --- utility trial ------------------------------------------------------------

def load_tasks():
    tasks = {}
    for e in read_jsonl(TASKS):
        t = tasks.setdefault(e["task"], {"task": e["task"]})
        t.update({k: v for k, v in e.items() if k != "event"})
        if e["event"] == "start":
            t["start"] = e["at"]
        elif e["event"] == "end":
            t["end"] = e["at"]
        elif e["event"] == "rate":
            t["rated"] = e["at"]
        t.pop("at", None)
    return tasks


def cmd_task_start(args):
    with locked():
        tasks = load_tasks()
        state = load_state()
        task = f"t{len(tasks) + 1:03d}"
        trial_done = sum(t.get("trial", False) for t in tasks.values())
        event = {"event": "start", "task": task, "at": now(), "size": args.size,
                 "pieces": args.pieces}
        if args.arm:
            event.update(arm=args.arm, trial=False, forced=True)
        elif trial_done >= TRIAL_TASKS:
            event.update(arm="skill", trial=False)
        else:
            if not state["block"]:
                state["block"] = random.sample(BLOCK, len(BLOCK))
            event.update(arm=state["block"].pop(0), trial=True)
            save_state(state)
            trial_done += 1
        append_jsonl(TASKS, event)
    out = {k: event[k] for k in ("task", "arm", "trial")}
    if event["trial"]:
        out["trial_progress"] = f"{trial_done}/{TRIAL_TASKS}"
    print(json.dumps(out, indent=2))


def require_task(task):
    tasks = load_tasks()
    if task not in tasks or "start" not in tasks[task]:
        sys.exit(f"error: unknown task {task}; start one with task-start")
    return tasks[task]


def cmd_task_end(args):
    with locked():
        t = require_task(args.task)
        event = {"event": "end", "task": args.task, "at": now()}
        event["minutes"] = round((parse_ts(event["at"]) - parse_ts(t["start"])).total_seconds() / 60, 1)
        if args.thread:
            event["thread"] = args.thread
        append_jsonl(TASKS, event)
    print(json.dumps({k: v for k, v in event.items() if k != "event"}))


def cmd_rate(args):
    with locked():
        t = require_task(args.task)
        event = {"event": "rate", "task": args.task, "at": now(), "result": args.result}
        if t["arm"] == "skill":
            if not args.vs:
                sys.exit("error: a skill task also needs better, same or worse")
            event["vs"] = args.vs
        append_jsonl(TASKS, event)
    print(f"rated {args.task}: {args.result}"
          + (f", {args.vs} than working without the skill" if "vs" in event else ""))


def summarize(ts):
    rated = [t for t in ts if t.get("result")]
    out = {"n": len(ts), "ended": sum("end" in t for t in ts), "rated": len(rated)}
    if rated:
        out["result"] = statistics.mean(RESULT_POINTS[t["result"]] for t in rated)
        if any("vs" in t for t in rated):
            out["better"] = sum(t.get("vs") == "better" for t in rated) / len(rated)
    for key in ("minutes", "followups", "tokens"):
        vals = [t[key] for t in ts if t.get(key) is not None]
        if vals:
            out[key] = statistics.median(vals)
    return out


def describe(name, s):
    parts = [f"{name}: {s['n']} started, {s['ended']} ended, {s['rated']} rated"]
    if "result" in s:
        parts.append(f"result {s['result']:.2f}/3"
                     + (f", {s['better']:.0%} rated better" if "better" in s else ""))
    for key, unit in (("minutes", " min"), ("followups", " follow-ups"), ("tokens", " tokens")):
        if key in s:
            parts.append(f"median {s[key]:,.0f}{unit}")
    return "; ".join(parts)


def verdict(skill, direct):
    """The decision rule from the skill. None until each arm has 5 rated tasks."""
    if skill["rated"] < 5 or direct["rated"] < 5:
        return None
    if skill["result"] < direct["result"]:
        return "drop"
    if "followups" in skill and "followups" in direct and skill["followups"] > direct["followups"]:
        return "drop"
    faster = ("minutes" in skill and direct.get("minutes")
              and skill["minutes"] <= 0.75 * direct["minutes"])
    calmer = ("followups" in skill and "followups" in direct
              and skill["followups"] < direct["followups"])
    preferred = skill.get("better", 0) >= 0.6
    affordable = not ("tokens" in skill and "tokens" in direct) or skill["tokens"] <= 2 * direct["tokens"]
    return "keep" if (faster or calmer or preferred) and affordable else "simplify"


def cmd_report(_args):
    tasks = [t for t in load_tasks().values() if "start" in t]
    for t in tasks:
        if t.get("thread") and t.get("end"):
            t.update(thread_stats(t))
    trial = [t for t in tasks if t.get("trial")]
    print(f"tasks: {len(tasks)} ({len(trial)}/{TRIAL_TASKS} in the trial, "
          f"{sum(bool(t.get('forced')) for t in tasks)} with a forced arm)")
    unrated = [t["task"] for t in tasks if "end" in t and not t.get("result")]
    if unrated:
        print(f"waiting for a rating: {', '.join(unrated)}")
    for label, group in (("all trial tasks", trial),
                         ("multi-piece", [t for t in trial if (t.get("pieces") or 1) > 1]),
                         ("single-piece", [t for t in trial if (t.get("pieces") or 1) <= 1])):
        skill = summarize([t for t in group if t["arm"] == "skill"])
        direct = summarize([t for t in group if t["arm"] == "direct"])
        print(f"\n{label}\n  {describe('skill', skill)}\n  {describe('direct', direct)}")
        v = verdict(skill, direct)
        print(f"  verdict: {v or 'not enough rated tasks (5 per arm)'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("next", help="count a call and get its branch")
    p.add_argument("--user", action="store_true", help="the user named the model")
    p.add_argument("--available", help="comma-separated labels orchestrator_capabilities can run")
    p.set_defaults(func=cmd_next)

    p = sub.add_parser("history", help="recent runs by task shape, plus legacy averages")
    p.add_argument("--days", type=int, default=60)
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("record", help="log one child attempt")
    p.add_argument("model")
    p.add_argument("effort")
    p.add_argument("outcome", choices=OUTCOMES)
    p.add_argument("--shape", required=True, choices=SHAPES)
    p.add_argument("--task", help="the task id from task-start")
    p.add_argument("--child", help="the child thread id, to read minutes and tokens")
    p.add_argument("--peer", help="the other model in an explore pair")
    won = p.add_mutually_exclusive_group()
    won.add_argument("--won", action="store_true", help="this run beat its explore peer")
    won.add_argument("--lost", action="store_true", help="its explore peer beat this run")
    p.add_argument("--note", help="one line, 160 characters or fewer: what to guard against")
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("task-start", help="open a task and get its trial arm")
    p.add_argument("--size", choices=["S", "M", "L"])
    p.add_argument("--pieces", type=int, help="pieces in the plan")
    p.add_argument("--arm", choices=["skill", "direct"], help="the user forced an arm")
    p.set_defaults(func=cmd_task_start)

    p = sub.add_parser("task-end", help="close a task when the final report is sent")
    p.add_argument("task")
    p.add_argument("--thread", help="the parent thread id, to count follow-ups and tokens")
    p.set_defaults(func=cmd_task_end)

    p = sub.add_parser("rate", help="the user's verdict on a task")
    p.add_argument("task")
    p.add_argument("result", choices=list(RESULT_POINTS))
    p.add_argument("vs", nargs="?", choices=["better", "same", "worse"],
                   help="skill tasks only: compared with working without the skill")
    p.set_defaults(func=cmd_rate)

    sub.add_parser("report", help="compare the trial's arms").set_defaults(func=cmd_report)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
