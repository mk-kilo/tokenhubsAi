import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
if not os.environ.get("TOKENHUBS_TEST_INSTALLED"):
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

import tokenhubs  # noqa: E402
from tokenhubs import cli, core  # noqa: E402
from tokenhubs.count import approx_tokens, collect  # noqa: E402

SAMPLE = os.path.join(os.path.dirname(HERE), "samples", "usage.jsonl")
os.environ["TOKENHUBS_TODAY"] = "2026-12-10"


def write(path, data):
    with open(path, "wb" if isinstance(data, bytes) else "w") as f:
        f.write(data)


def run(argv, tty=False, env=None):
    out, err = io.StringIO(), io.StringIO()
    out.isatty = lambda: tty  # type: ignore[attr-defined]
    with mock.patch.dict(os.environ, env or {}), redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class TestData(unittest.TestCase):
    def test_every_price_is_dated_and_sourced(self):
        for m in tokenhubs.list_models():
            self.assertTrue(m["prices"], m["id"])
            for p in m["prices"]:
                self.assertEqual(p["source_type"], "official")
                self.assertTrue(p["source_url"].startswith("https://"))
                self.assertRegex(p["checked_at"], r"^\d{4}-\d{2}-\d{2}$")
                self.assertIn(p["currency"], ("USD", "CNY"))

    def test_no_ofox_data(self):
        with open(core._DATA_PATH, encoding="utf-8") as f:
            self.assertNotIn("ofox", f.read().lower())

    def test_root_dataset_matches_package_copy(self):
        root = os.path.join(os.path.dirname(HERE), "data", "prices.json")
        if os.path.exists(root):  # the sdist/wheel only ships the package copy
            with open(root, encoding="utf-8") as a, open(core._DATA_PATH, encoding="utf-8") as b:
                self.assertEqual(a.read(), b.read())

    def test_doubao_is_cny_only(self):
        m, _ = tokenhubs.get_model("doubao-seed-2.1-pro")
        self.assertEqual(m["currencies"], ["CNY"])


class TestEstimate(unittest.TestCase):
    def test_sonnet_with_cache(self):
        # 3000 req x 8000 in = 24M input; 65% uncached x $2 = 31.20; 35% cached x $0.10 = 0.84; 4.5M out x $10 = 45
        e = tokenhubs.estimate("claude-sonnet-5-5", 8000, 1500, 3000, 0.35)
        self.assertAlmostEqual(e.input_cost, 31.20, places=9)
        self.assertAlmostEqual(e.cache_read_cost, 0.84, places=9)
        self.assertAlmostEqual(e.output_cost, 45.00, places=9)
        self.assertAlmostEqual(e.total, 77.04, places=9)
        self.assertEqual(e.currency, "USD")
        self.assertEqual(e.checked_at, "2026-12-01")

    def test_no_cache(self):
        e = tokenhubs.estimate("gpt-5.4", 1000, 1000, 1000)  # 1M in x 2.5 + 1M out x 15
        self.assertAlmostEqual(e.total, 17.5, places=9)
        self.assertEqual(e.cache_read_cost, 0)

    def test_full_cache(self):
        e = tokenhubs.estimate("gpt-5.4", 1000, 0, 1000, 1.0)  # 1M cached x 0.25
        self.assertAlmostEqual(e.total, 0.25, places=9)

    def test_deepseek_periods_and_cny(self):
        # 1M input, half cached; 0.5M x 0.15 + 0.5M x 0.003 + 0.5M out x 0.60
        e = tokenhubs.estimate("deepseek-flash", 1000, 500, 1000, 0.5, period="offpeak")
        self.assertAlmostEqual(e.total, 0.075 + 0.0015 + 0.3, places=9)
        peak = tokenhubs.estimate("deepseek-flash", 1000, 500, 1000, 0.5)
        self.assertEqual(peak.period, "peak")
        self.assertAlmostEqual(peak.total, 2 * e.total, places=9)
        cny = tokenhubs.estimate("deepseek-flash", 1000, 1000, 1000, currency="cny", period="offpeak")
        self.assertAlmostEqual(cny.total, 1 + 4, places=9)
        self.assertEqual(cny.source_url, "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/")

    def test_alias_implies_period(self):
        e = tokenhubs.estimate("deepseek-flash-offpeak", 1000, 0, 1000)
        self.assertEqual(e.period, "offpeak")

    def test_doubao_cny(self):
        e = tokenhubs.estimate("doubao-seed-2.1-pro", 10000, 2000, 100)  # 1M x 6 + 0.2M x 30
        self.assertEqual(e.currency, "CNY")
        self.assertAlmostEqual(e.total, 12.0, places=9)
        with self.assertRaises(ValueError):
            tokenhubs.estimate("doubao-seed-2.1-pro", 1, 1, 1, currency="USD")

    def test_name_normalisation(self):
        self.assertEqual(tokenhubs.get_model("anthropic/claude-sonnet-5.5")[0]["id"], "claude-sonnet-5-5")
        self.assertEqual(tokenhubs.get_model("deepseek-v4-flash")[0]["id"], "deepseek-flash")

    def test_errors(self):
        with self.assertRaises(tokenhubs.UnknownModelError):
            tokenhubs.estimate("no-such-model", 1, 1, 1)
        with self.assertRaises(ValueError):
            tokenhubs.estimate("gpt-5.4", 1, 1, 1, cache_hit=35)
        with self.assertRaises(ValueError):
            tokenhubs.estimate("gpt-5.4", 1, 1, 1, period="peak")


