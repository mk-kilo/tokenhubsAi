"""Offline tests for the Firecrawl pricing-page monitor."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
EXAMPLE = HERE.parent
if str(EXAMPLE) not in sys.path:
    sys.path.insert(0, str(EXAMPLE))

import monitor


OPENAI = {
    "id": "openai",
    "provider": "OpenAI",
    "url": "https://platform.openai.com/docs/pricing",
}


class TestNormalizeAndSnapshots(unittest.TestCase):
    def test_normalize_unifies_newlines_and_blank_runs(self):
        raw = "Title  \r\n\r\n\r\nPrice $2.00\r\n\r\n"
        self.assertEqual(monitor.normalize_markdown(raw), "Title\n\nPrice $2.00\n")

    def test_save_and_load_snapshot_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = Path(tmp)
            snapshot = monitor.build_snapshot(
                OPENAI,
                "Input $2.50\n\nOutput $10.00\n",
                fetched_at="2027-01-01T00:00:00Z",
            )
            path = monitor.save_snapshot(snap_dir, snapshot)
            self.assertTrue(path.is_file())
            loaded = monitor.load_snapshot(snap_dir, "openai")
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["id"], "openai")
            self.assertEqual(loaded["url"], OPENAI["url"])
            self.assertEqual(loaded["markdown"], "Input $2.50\n\nOutput $10.00\n")
            self.assertEqual(loaded["sha256"], snapshot["sha256"])
            self.assertEqual(loaded["fetched_at"], "2027-01-01T00:00:00Z")

    def test_load_missing_snapshot_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(monitor.load_snapshot(Path(tmp), "openai"))


class TestChangeDetection(unittest.TestCase):
    def test_identical_markdown_is_unchanged(self):
        text = monitor.normalize_markdown("gpt-sample $2.00 / 1M\n")
        diff = monitor.diff_markdown(text, text)
        self.assertFalse(diff["changed"])
        self.assertEqual(diff["added"], 0)
        self.assertEqual(diff["removed"], 0)
        self.assertEqual(diff["unified_diff"], "")

    def test_price_line_change_is_reported(self):
        previous = monitor.normalize_markdown("| gpt-sample-pro | $2.50 | $10.00 |\n")
        current = monitor.normalize_markdown("| gpt-sample-pro | $2.00 | $8.00 |\n")
        diff = monitor.diff_markdown(previous, current)
        self.assertTrue(diff["changed"])
        self.assertGreaterEqual(diff["added"], 1)
        self.assertGreaterEqual(diff["removed"], 1)
        self.assertTrue(diff["price_lines_added"])
        self.assertTrue(diff["price_lines_removed"])
        self.assertIn("$2.00", diff["unified_diff"])
        self.assertIn("$2.50", diff["unified_diff"])

    def test_compare_page_marks_baseline_then_changed(self):
        first = monitor.compare_page(OPENAI, "hello $2.00\n", None, fetched_at="t1")
        self.assertEqual(first["status"], "baseline")
        second = monitor.compare_page(
            OPENAI, "hello $2.50\n", first["snapshot"], fetched_at="t2"
        )
        self.assertEqual(second["status"], "changed")
        third = monitor.compare_page(
            OPENAI, "hello $2.50\n", second["snapshot"], fetched_at="t3"
        )
        self.assertEqual(third["status"], "unchanged")


class TestMockedFirecrawl(unittest.TestCase):
    def test_scrape_page_posts_v1_and_reads_markdown(self):
        calls = []

        def fake_post(url, headers, payload, timeout):
            calls.append((url, dict(headers), dict(payload), timeout))
            return 200, {"success": True, "data": {"markdown": "# Pricing\n\n$2.00\n"}}

        markdown = monitor.scrape_page(
            OPENAI["url"],
            "fc-test-key",
            http_post_fn=fake_post,
        )
        self.assertEqual(markdown, "# Pricing\n\n$2.00\n")
        self.assertEqual(len(calls), 1)
        url, headers, payload, _timeout = calls[0]
        self.assertEqual(url, "https://api.firecrawl.dev/v1/scrape")
        self.assertEqual(headers["Authorization"], "Bearer fc-test-key")
        self.assertEqual(payload["url"], OPENAI["url"])
        self.assertEqual(payload["formats"], ["markdown"])

    def test_scrape_page_falls_back_to_v2_when_v1_is_gone(self):
        calls = []

        def fake_post(url, headers, payload, timeout):
            calls.append(url)
            if url.endswith("/v1/scrape"):
                return 404, {"error": "not found"}
            return 200, {"success": True, "data": {"markdown": "v2 markdown $1.25\n"}}

        markdown = monitor.scrape_page(
            OPENAI["url"], "fc-test-key", http_post_fn=fake_post
        )
        self.assertEqual(markdown, "v2 markdown $1.25\n")
        self.assertEqual(
            calls,
            [
                "https://api.firecrawl.dev/v1/scrape",
                "https://api.firecrawl.dev/v2/scrape",
            ],
        )

    def test_scrape_page_raises_on_http_error(self):
        def fake_post(url, headers, payload, timeout):
            return 401, {"success": False, "error": "Unauthorized"}

        with self.assertRaises(monitor.FirecrawlError) as ctx:
            monitor.scrape_page(OPENAI["url"], "bad", http_post_fn=fake_post)
        self.assertIn("401", str(ctx.exception))

    def test_live_run_saves_snapshots_from_mocked_api(self):
        def fake_post(url, headers, payload, timeout):
            page_url = payload["url"]
            return 200, {
                "success": True,
                "data": {"markdown": f"# {page_url}\n\nInput $2.00 / 1M tokens\n"},
            }

        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = Path(tmp)
            report = monitor.run_monitor(
                pages=[OPENAI],
                snapshot_dir=snap_dir,
                mode="live",
                api_key="fc-test-key",
                http_post_fn=fake_post,
                fetched_at="2027-01-01T00:00:00Z",
            )
            self.assertEqual(report["pages"][0]["status"], "baseline")
            loaded = monitor.load_snapshot(snap_dir, "openai")
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertIn("Input $2.00 / 1M tokens", loaded["markdown"])

            def fake_post_changed(url, headers, payload, timeout):
                return 200, {
                    "success": True,
                    "data": {"markdown": "# changed\n\nInput $2.50 / 1M tokens\n"},
                }

            report2 = monitor.run_monitor(
                pages=[OPENAI],
                snapshot_dir=snap_dir,
                mode="live",
                api_key="fc-test-key",
                http_post_fn=fake_post_changed,
                fetched_at="2027-01-02T00:00:00Z",
            )
            self.assertEqual(report2["pages"][0]["status"], "changed")
            self.assertTrue(report2["changed"])
            updated = monitor.load_snapshot(snap_dir, "openai")
            assert updated is not None
            self.assertIn("$2.50", updated["markdown"])


class TestCliOffline(unittest.TestCase):
    def _run(self, argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=False):
            with redirect_stdout(out), redirect_stderr(err):
                code = monitor.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_sample_mode_needs_no_api_key(self):
        env = {"FIRECRAWL_API_KEY": ""}
        code, out, err = self._run(["--sample"], env=env)
        self.assertEqual(code, 0, err)
        self.assertIn("mode: sample", out)
        self.assertIn("openai (OpenAI): changed", out)
        self.assertIn("anthropic (Anthropic): unchanged", out)
        self.assertIn("gemini (Google Gemini): changed", out)
        self.assertIn("$2.50", out)
        self.assertIn("$2.00", out)

    def test_sample_json_output(self):
        code, out, err = self._run(["--sample", "--json", "--providers", "openai"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["mode"], "sample")
        self.assertEqual(len(payload["pages"]), 1)
        page = payload["pages"][0]
        self.assertEqual(page["id"], "openai")
        self.assertEqual(page["status"], "changed")
        self.assertTrue(page["changed"])
        self.assertIn("unified_diff", page)
        self.assertNotIn("snapshot", page)

    def test_dry_run_needs_no_api_key(self):
        code, out, err = self._run(["--dry-run", "--providers", "anthropic"])
        self.assertEqual(code, 0, err)
        self.assertIn("mode: dry-run", out)
        self.assertIn("unchanged", out)

    def test_live_mode_without_key_exits_nonzero(self):
        code, _out, err = self._run(
            ["--providers", "openai"], env={"FIRECRAWL_API_KEY": ""}
        )
        self.assertEqual(code, 1)
        self.assertIn("FIRECRAWL_API_KEY", err)
        self.assertIn("https://firecrawl.link/mPFqdkA", err)

    def test_live_cli_uses_mocked_http_and_writes_snapshot(self):
        def fake_post(url, headers, payload, timeout):
            self.assertEqual(url, monitor.DEFAULT_SCRAPE_URL)
            return 200, {"success": True, "data": {"markdown": "Input $2.00\n"}}

        with tempfile.TemporaryDirectory() as tmp:
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"FIRECRAWL_API_KEY": "fc-test-key"}):
                with redirect_stdout(out), redirect_stderr(err):
                    code = monitor.main(
                        ["--providers", "openai", "--snapshot-dir", tmp, "--json"],
                        http_post_fn=fake_post,
                    )
            self.assertEqual(code, 0, err.getvalue())
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["pages"][0]["status"], "baseline")
            self.assertTrue((Path(tmp) / "openai.json").is_file())

    def test_fail_on_change_exit_code(self):
        code, _out, err = self._run(["--sample", "--fail-on-change"])
        self.assertEqual(code, 2, err)


if __name__ == "__main__":
    unittest.main()
