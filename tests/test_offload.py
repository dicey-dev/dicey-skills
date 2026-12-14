"""Tests for skills/offload-task/scripts/offload.py. Run: python -m unittest discover tests"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/offload-task/scripts/offload.py"


class OffloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.db = Path(self.tmp.name) / "state.sqlite"

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, ok=True):
        env = dict(os.environ, OFFLOAD_DATA=str(self.data), T3_STATE_DB=str(self.db))
        p = subprocess.run([sys.executable, str(SCRIPT), *args], env=env,
                           capture_output=True, text=True)
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def json_cli(self, *args):
        return json.loads(self.run_cli(*args).stdout)

    def legacy(self, rows):
        self.data.mkdir(parents=True, exist_ok=True)
        head = ("model,effort,runs,correctness,completeness,adherence,evidence,clarity,"
                "efficiency,independence,review\n")
        body = "".join(f'{m},{e},{n},5,5,5,5,5,5,5,"x. Guard against: y."\n' for m, e, n in rows)
        (self.data / "history.csv").write_text(head + body)

    def test_cycle_explores_one_in_five(self):
        branches = [self.json_cli("next")["branch"] for _ in range(10)]
        self.assertEqual(branches.count("explore"), 2)
        self.assertEqual(self.json_cli("next", "--user")["branch"], "user")

    def test_explore_uses_only_available_models_from_two_providers(self):
        for _ in range(2):
            self.run_cli("next")
        out = self.json_cli("next", "--available", "haiku-5.5, gemini-4-neon ,opus-5.5")
        self.assertEqual(out["branch"], "explore")
        models = {a["model"] for a in out["agents"]}
        self.assertEqual(len(models), 2)
        self.assertIn("gemini-4-neon", models)
        self.assertTrue(models <= {"haiku-5.5", "gemini-4-neon", "opus-5.5"})
        self.assertEqual(len({a["effort"] for a in out["agents"]}), 1)

    def test_openai_models_can_explore_with_another_provider(self):
        for model in ("gpt-6.1-sol", "gpt-6.3-astra"):
            cycle = [self.json_cli("next", "--available", f"{model},gemini-4-neon") for _ in range(5)]
            self.assertNotIn("unknown", cycle[0])
            pair = [r["agents"] for r in cycle if r["branch"] == "explore"]
            self.assertEqual(len(pair), 1)
            self.assertEqual({a["model"] for a in pair[0]}, {model, "gemini-4-neon"})
            self.run_cli("record", model, "high", "accepted", "--shape", "audit")
            self.assertIn(f"{model}/high tier 3", self.run_cli("history").stdout)

    def test_openai_models_cannot_explore_together(self):
        for _ in range(2):
            self.run_cli("next")
        out = self.json_cli("next", "--available", "gpt-6.1-sol,gpt-6.3-astra")
        self.assertNotIn("unknown", out)
        self.assertEqual(out["branch"], "exploit")
        self.assertIn("explore skipped", out["note"])

    def test_explore_falls_back_to_exploit_when_pool_is_explored(self):
        self.legacy([(m, e, 5) for m in ("opus-5.5", "sonnet-5.5", "haiku-5.5", "gpt-6.1-sol",
                                         "gpt-6.3-astra", "gemini-4-neon") for e in ("medium", "high")])
        for _ in range(2):
            self.run_cli("next")
        out = self.json_cli("next")
        self.assertEqual(out["branch"], "exploit")
        self.assertIn("explore skipped", out["note"])

    def test_unknown_available_label_is_reported(self):
        self.assertEqual(self.json_cli("next", "--available", "unknown-model")["unknown"],
                         ["unknown-model"])

    def test_record_and_history(self):
        self.legacy([("opus-5.5", "high", 24)])
        self.run_cli("record", "haiku-5.5", "Medium", "accepted", "--shape", "audit",
                     "--note", "skips full reads")
        self.run_cli("record", "haiku-5.5", "medium", "reworked", "--shape", "audit",
                     "--peer", "gpt-6.1-sol", "--lost")
        out = self.run_cli("history").stdout
        self.assertIn("haiku-5.5/medium tier 1: 2 runs, 50% accepted, 50% reworked, h2h 0-1", out)
        self.assertIn("skips full reads", out)
        self.assertIn("opus-5.5/high: 24 runs, 5.00. Guard: y.", out)

    def test_record_rejects_bad_input(self):
        self.assertNotEqual(self.run_cli("record", "x", "high", "great", "--shape", "audit",
                                         ok=False).returncode, 0)
        self.assertNotEqual(self.run_cli("record", "x", "high", "accepted", "--shape", "audit",
                                         "--won", ok=False).returncode, 0)
        self.assertNotEqual(self.run_cli("record", "x", "high", "accepted", "--shape", "audit",
                                         "--note", "a" * 161, ok=False).returncode, 0)

    def make_db(self):
        con = sqlite3.connect(self.db)
        con.executescript("""
          create table orchestration_v2_projection_subagents(thread_id, child_thread_id, started_at, completed_at);
          create table orchestration_v2_projection_provider_turns(thread_id, started_at, completed_at, payload_json);
          create table orchestration_v2_projection_messages(thread_id, role, created_at, payload_json);
        """)
        usage = lambda i, c, o: json.dumps({"turnTokenUsage": {"inputTokens": i, "cachedInputTokens": c,
                                                               "outputTokens": o}})
        con.execute("insert into orchestration_v2_projection_subagents values"
                    "('parent','child','2026-01-01T00:00:00.000Z','2026-01-01T00:12:00.000Z')")
        con.execute("insert into orchestration_v2_projection_provider_turns values"
                    "('child','2026-01-01T00:01:00.000Z','2026-01-01T00:11:00.000Z',?)",
                    (usage(1000, 400, 50),))
        con.commit()
        return con

    def test_record_reads_child_minutes_and_tokens(self):
        self.make_db().close()
        row = json.loads(self.run_cli("record", "opus-5.5", "high", "accepted", "--shape",
                                      "debugging", "--child", "child").stdout)
        self.assertEqual((row["minutes"], row["fresh_tokens"], row["out_tokens"]), (12.0, 600, 50))

    def test_record_survives_missing_t3_state(self):
        row = json.loads(self.run_cli("record", "opus-5.5", "high", "accepted", "--shape",
                                      "debugging", "--child", "nope").stdout)
        self.assertNotIn("minutes", row)

    def test_trial_assigns_one_in_three_direct(self):
        arms = [self.json_cli("task-start", "--size", "M", "--pieces", "2")["arm"] for _ in range(6)]
        self.assertEqual(arms.count("direct"), 2)
        forced = self.json_cli("task-start", "--arm", "direct")
        self.assertFalse(forced["trial"])

    def test_report_reads_followups_and_tokens_from_t3_state(self):
        con = self.make_db()
        con.execute("delete from orchestration_v2_projection_subagents")
        con.commit()
        t = self.json_cli("task-start")["task"]
        at = lambda off: f"strftime('%Y-%m-%dT%H:%M:%fZ','now','{off}')"
        msg = "insert into orchestration_v2_projection_messages values('parent','user',{},?)"
        for by in ("user", "agent"):  # only your own messages count
            con.execute(msg.format(at("+1 second")), (json.dumps({"createdBy": by}),))
        con.execute(f"insert into orchestration_v2_projection_subagents values"
                    f"('parent','child',{at('+1 second')},{at('+1 second')})")
        # The parent turn that does the work began before task-start.
        con.execute(f"insert into orchestration_v2_projection_provider_turns values"
                    f"('parent',{at('-1 minute')},null,?)",
                    (json.dumps({"turnTokenUsage": {"inputTokens": 100, "outputTokens": 10}}),))
        con.commit()
        time.sleep(1.2)
        self.run_cli("task-end", t, "--thread", "parent")
        self.assertNotIn("tokens", self.run_cli("report").stdout)  # parent turn still running
        con.execute(f"update orchestration_v2_projection_provider_turns set completed_at={at('+0 second')} "
                    "where thread_id='parent'")
        con.execute(msg.format(at("+0 second")), (json.dumps({"createdBy": "user"}),))  # the rating
        con.commit()
        con.close()
        time.sleep(0.1)
        self.run_cli("rate", t, "usable", "better")
        out = self.run_cli("report").stdout
        self.assertIn("median 1 follow-ups", out)
        self.assertIn("median 760 tokens", out)  # parent 110 + child 600 fresh + 50 out

    def test_rate_and_report_verdict(self):
        self.run_cli("task-end", "t999", ok=False)
        results = {"skill": ("usable", "better"), "direct": ("fixed",)}
        for _ in range(15):
            t = self.json_cli("task-start", "--pieces", "2")
            self.run_cli("task-end", t["task"])
            self.run_cli("rate", t["task"], *results[t["arm"]])
        out = self.run_cli("report").stdout
        self.assertIn("15/30 in the trial", out)
        self.assertIn("multi-piece", out)
        self.assertIn("verdict: keep", out)  # rated better on 60% or more

    def test_report_simplifies_when_no_gain(self):
        for _ in range(15):
            t = self.json_cli("task-start")
            self.run_cli("task-end", t["task"])
            self.run_cli("rate", t["task"], "usable", "same")
        self.assertIn("verdict: simplify", self.run_cli("report").stdout)

    def test_report_drops_when_skill_is_worse(self):
        results = {"skill": ("redone", "worse"), "direct": ("usable",)}
        t = self.json_cli("task-start", "--arm", "skill")
        self.run_cli("rate", t["task"], "usable", ok=False)  # skill tasks need better/same/worse
        for _ in range(15):
            t = self.json_cli("task-start")
            self.run_cli("rate", t["task"], *results[t["arm"]])
        self.assertIn("verdict: drop", self.run_cli("report").stdout)


if __name__ == "__main__":
    unittest.main()