class TestGpt55KimiGlm(unittest.TestCase):
    def test_added_models_have_official_usd_rows(self):
        expect = {  # id: (provider, in, out, cache read, source url)
            "gpt-5.5": ("OpenAI", 5, 30, 0.5, "https://platform.openai.com/docs/models/gpt-5.5"),
            "kimi-k3": ("Moonshot AI", 3, 15, 0.3, "https://platform.kimi.ai/docs/pricing/chat"),
            "glm-5.3": ("Z.ai", 1.4, 4.4, 0.26, "https://docs.z.ai/guides/overview/pricing"),
        }
        for mid, (prov, i, o, c, url) in expect.items():
            m, _ = tokenhubs.get_model(mid)
            self.assertEqual(m["provider"], prov)
            self.assertEqual(m["currencies"], ["USD"])
            (p,) = m["prices"]
            self.assertEqual((p["input"], p["output"], p["cache_read"]), (i, o, c), mid)
            self.assertEqual((p["source_url"], p["source_type"], p["checked_at"]), (url, "official", "2026-12-11"))

    def test_gpt55_estimate_math(self):
        e = core.estimate("gpt-5.5", 8000, 1500, 3000, 0.35)
        self.assertAlmostEqual(e.total, 217.20, places=2)


class TestArgonRemovedKimi31Added(unittest.TestCase):
    def test_argon_removed(self):
        ids = [m["id"] for m in core.DATA["models"]] if hasattr(core, "DATA") else [m["id"] for m in tokenhubs.list_models()]
        self.assertNotIn("gemini-4-argon", ids)
        self.assertIn("gemini-4-carbon", ids)

    def test_kimi_k31_pro_official_row(self):
        m, _ = tokenhubs.get_model("kimi-k3.1-pro")
        self.assertEqual(m["provider"], "Moonshot AI")
        self.assertEqual(m["currencies"], ["USD"])
        (p,) = m["prices"]
        self.assertEqual((p["input"], p["output"], p["cache_read"]), (2, 10, 0.2))
        self.assertEqual((p["source_url"], p["source_type"], p["checked_at"]),
                         ("https://platform.kimi.ai/docs/pricing/chat", "official", "2026-12-11"))
        k3, _ = tokenhubs.get_model("kimi-k3")  # Kimi K3 stays listed
        self.assertEqual(k3["prices"][0]["input"], 3)

    def test_kimi_k31_pro_estimate_and_link(self):
        e = core.estimate("kimi-k3.1-pro", 8000, 1500, 3000, 0.35)
        self.assertAlmostEqual(e.total, 77.88, places=2)  # (5200*2 + 2800*0.2 + 1500*10) / 1e6 * 3000
        self.assertIn("model=kimi-k3.1-pro", core.share_link("kimi-k3.1-pro", 8000, 1500, 3000, "month", 35))


