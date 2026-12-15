"""Core tests: no network (a local mock server stands in for the backend).

    python -m unittest discover -s tests
"""
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import codex_image as ci  # noqa: E402
from mock_server import MockServer, make_png  # noqa: E402

SCRIPT = str(ROOT / "codex_image.py")


def fake_jwt():
    def b64(o):
        return base64.urlsafe_b64encode(json.dumps(o).encode()).decode().rstrip("=")
    claims = {"exp": int(time.time()) + 86400,
              "https://api.openai.com/auth": {"chatgpt_plan_type": "prolite", "chatgpt_account_id": "acc-test"}}
    return f"{b64({'alg': 'none'})}.{b64(claims)}.sig"


class CliCase(unittest.TestCase):
    """Fresh HOME/cache/Codex dir and a mock backend per test."""

    @classmethod
    def setUpClass(cls):
        cls.srv = MockServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.srv.mode, self.srv.png_size, self.srv.used_percent = "ok", (16, 9), 11
        self.srv.requests.clear()
        self.tmp = Path(tempfile.mkdtemp(prefix="ci-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "codex").mkdir()
        (self.tmp / "codex/auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {"access_token": fake_jwt()}}))
        self.cache = self.tmp / "cache"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_", "XDG_"))}
        self.env.update({"HOME": str(self.tmp), "USERPROFILE": str(self.tmp), "XDG_CACHE_HOME": str(self.cache),
                         "XDG_CONFIG_HOME": str(self.tmp / "config"), "CODEX_HOME": str(self.tmp / "codex"),
                         "CODEX_IMAGE_BASE_URL": self.srv.url, "CODEX_IMAGE_RETRY_DELAY": "0",
                         "PYTHONIOENCODING": "utf-8"})

    def run_cli(self, *args, env=None, stdin=None):
        e = dict(self.env, **(env or {}))
        p = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, env=e, input=stdin,
                           cwd=str(self.tmp), encoding="utf-8", timeout=120)
        return p

    def out(self, name="a.png"):
        return str(self.tmp / name)

    def history(self):
        f = self.cache / "codex-image/history.jsonl"
        return [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    PROMPT = "A copper kettle on a windowsill in soft morning light, steam rising, shallow depth of field, calm mood"

    def gen(self, name="a.png", *extra, env=None):
        return self.run_cli(self.PROMPT, "-o", self.out(name), *extra, env=env)


class TestRecordAndOutput(CliCase):
    def test_record_has_full_fields_and_quota_on_line(self):
        p = self.gen("a.png", "-a", "16:9")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("quota=11%", p.stdout)
        rec = self.history()[-1]
        for k in ("id", "ts", "version", "prompt", "final_prompt", "flags", "inputs", "out", "out_sha256", "raw_size",
                  "final_size", "seconds", "request_id", "quota", "parent", "depth", "status", "error",
                  "api_equiv_usd", "cache_key"):
            self.assertIn(k, rec)
        self.assertEqual(len(rec["id"]), 8)
        self.assertEqual(rec["status"], "ok")
        self.assertEqual(rec["request_id"], "req-test-1")
        self.assertEqual(rec["quota"]["x-codex-plan-type"], "prolite")
        self.assertEqual(rec["prompt"], self.PROMPT)
        self.assertIn("Image format", rec["final_prompt"])
        self.assertEqual(rec["out_sha256"], ci.sha256_file(self.out()))

    def test_json_output(self):
        p = self.gen("a.png", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        obj = json.loads(p.stdout)
        self.assertEqual((obj["width"], obj["height"]), (16, 9))
        self.assertEqual(obj["quota_pct"], 11)
        self.assertFalse(obj["cached"])
        self.assertEqual(obj["request_id"], "req-test-1")
        self.assertIsInstance(obj["warnings"], list)
        self.assertEqual(len(obj["id"]), 8)

    def test_embedded_chunk_roundtrip_in_output(self):
        self.assertEqual(self.gen().returncode, 0)
        meta = ci.read_embedded(self.out())
        self.assertEqual(meta["prompt"], self.PROMPT)
        self.assertEqual(meta["id"], self.history()[-1]["id"])
        self.assertEqual(meta["depth"], 0)
        raw = Path(self.out()).read_bytes()
        self.assertIn(b"Softwarecodex-image 3.0.0", raw.replace(b"\0", b""))
        self.assertIn(b"trainedAlgorithmicMedia", raw)

    def test_history_cmd(self):
        self.gen()
        p = self.run_cli("--history", "5")
        self.assertEqual(p.returncode, 0)
        self.assertIn("a.png", p.stdout)
        self.assertIn("A copper kettle", p.stdout)
        j = json.loads(self.run_cli("--history", "--json").stdout)
        self.assertEqual(len(j), 1)

    def test_aspect_drift_warning(self):
        p = self.gen("a.png", "-a", "1:1")
        self.assertIn("aspect drift: got 1.78, asked 1.00", p.stderr)
        j = json.loads(self.gen("b.png", "-a", "1:1", "--json", "--fresh").stdout)
        self.assertTrue(any("aspect drift" in w for w in j["warnings"]))

    def test_quiet_silences_stderr_but_json_keeps_warnings(self):
        p = self.run_cli("ok", "-o", self.out(), "--quiet", "--json")
        self.assertEqual(p.stderr, "")
        self.assertTrue(any("lint" in w for w in json.loads(p.stdout)["warnings"]))

    def test_heartbeat(self):
        p = self.gen("a.png", env={"CODEX_IMAGE_HEARTBEAT": "0.05"})
        # response is instant, so only check the quiet path is silent and the normal path ran
        self.assertEqual(p.returncode, 0)
        q = self.gen("b.png", "--quiet", env={"CODEX_IMAGE_HEARTBEAT": "0.01"})
        self.assertNotIn("rendering", q.stderr)


class TestExitCodes(CliCase):
    def check(self, mode, code, err):
        self.srv.mode = mode
        p = self.gen("a.png", "--json")
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        obj = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(obj["error"], err)
        self.assertTrue(obj["hint"])
        self.assertEqual(obj["exit_code"], code)
        return obj

    def test_auth(self):
        self.check("401", 3, "E_AUTH")

    def test_quota_429_has_reset(self):
        obj = self.check("429", 4, "E_QUOTA")
        self.assertIn("resets", obj["message"])

    def test_policy(self):
        self.check("policy", 6, "E_POLICY")

    def test_server_error(self):
        self.check("500", 1, "E_HTTP")

    def test_error_record_written(self):
        self.srv.mode = "429"
        self.gen()
        rec = self.history()[-1]
        self.assertEqual((rec["status"], rec["error"]), ("error", "E_QUOTA"))
        self.assertEqual(rec["quota"]["x-codex-primary-used-percent"], "11")

    def test_some_variants_failed_exit_2(self):
        self.srv.mode = "alt_policy"
        p = self.gen("v.png", "-n", "2")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(len(p.stdout.strip().splitlines()), 1)

    def test_all_failed_text_error(self):
        self.srv.mode = "401"
        p = self.gen()
        self.assertEqual(p.returncode, 3)
        self.assertIn("hint:", p.stderr)

    def test_bad_input_exit_1_json(self):
        p = self.run_cli("x", "-o", self.out(), "-n", "9", "--json")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)["error"], "E_BAD_INPUT")


class TestBudget(CliCase):
    def test_daily_cap_refuses_before_sending(self):
        self.assertEqual(self.gen("a.png", "--max-per-day", "1").returncode, 0)
        n = len(self.srv.requests)
        p = self.gen("b.png", "--max-per-day", "1", "--json", "--fresh")
        self.assertEqual(p.returncode, 5, p.stderr)
        self.assertEqual(json.loads(p.stdout)["error"], "E_BUDGET")
        self.assertEqual(len(self.srv.requests), n)

    def test_daily_cap_env_counts_n(self):
        p = self.gen("c.png", "-n", "3", env={"CODEX_IMAGE_DAILY_CAP": "2"})
        self.assertEqual(p.returncode, 5)
        self.assertEqual(self.srv.requests, [])

    def test_cached_hits_are_free(self):
        self.gen("a.png")
        p = self.gen("a.png", "--max-per-day", "1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("cached", p.stdout)

    def test_quota_ceiling(self):
        self.gen("a.png")  # records quota 11%
        p = self.gen("b.png", "--fresh", env={"CODEX_IMAGE_MAX_QUOTA_PCT": "10"})
        self.assertEqual(p.returncode, 5)
        self.assertIn("quota ceiling", p.stderr)
        self.assertEqual(self.gen("b.png", "--fresh", env={"CODEX_IMAGE_MAX_QUOTA_PCT": "50"}).returncode, 0)


class TestDedupe(CliCase):
    def test_rerun_same_command_is_free(self):
        self.gen("a.png")
        self.assertEqual(len(self.srv.requests), 1)
        p = self.gen("a.png")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("cached", p.stdout)
        self.assertEqual(len(self.srv.requests), 1)
        self.assertEqual(self.history()[-1]["status"], "cached")

    def test_cached_copy_to_new_path_and_json(self):
        self.gen("a.png")
        p = self.gen("b.png", "--json")
        obj = json.loads(p.stdout)
        self.assertTrue(obj["cached"])
        self.assertEqual(len(self.srv.requests), 1)
        # same pixels, but the copy is a new file with its own provenance id pointing back at the original
        a, b = ci.read_embedded(self.out("a.png")), ci.read_embedded(self.out("b.png"))
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(b["id"], obj["id"])
        self.assertEqual(b["cached_from"], a["id"])
        self.assertEqual(b["prompt"], a["prompt"])
        rec = self.history()[-1]
        self.assertEqual((rec["status"], rec["id"], rec["cached_from"]), ("cached", b["id"], a["id"]))
        self.assertEqual(rec["out_sha256"], ci.sha256_file(self.out("b.png")))
        self.assertEqual(self.run_cli("--why", self.out("b.png"), "--json").returncode, 0)
        self.assertEqual(len(self.srv.requests), 1)  # and the copy is itself a cache hit
        self.assertTrue(json.loads(self.gen("c.png", "--json").stdout)["cached"])

    def test_fresh_bypasses(self):
        self.gen("a.png")
        p = self.gen("a.png", "--fresh", "--force")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("cached", p.stdout)
        self.assertEqual(len(self.srv.requests), 2)

    def test_changed_file_is_not_a_hit(self):
        self.gen("a.png")
        Path(self.out("a.png")).write_bytes(make_png(4, 4))
        self.assertNotIn("cached", self.gen("b.png").stdout)

    def test_n_gt_1_never_cached(self):
        self.gen("a.png", "-n", "2")
        self.gen("a.png", "-n", "2", "--force")
        self.assertEqual(len(self.srv.requests), 4)


class TestAllowlist(CliCase):
    def test_foreign_host_refused(self):
        p = self.gen("a.png", env={"CODEX_IMAGE_BASE_URL": "https://evil.example.com/backend-api/codex"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("refusing to send your Codex login", p.stderr)

    def test_plain_http_foreign_refused(self):
        p = self.run_cli("--usage", env={"CODEX_IMAGE_BASE_URL": "http://chatgpt.com/x"})
        self.assertEqual(p.returncode, 1)

    def test_check_function(self):
        old = ci.BASE_URL
        try:
            ci.BASE_URL = "https://chatgpt.com/backend-api/codex"
            ci.check_endpoint()
            ci.BASE_URL = "http://localhost:9/x"
            ci.check_endpoint()
            ci.BASE_URL = "https://chatgpt.com.evil.io/x"
            with self.assertRaises(ci.CliError):
                ci.check_endpoint()
            os.environ["CODEX_IMAGE_ALLOW_ANY_HOST"] = "1"
            try:
                ci.check_endpoint()
            finally:
                del os.environ["CODEX_IMAGE_ALLOW_ANY_HOST"]
        finally:
            ci.BASE_URL = old


class TestLintAndDryRun(CliCase):
    def lint(self, prompt, ratio=None, transparent=False, key_given=False):
        return ci.lint_prompt(prompt, ratio, transparent, key_given)

    LONG = "A calm morning scene with a copper kettle on a wooden table beside a window, soft light, quiet mood"

    def codes(self, *a, **k):
        return [c for c, _ in self.lint(*a, **k)[0]]

    def test_filler(self):
        self.assertIn("filler", self.codes(self.LONG + ", 8k masterpiece"))
        self.assertNotIn("filler", self.codes(self.LONG))

    def test_shape_conflict(self):
        from fractions import Fraction
        self.assertIn("shape", self.codes(self.LONG + ", vertical portrait", Fraction(16, 9)))
        self.assertIn("shape", self.codes(self.LONG + ", wide landscape", Fraction(9, 16)))
        self.assertNotIn("shape", self.codes(self.LONG + ", vertical portrait", Fraction(9, 16)))

    def test_long_quote_and_short(self):
        self.assertIn("quote", self.codes(self.LONG + ' reading "one two three four five six seven eight nine"'))
        self.assertIn("short", self.codes("a red cup"))

    def test_transparent_background_wording(self):
        self.assertIn("transparent-bg", self.codes(self.LONG + " with a sunset sky background", transparent=True))

    def test_green_switches_key(self):
        lints, switch = self.lint(self.LONG + " with a green frog", transparent=True)
        self.assertTrue(switch)
        self.assertFalse(self.lint(self.LONG + " with a green frog", transparent=True, key_given=True)[1])
        self.assertFalse(self.lint(self.LONG + " with a green frog", transparent=False)[1])

    def test_ignore_env(self):
        os.environ["CODEX_IMAGE_LINT_IGNORE"] = "short,filler"
        try:
            self.assertEqual(self.codes("8k cup"), [])
        finally:
            del os.environ["CODEX_IMAGE_LINT_IGNORE"]

    def test_dry_run_no_network_no_token(self):
        (self.tmp / "codex/auth.json").unlink()
        p = self.run_cli("8k cup of a green leaf", "-a", "16:9", "--transparent", "--dry-run",
                         env={"CODEX_IMAGE_BASE_URL": "http://127.0.0.1:1"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Image format: 16:9", p.stdout)
        self.assertIn("#FF00FF", p.stdout)
        self.assertIn("codex-image: lint: filler words", p.stderr)
        self.assertIn("codex-image: lint: prompt is", p.stderr)
        self.assertEqual(self.srv.requests, [])

    def test_dry_run_json(self):
        p = self.run_cli("short", "--dry-run", "--json")
        obj = json.loads(p.stdout)
        self.assertEqual(obj["final_prompt"], "short")
        self.assertTrue(obj["warnings"])

    def test_dry_run_needs_prompt(self):
        self.assertEqual(self.run_cli("--dry-run").returncode, 1)  # usage errors exit 1, never the partial-failure 2

    def test_positional_usage_is_a_prompt(self):
        p = self.run_cli("usage", "--dry-run", "--quiet")
        self.assertEqual(p.stdout.strip(), "usage")


class TestPngChunk(unittest.TestCase):
    def test_roundtrip_and_valid_png(self):
        png = make_png(5, 3)
        meta = {"id": "abcd1234", "prompt": "héllo ✓", "depth": 2, "flags": {"aspect": "1:1"}}
        out = ci.embed_png_bytes(png, meta)
        self.assertEqual(ci.png_size(out), (5, 3))
        types = [t for t, _ in ci.png_chunks(out)]
        self.assertEqual(types[-1], b"IEND")
        self.assertEqual(types.count(b"iTXt"), 1)
        self.assertEqual(types.count(b"tEXt"), 2)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "x.png")
            f.write_bytes(out)
            self.assertEqual(ci.read_embedded(f), meta)
            # embedding twice replaces, not duplicates
            ci.embed_png(f, dict(meta, depth=3))
            self.assertEqual(ci.read_embedded(f)["depth"], 3)
            self.assertEqual([t for t, _ in ci.png_chunks(f.read_bytes())].count(b"iTXt"), 1)

    def test_crc_is_valid(self):
        import binascii
        import struct
        out = ci.embed_png_bytes(make_png(2, 2), {"id": "x"})
        pos = 8
        while pos < len(out):
            length, t = struct.unpack(">I4s", out[pos:pos + 8])
            data = out[pos + 8:pos + 8 + length]
            crc = struct.unpack(">I", out[pos + 8 + length:pos + 12 + length])[0]
            self.assertEqual(crc, binascii.crc32(t + data) & 0xFFFFFFFF)
            pos += 12 + length

    def test_non_png_untouched(self):
        self.assertEqual(ci.embed_png_bytes(b"GIF89a", {"id": "x"}), b"GIF89a")


class TestWhyRerun(CliCase):
    def test_why_embedded(self):
        self.gen("a.png", "-a", "16:9")
        p = self.run_cli("--why", self.out("a.png"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(self.PROMPT, p.stdout)
        self.assertIn("req-test-1", p.stdout)
        j = json.loads(self.run_cli("--why", self.out("a.png"), "--json").stdout)
        self.assertEqual(j["flags"]["aspect"], "16:9")
        self.assertEqual(j["depth"], 0)
        self.assertIn("Image format", j["final_prompt"])

    def test_why_falls_back_to_history_by_sha(self):
        self.gen("a.png")
        shutil.copy(self.out("a.png"), self.out("plain.png"))
        # strip the chunk by re-encoding the raw pixels into a bare PNG with the same sha-less content
        Path(self.out("bare.png")).write_bytes(make_png(16, 9))
        self.assertNotEqual(self.run_cli("--why", self.out("bare.png")).returncode, 0)
        rec = self.history()[-1]
        # a file whose sha is in history but with no chunk: fake it by rewriting the record's sha
        bare_sha = ci.sha256_file(self.out("bare.png"))
        hist = self.cache / "codex-image/history.jsonl"
        rec["out_sha256"] = bare_sha
        hist.write_text(json.dumps(rec) + "\n", encoding="utf-8")
        j = json.loads(self.run_cli("--why", self.out("bare.png"), "--json").stdout)
        self.assertEqual(j["source"], "history")
        self.assertEqual(j["prompt"], self.PROMPT)

    def test_why_unknown_file_errors(self):
        Path(self.out("z.png")).write_bytes(make_png(3, 3))
        p = self.run_cli("--why", self.out("z.png"), "--json")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)["error"], "E_BAD_INPUT")

    def test_rerun_appends_and_names_next_free(self):
        self.gen("a.png", "-a", "16:9")
        p = self.run_cli("--rerun", self.out("a.png"), "--append", "Make the kettle blue.")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(Path(self.out("a-v2.png")).exists())
        sent = self.srv.requests[-1][1]["prompt"]
        self.assertIn(self.PROMPT, sent)
        self.assertTrue(sent.rstrip().endswith("Make the kettle blue.") or "Make the kettle blue." in sent)
        self.assertIn("Image format: 16:9", sent)
        p = self.run_cli("--rerun", self.out("a.png"))
        self.assertTrue(Path(self.out("a-v3.png")).exists())
        self.assertEqual(len(self.srv.requests), 3)  # rerun is always a fresh sample

    def test_rerun_explicit_output(self):
        self.gen("a.png")
        self.assertEqual(self.run_cli("--rerun", self.out("a.png"), "-o", self.out("other.png")).returncode, 0)
        self.assertTrue(Path(self.out("other.png")).exists())

    def test_edit_chain_parent_depth_and_drift_warning(self):
        self.gen("g0.png")
        names = ["g0.png"]
        last = None
        for i in range(1, 4):
            p = self.run_cli("edit the kettle to be blue, keep everything else the same as the source image", "-o",
                             self.out(f"g{i}.png"), "-i", self.out(names[-1]), "--json")
            self.assertEqual(p.returncode, 0, p.stderr)
            last = json.loads(p.stdout)
            names.append(f"g{i}.png")
            rec = self.history()[-1]
            self.assertEqual(rec["depth"], i)
            self.assertEqual(rec["parent"], ci.sha256_file(self.out(f"g{i - 1}.png")))
        self.assertTrue(any("edit drift: 3rd edit of an edit" in w for w in last["warnings"]))
        why = json.loads(self.run_cli("--why", self.out("g3.png"), "--json").stdout)
        self.assertEqual(len(why["chain"]), 3)
        self.assertEqual(self.srv.requests[-1][0], "/images/edits")


class TestUsageDoctor(CliCase):
    def test_usage_live(self):
        self.gen("a.png")
        self.gen("a.png")  # cached hit
        p = self.run_cli("--usage")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("prolite", p.stdout)
        self.assertIn("11% used of a 7d window", p.stdout)
        self.assertIn("all time 1", p.stdout)
        self.assertIn("cached hits: 1", p.stdout)
        self.assertIn("API-equivalent: $0.21 (estimate, 1 × $0.211)", p.stdout)
        j = json.loads(self.run_cli("--usage", "--json").stdout)
        self.assertTrue(j["live"])
        self.assertEqual(j["quota"]["primary"]["window_minutes"], 10080)
        self.assertEqual(j["ledger"]["all_time"], 1)
        self.assertEqual(len(j["ledger"]["daily_14"]), 14)

    def test_usage_price_override(self):
        self.gen("a.png")
        p = self.run_cli("--usage", env={"CODEX_IMAGE_API_PRICE": "0.5"})
        self.assertIn("$0.50 (estimate, 1 × $0.5)", p.stdout)

    def test_usage_offline(self):
        self.gen("a.png")
        p = self.run_cli("--usage", env={"CODEX_IMAGE_BASE_URL": "http://127.0.0.1:1"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("local ledger only", p.stdout)
        self.assertIn("last known: 11%", p.stdout)
        j = json.loads(self.run_cli("--usage", "--json", env={"CODEX_IMAGE_BASE_URL": "http://127.0.0.1:1"}).stdout)
        self.assertFalse(j["live"])
        self.assertTrue(j["offline_reason"])

    def test_usage_without_login(self):
        (self.tmp / "codex/auth.json").unlink()
        p = self.run_cli("--usage")
        self.assertEqual(p.returncode, 0)
        self.assertIn("not logged in", p.stdout)

    def test_sparkline(self):
        self.assertEqual(ci.sparkline([0, 0]), "▁▁")
        s = ci.sparkline([0, 1, 7])
        self.assertEqual((s[0], s[-1]), ("▁", "█"))

    def test_doctor_json_and_skills(self):
        for d, v in ((".claude/skills", "3.0.0"), (".cursor/skills", "2.1.0")):
            sk = self.tmp / d / "codex-image"
            sk.mkdir(parents=True)
            body = f'---\nname: codex-image\nmetadata:\n  version: "{v}"\n---\nbody\n'
            (sk / "SKILL.md").write_text(body)
        p = self.run_cli("--doctor", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        j = json.loads(p.stdout)
        self.assertTrue(j["ready"])
        names = {c["name"] for c in j["checks"]}
        self.assertTrue({"login", "ImageMagick", "tesseract", "endpoint", "quota", "skill"} <= names)
        skills = [c for c in j["checks"] if c["name"] == "skill"]
        self.assertEqual(sorted(c["status"] for c in skills), ["ok", "warn"])
        text = self.run_cli("--doctor").stdout
        self.assertIn("quota: Codex usage window: plan prolite, 11% of 7d used", text)
        self.assertTrue(text.strip().endswith("ready"))

    def test_doctor_not_ready_without_login(self):
        (self.tmp / "codex/auth.json").unlink()
        self.assertEqual(self.run_cli("--doctor").returncode, 3)

    def test_skill_version_parsing(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "SKILL.md")
            f.write_text("---\nname: x\nmetadata: {version: '1.2.3'}\n---\n")
            self.assertEqual(ci.skill_version(f), "1.2.3")
            f.write_text("---\nname: x\n---\nversion: 9\n")
            self.assertIsNone(ci.skill_version(f))


@unittest.skipUnless(shutil.which("magick") or shutil.which("convert"), "ImageMagick not installed")
class TestMagick(CliCase):
    def test_exact_size_keeps_chunk_and_jpg_comment(self):
        p = self.gen("s.png", "-s", "320x180")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("320x180", p.stdout)
        self.assertEqual(ci.read_embedded(self.out("s.png"))["prompt"], self.PROMPT)
        p = self.gen("s.jpg", "-s", "320x180")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("preview=", p.stdout)
        meta = ci.read_embedded(self.out("s.jpg"))
        self.assertTrue(meta and meta["prompt"] == self.PROMPT)

    def test_rerun_replays_transparent_key(self):
        # --transparent needs ImageMagick (or the chroma script) to key the background out, so it lives here
        self.assertEqual(self.gen("t.png", "-a", "16:9", "--transparent").returncode, 0)
        p = self.run_cli("--rerun", self.out("t.png"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("#00FF00", self.srv.requests[-1][1]["prompt"])



class TestCacheKey(unittest.TestCase):
    def test_input_order_matters(self):
        a = ci.make_cache_key("p", ["aaa", "bbb"], None, None, False, "#00ff00")
        b = ci.make_cache_key("p", ["bbb", "aaa"], None, None, False, "#00ff00")
        self.assertNotEqual(a, b)
        self.assertEqual(a, ci.make_cache_key("p", ["aaa", "bbb"], None, None, False, "#00ff00"))


class TestRetryPolicy(CliCase):
    """A generation POST may be billed once it reached the server: retries are rare and explicit."""

    def test_503_then_ok_retries_once_and_says_so(self):
        self.srv.mode = "flaky503"
        p = self.gen()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.srv.requests), 2)
        self.assertIn("codex-image: retrying once (HTTP 503)", p.stderr)

    def test_503_always_stops_after_one_retry(self):
        self.srv.mode = "503"
        p = self.gen("a.png", "--json")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(len(self.srv.requests), 2)
        self.assertEqual(json.loads(p.stdout)["error"], "E_HTTP")

    def test_500_retried_once(self):
        self.srv.mode = "500"
        self.assertEqual(self.gen().returncode, 1)
        self.assertEqual(len(self.srv.requests), 2)

    def test_502_never_retried(self):
        self.srv.mode = "502"
        p = self.gen("a.png", "--json")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(len(self.srv.requests), 1)
        self.assertNotIn("retrying", p.stderr)

    def test_connection_reset_after_send_not_retried(self):
        self.srv.mode = "reset"
        p = self.gen("a.png", "--json")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(len(self.srv.requests), 1)
        obj = json.loads(p.stdout)
        self.assertEqual(obj["error"], "E_NETWORK")
        self.assertIn("--usage", obj["hint"])

    def _api(self, exc):
        calls = []

        def fake_open(req, timeout):
            calls.append(1)
            raise exc
        with mock.patch.object(ci, "_open", fake_open), mock.patch.object(ci, "access_token", lambda **k: fake_jwt()), \
                mock.patch.object(ci, "check_endpoint"), mock.patch.object(ci, "nap"), \
                mock.patch.object(ci, "QUIET", True):
            with self.assertRaises(ci.CliError) as cm:
                ci.call_api("p", "1024x1024", [], 5)
        return len(calls), cm.exception

    def test_refused_and_dns_failures_retry_once(self):
        import socket
        import urllib.error
        for reason in (ConnectionRefusedError(111, "refused"), socket.gaierror(-2, "unknown name")):
            n, err = self._api(urllib.error.URLError(reason))
            self.assertEqual((n, err.err), (2, "E_NETWORK"), reason)

    def test_reset_and_broken_pipe_not_retried(self):
        import urllib.error
        for exc in (ConnectionResetError(), urllib.error.URLError(BrokenPipeError()), OSError("read error")):
            n, err = self._api(exc)
            self.assertEqual((n, err.err), (1, "E_NETWORK"), exc)


class TestRedirects(CliCase):
    def test_redirect_is_refused_and_token_not_forwarded(self):
        other = MockServer().start()
        self.addCleanup(other.stop)
        self.srv.mode, self.srv.redirect_to = "redirect", other.url + "/images/generations"
        p = self.gen("a.png", "--json")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("redirect", json.loads(p.stdout)["message"])
        self.assertEqual(other.requests, [])
        self.assertEqual(other.auth_headers, [])
        self.srv.redirect_to = "http://127.0.0.1:9/elsewhere"


class FakeResp(io.BytesIO):
    pass


class TestAuthRefresh(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ci-auth-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.auth = self.tmp / "auth.json"
        self.old = fake_jwt()
        self.write({"auth_mode": "chatgpt", "tokens": {"access_token": self.old, "refresh_token": "rt-1"}})
        patcher = mock.patch.object(ci, "AUTH_FILE", self.auth)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, obj):
        self.auth.write_text(json.dumps(obj), encoding="utf-8")

    def new_token(self):
        return fake_jwt() + "x"

    def test_401_with_still_valid_token_refreshes_over_the_network(self):
        new = self.new_token()
        seen = []
        replaced = []
        real_replace = os.replace

        def fake_open(req, timeout):
            seen.append(req.full_url)
            return FakeResp(json.dumps({"access_token": new, "refresh_token": "rt-2"}).encode())

        def spy_replace(src, dst):
            replaced.append(os.stat(src).st_mode & 0o777)  # permissions of the temp file before it goes live
            return real_replace(src, dst)
        with mock.patch.object(ci, "_open", fake_open), mock.patch.object(ci.os, "replace", spy_replace):
            tok = ci.refresh_tokens(failed_token=self.old)
        self.assertEqual(tok, new)
        self.assertEqual(len(seen), 1)
        data = json.loads(self.auth.read_text(encoding="utf-8"))
        self.assertEqual((data["tokens"]["access_token"], data["tokens"]["refresh_token"]), (new, "rt-2"))
        if os.name != "nt":
            self.assertEqual(replaced, [0o600])
            self.assertEqual(self.auth.stat().st_mode & 0o077, 0)

    def test_other_process_already_refreshed_short_circuits(self):
        other = self.new_token()
        self.write({"tokens": {"access_token": other, "refresh_token": "rt-1"}})

        def boom(req, timeout):
            raise AssertionError("no network expected")
        with mock.patch.object(ci, "_open", boom):
            self.assertEqual(ci.refresh_tokens(failed_token=self.old), other)

    def test_network_error_maps_to_e_network(self):
        import urllib.error

        def fail(req, timeout):
            raise urllib.error.URLError(ConnectionRefusedError())
        with mock.patch.object(ci, "_open", fail):
            with self.assertRaises(ci.CliError) as cm:
                ci.refresh_tokens(failed_token=self.old)
        self.assertEqual(cm.exception.err, "E_NETWORK")

    def test_timeout_maps_to_e_network(self):
        import socket

        def fail(req, timeout):
            raise socket.timeout("slow")
        with mock.patch.object(ci, "_open", fail):
            with self.assertRaises(ci.CliError) as cm:
                ci.refresh_tokens(failed_token=self.old)
        self.assertEqual(cm.exception.err, "E_NETWORK")

    def test_response_without_access_token_is_auth_error(self):
        with mock.patch.object(ci, "_open", lambda req, timeout: FakeResp(b'{"error": "invalid_grant"}')):
            with self.assertRaises(ci.CliError) as cm:
                ci.refresh_tokens(failed_token=self.old)
        self.assertEqual((cm.exception.err, cm.exception.exit_code), ("E_AUTH", 3))
        self.assertEqual(json.loads(self.auth.read_text(encoding="utf-8"))["tokens"]["access_token"], self.old)

    def test_unicode_auth_file_roundtrip(self):
        self.write({"auth_mode": "chatgpt", "note": "caf\u00e9", "tokens": {"access_token": self.old, "refresh_token": "r"}})
        new = self.new_token()
        with mock.patch.object(ci, "_open", lambda req, timeout: FakeResp(json.dumps({"access_token": new}).encode())):
            ci.refresh_tokens(failed_token=self.old)
        self.assertEqual(json.loads(self.auth.read_text(encoding="utf-8"))["note"], "caf\u00e9")


class TestNoQuotaLost(CliCase):
    """Tools are checked before sending; a late post-processing failure keeps the paid-for image."""

    def empty_path(self, with_fake_magick=False):
        d = self.tmp / "bin"
        d.mkdir(exist_ok=True)
        if with_fake_magick:
            m = d / "magick"
            m.write_text("#!/bin/sh\nexit 1\n")
            m.chmod(0o755)
        return {"PATH": str(d)}

    @unittest.skipIf(os.name == "nt", "posix shell shim")
    def test_missing_magick_refused_before_sending(self):
        env = self.empty_path()
        for extra in (("-s", "32x18"), ("--transparent",), ("--preset", "og")):
            p = self.gen("m.png", *extra, "--json", env=env)
            self.assertEqual(p.returncode, 1, (extra, p.stdout, p.stderr))
            self.assertEqual(json.loads(p.stdout)["error"], "E_BAD_INPUT")
            self.assertIn("ImageMagick", json.loads(p.stdout)["message"])
        p = self.gen("m.jpg", "--json", env=env)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.srv.requests, [])  # nothing was sent, no quota spent

    @unittest.skipIf(os.name == "nt", "posix shell shim")
    def test_plain_png_still_works_without_magick(self):
        p = self.gen("plain.png", "-a", "16:9", env=self.empty_path())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.srv.requests), 1)

    @unittest.skipIf(os.name == "nt", "posix shell shim")
    def test_postprocess_failure_saves_raw_png_and_records_it(self):
        p = self.gen("late.png", "-s", "32x18", "--json", env=self.empty_path(with_fake_magick=True))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(len(self.srv.requests), 1)  # the API call happened (quota spent)
        obj = json.loads(p.stdout.strip().splitlines()[-1])
        raw = Path(obj["raw_saved"])
        self.assertTrue(raw.is_file())
        self.assertEqual(raw.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(raw.parent, self.cache / "codex-image" / "raw")
        self.assertIn(str(raw), obj["hint"])
        rec = self.history()[-1]
        self.assertEqual((rec["status"], rec["raw_saved"]), ("error", str(raw)))
        self.assertEqual(rec["quota"]["x-codex-primary-used-percent"], "11")

    @unittest.skipIf(os.name == "nt", "posix shell shim")
    def test_postprocess_failure_text_mode_prints_path(self):
        p = self.gen("late.png", "-s", "32x18", env=self.empty_path(with_fake_magick=True))
        self.assertEqual(p.returncode, 1)
        self.assertIn("raw image saved:", p.stderr)

    def test_windows_ignores_system32_convert(self):
        def which(name):
            return "C:/Windows/System32/convert.exe" if name == "convert" else None
        with mock.patch.object(ci, "IS_WINDOWS", True), mock.patch.object(ci.shutil, "which", which):
            self.assertIsNone(ci.find_magick())
            self.assertFalse(ci.have_magick())
        with mock.patch.object(ci, "IS_WINDOWS", False), mock.patch.object(ci.shutil, "which", which):
            self.assertTrue(ci.find_magick())


class TestUsageErrors(CliCase):
    def test_usage_errors_exit_1_with_e_bad_input(self):
        for args in (["--bogus-flag"], ["x", "-o", "y.png", "-n", "abc"], ["--gravity", "up", "x", "-o", "y.png"]):
            p = self.run_cli(*args)
            self.assertEqual(p.returncode, 1, (args, p.stderr))
            self.assertIn("codex-image:", p.stderr)

    def test_usage_error_as_json(self):
        p = self.run_cli("x", "-o", "y.png", "-n", "abc", "--json")
        self.assertEqual(p.returncode, 1)
        obj = json.loads(p.stdout)
        self.assertEqual((obj["error"], obj["exit_code"]), ("E_BAD_INPUT", 1))

    def test_help_and_version_still_exit_0(self):
        self.assertEqual(self.run_cli("--version").returncode, 0)
        self.assertEqual(self.run_cli("--help").returncode, 0)


class TestRerunInputs(CliCase):
    def edit(self):
        src = Path(self.out("src.png"))
        src.write_bytes(make_png(8, 8))
        p = self.run_cli("edit the kettle to be blue, keep everything else the same as the source image",
                         "-o", self.out("e.png"), "-i", str(src), "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        return src

    def test_rerun_refuses_when_inputs_are_gone(self):
        src = self.edit()
        src.unlink()
        n = len(self.srv.requests)
        p = self.run_cli("--rerun", self.out("e.png"), "--json")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        obj = json.loads(p.stdout)
        self.assertEqual(obj["error"], "E_BAD_INPUT")
        self.assertIn("-i", obj["hint"])
        self.assertEqual(len(self.srv.requests), n)  # no silent text-only generation

    def test_rerun_with_explicit_input_works(self):
        src = self.edit()
        src.unlink()
        new = Path(self.out("new.png"))
        new.write_bytes(make_png(8, 8, (1, 2, 3)))
        p = self.run_cli("--rerun", self.out("e.png"), "-i", str(new))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("images", self.srv.requests[-1][0])
        self.assertEqual(self.srv.requests[-1][0], "/images/edits")

    def test_rerun_with_inputs_present_still_works(self):
        self.edit()
        p = self.run_cli("--rerun", self.out("e.png"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.srv.requests[-1][0], "/images/edits")


class TestProvenanceHelpers(unittest.TestCase):
    def png_with_chunk(self, payload):
        raw = make_png(2, 2)
        i = raw.index(b"IEND") - 4
        return raw[:i] + ci.make_chunk(b"iTXt", payload) + raw[i:]

    def test_malformed_embedded_chunk_means_no_record(self):
        with tempfile.TemporaryDirectory() as d:
            for i, payload in enumerate((b"codex-image\0", b"codex-image\0\x01\x00\0\0garbage-not-zlib",
                                         b"codex-image\0\0\0\0\0not json", b"codex-image\0\0\0\0\0[1,2]",
                                         b"codex-image\0\0\0\0\0\xff\xfe")):
                f = Path(d, f"{i}.png")
                f.write_bytes(self.png_with_chunk(payload))
                self.assertIsNone(ci.read_embedded(f), payload)
            f = Path(d, "trunc.png")
            f.write_bytes(make_png(2, 2)[:30])
            self.assertIsNone(ci.read_embedded(f))

    def test_url_inputs_lose_query_userinfo_and_fragment(self):
        self.assertEqual(ci.strip_url_secrets("https://u:pw@cdn.example.com:8443/a/b.png?X-Amz-Signature=sekret#f"),
                         "https://cdn.example.com:8443/a/b.png")
        self.assertEqual(ci.short_spec("https://x.io/i.png?token=abc"), "https://x.io/i.png")
        self.assertEqual(ci.strip_url_secrets("/some/path.png?x=1"), "/some/path.png?x=1")  # not a URL
        self.assertNotIn("sekret", ci.short_spec("https://x.io/i.png?sig=sekret"))


if __name__ == "__main__":
    unittest.main()
