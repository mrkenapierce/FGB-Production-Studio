#!/usr/bin/env python3
"""Offline regression checks for the EPIC transport recovery candidate."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
RUN = ROOT / "ops/epic-cnt-switcher/run-cnt.sh"
WATCH = ROOT / "ops/cnt-phase2/capture-watchdog.py"
spec = importlib.util.spec_from_file_location("watchdog", WATCH)
wd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wd)


class TransportRecoveryTests(unittest.TestCase):
    def test_bash_syntax(self):
        subprocess.run(["bash", "-n", str(RUN)], check=True)

    def test_backoff_and_secret_free_error_telemetry(self):
        source = RUN.read_text()
        helper = source[source.index("record_ffmpeg_event() {"):source.index("start_ffmpeg() {")]
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, CNT_WATCHDOG_DIR=tmp)
            # Extract only pure recovery helpers: no encoder, browser, or network.
            script = 'set -eu\nFFMPEG_FAILURES=0\nFFMPEG_PID=42\nlog() { :; }\n' + helper + '\n'
            script += 'for n in 1 2 3 4 5 6 7; do schedule_ffmpeg_retry exited 1; done\n'
            script += 'test -z "$FFMPEG_PID"\n'
            script += 'printf "%s\\n" "rtmps://example.invalid/live/SECRET123 Broken pipe" "No space left on device" "Broken pipe" | ffmpeg_error_categories\n'
            subprocess.run(["bash", "-c", script], env=env, check=True)
            events = [json.loads(line) for line in (Path(tmp)/"ffmpeg-events.jsonl").read_text().splitlines()]
            self.assertEqual([e["retry_seconds"] for e in events], [2,4,8,16,32,60,60])
            self.assertTrue(all(e["exit_code"] == 1 for e in events))
            error_log = (Path(tmp)/"ffmpeg-errors.jsonl").read_text()
            self.assertNotIn("SECRET123", error_log)
            self.assertNotIn("rtmps://", error_log)
            self.assertEqual([json.loads(l)["category"] for l in error_log.splitlines()], ["network_io", "disk_full"])

    def test_ambiguous_probe_error_not_crash(self):
        c = wd.cfg_for("cnt", {})
        page = {"type":"page", "url":"https://example.invalid"+c["path"],
                "webSocketDebuggerUrl":"ws://127.0.0.1:9223/devtools/page/1"}
        def get(url, timeout):
            return [page] if url.endswith("/json/list") else {}
        def evaluate(*args):
            raise RuntimeError("page exception")
        self.assertEqual(wd.probe(c, get=get, evaluate=evaluate)[0], "renderer_unresponsive")
        def crashed(*args):
            raise RuntimeError("crashed")
        self.assertEqual(wd.probe(c, get=get, evaluate=crashed)[0], "renderer_crashed")

    def test_origin_outage_holds_ambiguous_failure(self):
        c = wd.cfg_for("cnt", {})
        st = {"chrome_started": 1}
        for n in range(c["fail_threshold"]):
            action, why = wd.decide(st, "renderer_unresponsive", 1000+n, c, origin_ok=lambda: False)
        self.assertEqual((action, why), ("hold", "origin_unreachable"))
        self.assertEqual(st["restarts"], [])
        action, why = wd.decide(st, "renderer_unresponsive", 1100, c, origin_ok=lambda: True)
        self.assertEqual((action, why), ("restart", "renderer_unresponsive"))

    def test_browser_policy_existing_cap(self):
        c = wd.cfg_for("cnt", {})
        st = {"chrome_started": 1, "restarts": list(range(100,100+c["max_per_hour"])), "fails": c["fail_threshold"], "level": 0}
        action, why = wd.decide(st, "renderer_crashed", 1000, c)
        self.assertEqual(action, "hold")
        self.assertTrue(why.startswith("hourly_cap"))


if __name__ == "__main__":
    unittest.main()