class TestQwenAndDoubao(unittest.TestCase):
    QWEN_URL_USD = "https://www.alibabacloud.com/help/en/model-studio/model-pricing"
    QWEN_URL_CNY = "https://help.aliyun.com/zh/model-studio/model-pricing"

    def test_qwen_models_have_usd_and_cny_official_rows(self):
        expect = {  # id: (usd in, usd out, usd cache, cny in, cny out, cny cache)
            "qwen4-max": (1.5, 4.5, None, 10, 30, None),
            "qwen3.8-max": (2, 6, None, 12, 36, None),
            "qwen3.8-flash": (0.15, 0.47, None, 0.8, 2.7, None),
            "qwen-plus": (0.4, 1.2, None, 0.8, 2, None),
            "qwen-flash": (0.05, 0.4, 0.005, 0.15, 1.5, 0.015),
        }
        for mid, (ui, uo, uc, ci, co, cc) in expect.items():
            m, _ = tokenhubs.get_model(mid)
            self.assertEqual(m["provider"], "Alibaba Qwen")
            self.assertEqual(m["currencies"], ["USD", "CNY"])
            by = {p["currency"]: p for p in m["prices"]}
            self.assertEqual((by["USD"]["input"], by["USD"]["output"], by["USD"]["cache_read"]), (ui, uo, uc), mid)
            self.assertEqual((by["CNY"]["input"], by["CNY"]["output"], by["CNY"]["cache_read"]), (ci, co, cc), mid)
            self.assertEqual(by["USD"]["source_url"], self.QWEN_URL_USD)
            self.assertEqual(by["CNY"]["source_url"], self.QWEN_URL_CNY)
            for p in by.values():
                self.assertEqual((p["source_type"], p["checked_at"]), ("official", "2026-12-11"))

    def test_qwen_estimate_math(self):
        # qwen3.8-max: 1M in x $2 + 1M out x $6; no cache-hit price published -> cached tokens billed at the input price
        e = tokenhubs.estimate("qwen3.8-max", 1000, 1000, 1000)
        self.assertAlmostEqual(e.total, 8.0, places=9)
        e = tokenhubs.estimate("qwen3.8-max", 1000, 0, 1000, cache_hit=0.5)
        self.assertAlmostEqual(e.total, 2.0, places=9)
        self.assertTrue(any("no cache-read price" in n for n in e.notes))
        # qwen-flash has an explicit-cache ratio: 0.5M x 0.05 + 0.5M x 0.005 + 1M out x 0.40
        e = tokenhubs.estimate("qwen-flash", 1000, 1000, 1000, cache_hit=0.5)
        self.assertAlmostEqual(e.total, 0.025 + 0.0025 + 0.40, places=9)
        self.assertEqual(e.notes, [])
        cny = tokenhubs.estimate("qwen3.8-flash", 1000, 1000, 1000, currency="CNY")  # 0.8 + 2.7
        self.assertAlmostEqual(cny.total, 3.5, places=9)

    def test_qwen_cli_prints_cache_fallback_note(self):
        _, out, _ = run(["est", "-m", "qwen3.8-max", "--cache", "50"])
        self.assertIn("no cache-read price", out)

    def test_qwen_share_link_uses_site_id(self):
        q = parse_qs(urlparse(tokenhubs.share_link("qwen3.8-max", 8000, 1500, 3000, "month", 35)).query)
        self.assertEqual(q["model"], ["qwen3.8-max"])

    def test_doubao_official_cny_matches_site_values(self):
        for mid, (i, o, c, url_date) in {"doubao-seed-2.1-pro": (6, 30, 1.2, "2026-12-03"),
                                          "doubao-seed-2.1-turbo": (3, 15, 0.6, "2026-12-03")}.items():
            m, _ = tokenhubs.get_model(mid)
            self.assertEqual(m["currencies"], ["CNY"])
            self.assertEqual(len(m["prices"]), 1)
            p = m["prices"][0]
            self.assertEqual((p["input"], p["output"], p["cache_read"], p["checked_at"]), (i, o, c, url_date))
            self.assertEqual(p["source_url"], "https://docs.volcengine.com/docs/ark/model-pricing")
            self.assertEqual(p["source_type"], "official")
        e = tokenhubs.estimate("doubao-seed-2.1-pro", 10000, 2000, 100, cache_hit=0.5)
        # 1M in: 0.5M x 6 + 0.5M x 1.20 ; 0.2M out x 30
        self.assertAlmostEqual(e.total, 3.0 + 0.6 + 6.0, places=9)
        self.assertEqual(e.currency, "CNY")

    def test_refresh_script_refuses_ofox_sourced_entries(self):
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
        import refresh_prices
        html = ('<strong>2026-12-01</strong> Official USD list prices for OpenAI were checked on the provider pages on '
                '<strong>2026-12-01</strong>.\nconst MODELS = [ { id: "x", name: "X", provider: "OpenAI", input: 1, output: 2, '
                'priceBasis: "ofox-catalog", sourceUrl: "https://example.com" } ];')
        with self.assertRaises(SystemExit):
            refresh_prices.build(html, {})


