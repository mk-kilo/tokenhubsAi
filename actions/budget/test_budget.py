"""Exercise the exact isolated Python entry point with runner command files."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE if (HERE / "src").is_dir() else HERE.parents[1]
sys.path.insert(0, str(ROOT / "src"))
import tokenhubs  # noqa: E402

DEFAULTS = dict(TH_MODEL="claude-sonnet-5-5", TH_INPUT="8000", TH_OUTPUT="1500",
                TH_REQUESTS="3000", TH_CACHE="35", TH_BUDGET="77.04", TH_PERIOD="",
                TH_CURRENCY="USD", TH_FAIL="false", TH_LINK="false")
CANARY = "never-print-this-identity"


class BudgetTests(unittest.TestCase):
    def invoke(self, valid=True, offline=False, **changes):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            summary, output = root / "summary", root / "output"
            env = dict(DEFAULTS, **changes)
            env.update(GITHUB_STEP_SUMMARY=str(summary), GITHUB_OUTPUT=str(output),
                       GITHUB_ACTOR=CANARY, GITHUB_TOKEN=CANARY, PYTHONPATH=directory)
            (root / "tokenhubs.py").write_text("raise SystemExit(42)")
            args = [sys.executable, "-I", "-S"]
            if offline:
                args.extend(["-c", """
import sys, runpy
def reject(event, args):
    if event.startswith(("socket.", "subprocess.", "os.system")):
        raise SystemExit(43)
sys.addaudithook(reject)
runpy.run_path(sys.argv[1], run_name="__main__")
"""])
            result = subprocess.run(args + [str(HERE / "check.py")], env=env, cwd=root,
                                    capture_output=True, text=True, timeout=10)
            self.assertNotIn(CANARY, result.stdout + result.stderr)
            if not valid:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("::error::", result.stderr)
                self.assertFalse(summary.exists() or output.exists())
                return
            self.assertEqual(result.returncode, 0, result.stderr)
            body = summary.read_text()
            data = output.read_text()
            self.assertNotIn(CANARY, body + data)
            values = dict(line.split("=", 1) for line in data.splitlines())
            report = json.loads(values["report"])
            self.assertEqual(values["cost"], report["total"])
            self.assertEqual(values["currency"], report["currency"])
            self.assertEqual(values["exceeded"], str(report["exceeded"]).lower())
            self.assertIn(report["checked_at"], body)
            self.assertIn(report["source_url"], body)
            return report, body

    def test_offline_parity_and_equality(self):
        r, body = self.invoke(offline=True, TH_FAIL="true")
        cli = tokenhubs.estimate(DEFAULTS["TH_MODEL"], 8000, 1500, 3000, .35)
        self.assertAlmostEqual(float(r["total"]), cli.total)
        self.assertEqual(r["total"], "77.04")
        self.assertFalse(r["exceeded"])
        self.assertNotIn("tokenhubs.dev", body)

    def test_subcent_and_advisory(self):
        for flag in ("true", "false"):
            r, body = self.invoke(TH_BUDGET="77.039999999999999999", TH_FAIL=flag)
            self.assertTrue(r["exceeded"])
            self.assertIn("Over budget", body)
        r, _ = self.invoke(TH_REQUESTS="1", TH_INPUT="1", TH_OUTPUT="0",
                           TH_CACHE="100", TH_BUDGET="0.0000001")
        self.assertEqual(r["total"], "0.0000001")
        self.assertFalse(r["exceeded"])

    def test_explicit_window_and_optional_link(self):
        r, _ = self.invoke(TH_MODEL="deepseek-flash", TH_PERIOD="offpeak",
                           TH_INPUT="12000", TH_OUTPUT="1200", TH_REQUESTS="4500",
                           TH_CACHE="40", TH_LINK="true")
        self.assertEqual(r["total"], "8.1648")
        self.assertEqual(r["link"], "https://tokenhubs.dev/?model=deepseek-flash-offpeak"
                         "&in=12000&out=1200&vol=4500&unit=month&cache=40")
        r, _ = self.invoke(TH_MODEL="deepseek-flash", TH_PERIOD="peak", TH_CURRENCY="CNY")
        self.assertEqual(r["currency"], "CNY")

    def test_reject_unpriced_or_malformed(self):
        for change in [
            dict(TH_MODEL=CANARY + "/claude-sonnet-5-5"), dict(TH_MODEL="unknown"),
            dict(TH_MODEL="deepseek-flash"), dict(TH_PERIOD="offpeak"),
            dict(TH_MODEL="deepseek-flash", TH_PERIOD="night"),
            dict(TH_CURRENCY="CNY"), dict(TH_MODEL="qwen3.8-max"),
            dict(TH_REQUESTS="0"), dict(TH_REQUESTS="1e6"), dict(TH_OUTPUT="-1"),
            dict(TH_INPUT="1.5"), dict(TH_BUDGET="NaN"), dict(TH_BUDGET="Infinity"),
            dict(TH_CACHE="100.01"), dict(TH_CACHE="-5"), dict(TH_CACHE=""),
            dict(TH_BUDGET="0\n" + CANARY), dict(TH_FAIL="yes"), dict(TH_LINK="1"),
            dict(TH_MODEL="gpt-6.3-astra", TH_INPUT="272001"),
            dict(TH_CACHE="37", TH_LINK="true"),
        ]:
            with self.subTest(change=change):
                self.invoke(valid=False, **change)


if __name__ == "__main__":
    unittest.main()