class TestUsage(unittest.TestCase):
    def test_parse_formats(self):
        p = tokenhubs.parse_usage({"usage": {"prompt_tokens": 1000, "completion_tokens": 200,
                                             "prompt_tokens_details": {"cached_tokens": 400}}})
        self.assertEqual((p["input"], p["cache_read"], p["output"], p["format"]), (600, 400, 200, "openai-chat"))
        p = tokenhubs.parse_usage({"input_tokens": 300, "cache_read_input_tokens": 700,
                                   "cache_creation_input_tokens": 100, "output_tokens": 50})
        self.assertEqual((p["input"], p["cache_read"], p["cache_write"], p["format"]), (300, 700, 100, "anthropic"))
        p = tokenhubs.parse_usage({"usage": {"input_tokens": 500, "input_tokens_details": {"cached_tokens": 100},
                                             "output_tokens": 100}})
        self.assertEqual((p["input"], p["cache_read"], p["format"]), (400, 100, "openai-responses"))
        self.assertIsNone(tokenhubs.parse_usage({"foo": 1}))
        self.assertIsNone(tokenhubs.parse_usage(None))

    def test_reprice(self):
        recs = core.read_jsonl(SAMPLE)
        r = tokenhubs.reprice(recs, ["claude-haiku-5-5", "deepseek-flash"])
        u = r.usage
        self.assertEqual((u.records, u.skipped), (3, 2))
        self.assertEqual((u.input_tokens, u.cache_read_tokens, u.cache_write_tokens, u.output_tokens),
                         (1300, 1200, 100, 350))
        haiku = r.rows[0]
        # (1300 + 100 cache-write at base input) x 0.10 + 1200 x 0.01 + 350 x 0.50, per 1M
        self.assertAlmostEqual(haiku.total, (1400 * 0.1 + 1200 * 0.01 + 350 * 0.5) / 1e6, places=12)
        self.assertTrue(any("cache-write" in n for n in haiku.notes))
        self.assertEqual([x.period for x in r.rows[1:]], ["peak", "offpeak"])
        orig = {e.model: e for e in r.original}
        self.assertAlmostEqual(orig["gpt-5.4"].total, (600 * 2.5 + 400 * 0.25 + 200 * 15) / 1e6, places=12)
        self.assertIn("claude-sonnet-5-5", orig)


class TestLinks(unittest.TestCase):
    def test_share_link_matches_site_params(self):
        url = tokenhubs.share_link("claude-sonnet-5-5", 8000, 1500, 3000, "month", 35)
        q = parse_qs(urlparse(url).query)
        self.assertTrue(url.startswith("https://tokenhubs.dev/?"))
        self.assertEqual(set(q), {"model", "in", "out", "vol", "unit", "cache", "utm_source"})
        self.assertEqual(q["model"], ["claude-sonnet-5-5"])
        self.assertEqual((q["in"], q["out"], q["vol"], q["unit"], q["cache"]),
                         (["8000"], ["1500"], ["3000"], ["month"], ["35"]))
        self.assertEqual(q["utm_source"], ["cli"])

    def test_site_ids_and_cache_cap(self):
        q = parse_qs(urlparse(tokenhubs.share_link("deepseek-flash", 1, 1, 1, "day", 99, period="offpeak")).query)
        self.assertEqual(q["model"], ["deepseek-flash-offpeak"])
        self.assertEqual(q["cache"], ["90"])
        self.assertEqual(core.site_cache_pct(37), 35)

    def test_every_model_has_a_site_id(self):
        for m in tokenhubs.list_models():
            url = tokenhubs.share_link(m["id"], 1, 1, 1)
            self.assertIn(parse_qs(urlparse(url).query)["model"][0], m["site_ids"].values())


class TestCli(unittest.TestCase):
    def test_est_output_no_link_when_not_tty(self):
        code, out, err = run(["est", "--model", "claude-sonnet-5-5", "--in", "8000", "--out", "1500",
                              "--vol", "3000", "--unit", "month", "--cache", "35"])
        self.assertEqual(code, 0)
        self.assertIn("$77.04", out)
        self.assertNotIn("tokenhubs.dev", out)

    def test_link_toggling(self):
        argv = ["est", "-m", "gpt-5.4", "--vol", "100", "--unit", "day"]
        code, out, _ = run(argv, tty=True, env={"TOKENHUBS_NO_LINK": ""})
        last = out.strip().splitlines()[-1]
        self.assertTrue(last.startswith("https://tokenhubs.dev/?model=gpt-5.4&"), last)
        self.assertIn("unit=day", last)
        self.assertIn("utm_source=cli", last)
        _, out, _ = run(argv + ["--no-link"], tty=True)
        self.assertNotIn("tokenhubs.dev", out)
        _, out, _ = run(argv, tty=True, env={"TOKENHUBS_NO_LINK": "1"})
        self.assertNotIn("tokenhubs.dev", out)
        _, out, _ = run(argv + ["--json"], tty=True, env={"TOKENHUBS_NO_LINK": ""})
        json.loads(out)

    def test_no_mismatching_link_for_cny_estimate(self):
        # tokenhubs.dev shows DeepSeek in USD, so a link under a CNY estimate would show a different total
        argv = ["est", "-m", "deepseek-flash", "--currency", "CNY", "--vol", "500", "--unit", "day"]
        _, out, _ = run(argv, tty=True, env={"TOKENHUBS_NO_LINK": ""})
        self.assertIn("\u00a5", out)
        self.assertNotIn("https://tokenhubs.dev/?model=", out)
        self.assertIn("no tokenhubs.dev link", out)
        self.assertIn("shows deepseek-flash in USD", out)
        # same model in USD still gets its link; Doubao (CNY-only) keeps its link under CNY
        _, out, _ = run(argv[:3] + ["--vol", "500", "--unit", "day"], tty=True, env={"TOKENHUBS_NO_LINK": ""})
        self.assertTrue(out.strip().splitlines()[-1].startswith("https://tokenhubs.dev/?model=deepseek-flash-peak&"))
        _, out, _ = run(["est", "-m", "doubao-seed-2.1-pro"], tty=True, env={"TOKENHUBS_NO_LINK": ""})
        self.assertTrue(out.strip().splitlines()[-1].startswith("https://tokenhubs.dev/?model=doubao-seed-2.1-pro&"))
        from tokenhubs import site_currency
        self.assertEqual(site_currency("doubao-seed-2.1-pro"), "CNY")
        self.assertEqual(site_currency("deepseek-flash"), "USD")

    def test_est_from_url(self):
        code, out, _ = run(["est", "--url", "https://tokenhubs.dev/?model=anthropic/claude-sonnet-5.5&in=8000"
                            "&out=1500&vol=3000&unit=month&cache=35", "--json"])
        d = json.loads(out)
        self.assertAlmostEqual(d["estimates"][0]["total"], 77.04, places=9)

    def test_est_deepseek_shows_both_periods(self):
        _, out, _ = run(["est", "-m", "deepseek-flash"])
        self.assertIn("(peak)", out)
        self.assertIn("(off-peak)", out)

    def test_reprice_cli(self):
        code, out, _ = run(["reprice", SAMPLE, "--to", "claude-haiku-5-5,doubao-seed-2.1-turbo"])
        self.assertEqual(code, 0)
        self.assertIn("3 records", out)
        self.assertIn("2 lines skipped", out)
        self.assertIn("no exchange-rate conversion", out)
        code, out, _ = run(["reprice", SAMPLE, "--to", "claude-haiku-5-5", "--days", "1"], tty=True,
                           env={"TOKENHUBS_NO_LINK": ""})
        last = out.strip().splitlines()[-1]
        q = parse_qs(urlparse(last).query)
        self.assertEqual(q["unit"], ["day"])
        self.assertEqual(q["vol"], ["3"])

    def test_models_and_show(self):
        code, out, _ = run(["models"])
        self.assertEqual(code, 0)
        self.assertIn("doubao-seed-2.1-pro", out)
        code, out, _ = run(["show", "deepseek-flash"])
        self.assertIn("api-docs.deepseek.com", out)

    def test_unknown_model_exit_code(self):
        code, _, err = run(["est", "-m", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("unknown model", err)

    def test_stale_warning(self):
        _, _, err = run(["est", "-m", "gpt-5.4"], env={"TOKENHUBS_TODAY": "2027-02-01"})
        self.assertIn("warning: gpt-5.4 price was checked on 2026-12-01", err)
        _, _, err = run(["est", "-m", "gpt-5.4"])
        self.assertEqual(err, "")


class TestScheduledUtcPrices(unittest.TestCase):
    FLASH = "gemini-3.8-flash"
    BEFORE = {"TOKENHUBS_TODAY": "2026-12-31"}
    AFTER = {"TOKENHUBS_TODAY": "2027-01-01"}

    def _flash_price(self):
        m, _ = tokenhubs.get_model(self.FLASH)
        return m["prices"][0]

    def test_library_estimate_switches_on_2027_01_01_utc(self):
        with mock.patch.dict(os.environ, self.BEFORE):
            e = tokenhubs.estimate(self.FLASH, 1_000_000, 1_000_000, 1)
            self.assertEqual((e.price["input"], e.price["output"], e.price["cache_read"]), (0.75, 3.75, 0.075))
            self.assertAlmostEqual(e.total, 4.5, places=9)
            self.assertIn("from 2027-01-01", e.price.get("note", ""))
        with mock.patch.dict(os.environ, self.AFTER):
            e = tokenhubs.estimate(self.FLASH, 1_000_000, 1_000_000, 1)
            self.assertEqual((e.price["input"], e.price["output"], e.price["cache_read"]), (1.5, 7.5, 0.15))
            self.assertAlmostEqual(e.total, 9.0, places=9)
            cached = tokenhubs.estimate(self.FLASH, 1_000_000, 0, 1, cache_hit=1.0)
            self.assertAlmostEqual(cached.total, 0.15, places=9)
            note = e.price.get("note", "")
            self.assertIn("from 2027-01-01", note)
            self.assertNotIn("through 2026-12-31 ($1.50/$7.50 from 2027-01-01)", note)

    def test_cli_est_models_show_and_count_use_effective_rates(self):
        _, out, _ = run(["est", "-m", self.FLASH, "--in", "1000000", "--out", "1000000", "--vol", "1", "--json"],
                        env=self.BEFORE)
        before = json.loads(out)["estimates"][0]
        self.assertEqual(before["price_per_mtok"], {"input": 0.75, "output": 3.75, "cache_read": 0.075})
        self.assertAlmostEqual(before["total"], 4.5, places=9)
        self.assertIn("from 2027-01-01", before["price_note"])

        _, out, _ = run(["est", "-m", self.FLASH, "--in", "1000000", "--out", "1000000", "--vol", "1"],
                        env=self.AFTER)
        self.assertIn("in $1.50, out $7.50, cache read $0.15", out)
        self.assertIn("$9.00", out)
        self.assertNotIn("from 2027-01-01)", out)  # stale upcoming-change parenthetical
        self.assertIn("Paid tier from 2027-01-01", out)

        _, out, _ = run(["models"], env=self.AFTER)
        flash_row = [ln for ln in out.splitlines() if ln.startswith("gemini-3.8-flash")][0]
        self.assertRegex(flash_row, r"\s1\.5\s+7\.5\s+0\.15\s")
        _, out, _ = run(["models", "--json"], env=self.BEFORE)
        listed = [m for m in json.loads(out) if m["id"] == self.FLASH][0]["prices"][0]
        self.assertEqual((listed["input"], listed["output"], listed["cache_read"]), (0.75, 3.75, 0.075))

        _, out, _ = run(["show", self.FLASH], env=self.AFTER)
        self.assertIn("in 1.5, out 7.5, cache read 0.15", out)
        self.assertIn("Paid tier from 2027-01-01", out)
        _, out, _ = run(["show", self.FLASH, "--json"], env=self.AFTER)
        shown = json.loads(out)["prices"][0]
        self.assertEqual((shown["input"], shown["output"], shown["cache_read"]), (1.5, 7.5, 0.15))

        with mock.patch("sys.stdin", io.StringIO("a" * 4000)):
            _, out, _ = run(["count", "-", "--no-tiktoken", "--provider", "gemini", "--json"], env=self.AFTER)
        row = [m for m in json.loads(out)["models"] if m["model"] == self.FLASH][0]
        self.assertAlmostEqual(row["input_cost_per_request"], 1000 / 1e6 * 1.5, places=12)

    def test_reprice_uses_effective_flash_rates(self):
        recs_path = SAMPLE
        with mock.patch.dict(os.environ, self.AFTER):
            r = tokenhubs.reprice(core.read_jsonl(recs_path), [self.FLASH])
        e = r.rows[0]
        self.assertEqual((e.price["input"], e.price["output"], e.price["cache_read"]), (1.5, 7.5, 0.15))
        _, out, _ = run(["reprice", SAMPLE, "--to", self.FLASH, "--json"], env=self.AFTER)
        priced = json.loads(out)["targets"][0]
        self.assertEqual(priced["price_per_mtok"]["input"], 1.5)

    def test_gemini_4_hydrogen_list_price_unchanged_on_flash_change_date(self):
        with mock.patch.dict(os.environ, self.BEFORE):
            before = tokenhubs.estimate("gemini-4-hydrogen", 1_000_000, 1_000_000, 1)
        with mock.patch.dict(os.environ, self.AFTER):
            after = tokenhubs.estimate("gemini-4-hydrogen", 1_000_000, 1_000_000, 1)
        self.assertEqual((before.price["input"], before.price["output"], before.price["cache_read"]),
                         (1.5, 7.5, 0.075))
        self.assertEqual((after.price["input"], after.price["output"], after.price["cache_read"]),
                         (1.5, 7.5, 0.075))
        self.assertAlmostEqual(before.total, after.total, places=9)

    def test_effective_prices_do_not_mutate_bundled_snapshot(self):
        with mock.patch.dict(os.environ, self.AFTER):
            self.assertEqual(self._flash_price()["input"], 1.5)
        with mock.patch.dict(os.environ, self.BEFORE):
            self.assertEqual(self._flash_price()["input"], 0.75)
        raw = [m for m in core._load()["models"] if m["id"] == self.FLASH][0]["prices"][0]
        self.assertEqual(raw["input"], 0.75)

    def test_cli_and_mcp_share_flash_rates(self):
        from tokenhubs.mcp_pricing import estimate_monthly_cost, list_models as mcp_list
        for env, expected in ((self.BEFORE, (0.75, 3.75, 0.075)), (self.AFTER, (1.5, 7.5, 0.15))):
            with mock.patch.dict(os.environ, env):
                cli = tokenhubs.estimate(self.FLASH, 1_000_000, 1_000_000, 1)
                mcp = estimate_monthly_cost({"model": self.FLASH, "input_tokens_per_req": 1_000_000,
                                             "output_tokens_per_req": 1_000_000, "volume": 1})
                listed = [m for m in mcp_list({})["models"] if m["id"] == self.FLASH][0]
            self.assertEqual((cli.price["input"], cli.price["output"], cli.price["cache_read"]), expected)
            self.assertEqual((mcp["rates_per_mtok"]["input"], mcp["rates_per_mtok"]["output"],
                              mcp["rates_per_mtok"]["cache_read"]), expected)
            self.assertEqual((listed["input"], listed["output"], listed["cache_read"]), expected)


class TestCount(unittest.TestCase):
    def test_approx(self):
        self.assertEqual(approx_tokens("abcdefgh"), 2)
        self.assertEqual(approx_tokens("你好世界"), 4)
        self.assertEqual(approx_tokens(""), 0)

    def test_directory_skips(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "node_modules", "x"))
            os.makedirs(os.path.join(d, ".git"))
            write(os.path.join(d, "node_modules", "x", "a.js"), "x" * 400)
            write(os.path.join(d, "main.py"), "y" * 40)
            write(os.path.join(d, "secret.log"), "z" * 40)
            write(os.path.join(d, ".gitignore"), "*.log\n")
            write(os.path.join(d, "img.bin"), b"\0\1\2")
            write(os.path.join(d, "raw"), b"ab\0cd")
            ts = collect(d)
            names = sorted(n for n, _ in ts.texts)
            self.assertEqual(names, [".gitignore", "main.py"])
            code, out, _ = run(["count", d, "--provider", "anthropic", "--no-tiktoken", "--json"])
            j = json.loads(out)
            self.assertEqual(j["approx_tokens"], 10 + 2)
            self.assertTrue(all(m["tokenizer"] == "approx" for m in j["models"]))

    def test_count_stdin_and_labels(self):
        with mock.patch("sys.stdin", io.StringIO("a" * 4000)):
            code, out, _ = run(["count", "-", "--no-tiktoken", "--provider", "openai"])
        self.assertEqual(code, 0)
        self.assertIn("approx tokens: 1,000", out)
        self.assertIn("approx", out)
        self.assertIn("approximate", out)

    def test_count_uses_tiktoken_only_for_openai(self):
        with mock.patch("tokenhubs.count.tiktoken_counter", return_value=lambda s: 7):
            with mock.patch("sys.stdin", io.StringIO("hello world")):
                _, out, _ = run(["count", "-", "--json"])
        j = json.loads(out)
        for m in j["models"]:
            prov = tokenhubs.get_model(m["model"])[0]["provider"]
            self.assertEqual(m["tokenizer"], "o200k_base" if prov == "OpenAI" else "approx")


if __name__ == "__main__":
    unittest.main()
