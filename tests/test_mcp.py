import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
if not os.environ.get("TOKENHUBS_TEST_INSTALLED"):
    sys.path.insert(0, SRC)

from tokenhubs import mcp, mcp_pricing  # noqa: E402
from tokenhubs.mcp_pricing import (McpInputError, calculator_url, compare_models,  # noqa: E402
                                  estimate_monthly_cost, list_models, parse_workload, site_cache_pct)

TODAY = {"TOKENHUBS_TODAY": "2026-12-30"}


def est(**kw):
    with mock.patch.dict(os.environ, TODAY):
        return estimate_monthly_cost(kw)


def cmp_(**kw):
    with mock.patch.dict(os.environ, TODAY):
        return compare_models(kw)


class TestEstimate(unittest.TestCase):
    def test_sonnet_56_matches_site_formula(self):
        r = est(model="claude-sonnet-5-6", input_tokens_per_req=12000, output_tokens_per_req=1200,
                volume=150, unit="day", cache_read_pct=40)
        # 4,500 requests x (7,200 uncached x $2 + 4,800 cache read x $0.10 + 1,200 out x $10) / 1M
        self.assertAlmostEqual(r["monthly_cost"]["uncached_input"], 64.8)
        self.assertAlmostEqual(r["monthly_cost"]["cache_read"], 2.16)
        self.assertAlmostEqual(r["monthly_cost"]["cache_write"], 0.0)
        self.assertAlmostEqual(r["monthly_cost"]["output"], 54.0)
        self.assertAlmostEqual(r["monthly_total"], 120.96)
        self.assertEqual(r["calculator_url"],
                         "https://tokenhubs.dev/?model=claude-sonnet-5-6&in=12000&out=1200&vol=150&unit=day&cache=40")
        self.assertIn("official list prices", r["basis"])
        self.assertIn("Not live quotes", r["basis"])

    def test_opus_56_and_name_lookup(self):
        r = est(model="Claude Opus 5.6", input_tokens_per_req=1000000, output_tokens_per_req=0, volume=1)
        self.assertEqual(r["model"], "claude-opus-5-6")
        self.assertAlmostEqual(r["monthly_total"], 4.0)
        r = est(model="anthropic/claude-sonnet-5.6", input_tokens_per_req=0, output_tokens_per_req=1000000, volume=1)
        self.assertAlmostEqual(r["monthly_total"], 10.0)

    def test_batch_halves_official_batch_models(self):
        base = est(model="claude-sonnet-5-6", cache_read_pct=40, volume=3000)
        b = est(model="claude-sonnet-5-6", cache_read_pct=40, volume=3000, batch=True)
        self.assertTrue(b["batch_applied"])
        self.assertAlmostEqual(b["monthly_total"], base["monthly_total"] / 2)
        self.assertTrue(b["calculator_url"].endswith("&batch=1"))

    def test_batch_not_applied_without_official_batch_price(self):
        b = est(model="deepseek-flash-offpeak", batch=True)
        self.assertFalse(b["batch_applied"])
        self.assertTrue(any("no official Batch price" in n for n in b["notes"]))
        self.assertEqual(b["model"], "deepseek-flash-offpeak")

    def test_deepseek_alias_defaults_to_peak(self):
        self.assertEqual(est(model="deepseek-flash")["model"], "deepseek-flash-peak")

    def test_gemini_38_flash_doubles_on_2027_01_01(self):
        kw = dict(model="gemini-3.8-flash", input_tokens_per_req=1000000, output_tokens_per_req=1000000,
                  volume=1, cache_read_pct=0)
        now = est(**kw)
        jan = est(effective_date="2027-01", **kw)
        dec = est(effective_date="2026-12-31", **kw)
        self.assertAlmostEqual(now["monthly_total"], 0.75 + 3.75)
        self.assertAlmostEqual(dec["monthly_total"], 0.75 + 3.75)
        self.assertAlmostEqual(jan["monthly_total"], 1.5 + 7.5)
        self.assertAlmostEqual(est(effective_date="2027-01-12", **kw)["monthly_total"], 9.0)
        cached = est(model="gemini-3.8-flash", input_tokens_per_req=1000000, output_tokens_per_req=0, volume=1,
                     cache_read_pct=100, effective_date="2027-01-01")
        self.assertAlmostEqual(cached["monthly_total"], 0.15)
        self.assertIn("from 2027-01-01", jan["price_note"])
        self.assertNotIn("price changes 2027-01-01", jan["price_note"])
        self.assertIn("price changes 2027-01-01", now["price_note"])

    def test_gemini_4_cache_writes_from_2027_01_12(self):
        # tokenhubs.dev /2027-pricing example: Carbon, 4,500 requests, 12,000 in, 1,200 out, 40% hits, 20% writes
        kw = dict(model="gemini-4-carbon", input_tokens_per_req=12000, output_tokens_per_req=1200, volume=4500,
                  cache_read_pct=40, cache_write_pct=20)
        before = est(effective_date="2027-01-01", **kw)
        after = est(effective_date="2027-01-12", **kw)
        self.assertAlmostEqual(before["monthly_total"], 241.92, places=6)
        self.assertAlmostEqual(after["monthly_total"], 252.72, places=6)
        self.assertAlmostEqual(after["rates_per_mtok"]["cache_write"], 5.0)
        batch = est(effective_date="2027-01-12", batch=True, **kw)
        self.assertAlmostEqual(batch["monthly_total"], 120.96, places=6)
        small = est(effective_date="2027-01-12", **{**kw, "input_tokens_per_req": 4000})
        self.assertAlmostEqual(small["rates_per_mtok"]["cache_write"], 4.0)

    def test_gemini_4_without_write_share_notes_exclusion(self):
        r = est(model="gemini-4-hydrogen", effective_date="2027-01-12")
        self.assertTrue(any("cache_write_pct" in n for n in r["notes"]))

    def test_long_context_tier_auto(self):
        r = est(model="gpt-5.4", input_tokens_per_req=300000, output_tokens_per_req=0, volume=1)
        self.assertTrue(r["long_context_tier_applied"])
        self.assertAlmostEqual(r["monthly_total"], 0.3 * 5)
        r = est(model="grok-4.3", input_tokens_per_req=200000, output_tokens_per_req=0, volume=1)
        self.assertTrue(r["long_context_tier_applied"])  # xAI tier starts at 200K

    def test_cache_snapping_note_and_no_cache_price(self):
        r = est(model="claude-sonnet-5-6", cache_read_pct=37)
        self.assertIn("cache=35", r["calculator_url"])
        q = est(model="qwen3.8-max", cache_read_pct=50, input_tokens_per_req=1000000, output_tokens_per_req=0, volume=1)
        self.assertAlmostEqual(q["monthly_total"], 2.0)
        self.assertEqual(est(model="doubao-seed-2.1-pro")["currency"], "CNY")

    def test_errors(self):
        for bad in (dict(model="nope"), dict(model="gpt-5.4", unit="week"), dict(model="gpt-5.4", cache_read_pct=101),
                    dict(model="gpt-5.4", cache_read_pct=80, cache_write_pct=30), dict(model="gpt-5.4", volume=-1),
                    dict(model="gpt-5.4", batch="yes"), dict(model="gpt-5.4", effective_date="january"),
                    dict(model="gpt-5.4", volume=True), dict(model="gpt-5.4", tier="xl"), dict()):
            with self.assertRaises(McpInputError, msg=bad):
                est(**bad)


class TestCompare(unittest.TestCase):
    def test_ranked_lowest_first(self):
        r = cmp_(models=["claude-opus-5-6", "claude-sonnet-5-6", "deepseek-flash-offpeak"], cache_read_pct=50)
        totals = [x["monthly_total"] for x in r["results"]]
        self.assertEqual(totals, sorted(totals))
        self.assertEqual([x["rank"] for x in r["results"]], [1, 2, 3])
        self.assertEqual(r["results"][0]["vs_lowest_usd"], 0)
        for x in r["results"]:
            self.assertTrue(x["calculator_url"].startswith("https://tokenhubs.dev/?model="))

    def test_defaults_and_cny_unranked(self):
        r = cmp_()
        self.assertTrue(r["default_models_used"])
        self.assertIn("claude-sonnet-5-6", [x["model"] for x in r["results"]])
        r = cmp_(models=["doubao-seed-2.1-pro", "gpt-6-luna", "gpt-6-luna"])
        self.assertEqual(len(r["results"]), 2)
        self.assertIsNone([x for x in r["results"] if x["currency"] == "CNY"][0]["rank"])

    def test_compare_matches_estimate(self):
        e = est(model="gpt-5.5", cache_read_pct=25, volume=100, unit="day")
        c = cmp_(models=["gpt-5.5"], cache_read_pct=25, volume=100, unit="day")
        self.assertEqual(c["results"][0]["monthly_total"], e["monthly_total"])


def _query(url):
    parsed = urlparse(url)
    return parsed, {k: v[0] for k, v in parse_qs(parsed.query).items()}


class TestVerificationLinks(unittest.TestCase):
    def test_site_cache_pct_rounds_to_nearest_five(self):
        self.assertEqual(site_cache_pct(0), 0)
        self.assertEqual(site_cache_pct(2), 0)
        self.assertEqual(site_cache_pct(3), 5)
        self.assertEqual(site_cache_pct(37), 35)
        self.assertEqual(site_cache_pct(38), 40)
        self.assertEqual(site_cache_pct(100), 100)
        self.assertEqual(site_cache_pct(99), 100)

    def test_standard_estimate_link_matches_site_params(self):
        r = est(model="claude-sonnet-5-6", input_tokens_per_req=12000, output_tokens_per_req=1200,
                volume=150, unit="day", cache_read_pct=40)
        url = r["verification_url"]
        self.assertEqual(url, r["calculator_url"])
        self.assertEqual(url, "https://tokenhubs.dev/?model=claude-sonnet-5-6&in=12000&out=1200&vol=150&unit=day&cache=40")
        parsed, q = _query(url)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "tokenhubs.dev")
        self.assertEqual(set(q), {"model", "in", "out", "vol", "unit", "cache"})
        self.assertNotIn("batch", q)
        self.assertNotIn("tier", q)
        self.assertNotIn("utm_source", q)

    def test_mcp_defaults_are_written_so_the_site_does_not_fall_back(self):
        # tokenhubs.dev page defaults are 1500/400/500 per day; MCP defaults must be explicit in the link.
        r = est(model="gpt-5.5")
        _, q = _query(r["verification_url"])
        self.assertEqual((q["in"], q["out"], q["vol"], q["unit"], q["cache"]),
                         ("8000", "1500", "3000", "month", "0"))
        self.assertNotIn("batch", q)
        self.assertNotIn("tier", q)

    def test_cached_link_snaps_and_keeps_workload(self):
        r = est(model="claude-sonnet-5-6", cache_read_pct=37, volume=200, unit="month")
        self.assertEqual(r["verification_url"],
                         "https://tokenhubs.dev/?model=claude-sonnet-5-6&in=8000&out=1500&vol=200&unit=month&cache=35")
        self.assertTrue(any("cache=35" in n for n in r["notes"]))
        exact = est(model="gemini-4-hydrogen", cache_read_pct=40)
        self.assertIn("cache=40", exact["verification_url"])
        self.assertFalse(any("snaps the cache share" in n for n in exact["notes"]))

    def test_batch_link_adds_batch_only_when_on(self):
        off = est(model="claude-sonnet-5-6", cache_read_pct=40, volume=3000, batch=False)
        on = est(model="claude-sonnet-5-6", cache_read_pct=40, volume=3000, batch=True)
        self.assertNotIn("batch=", off["verification_url"])
        self.assertTrue(on["verification_url"].endswith("&batch=1"))
        _, q = _query(on["verification_url"])
        self.assertEqual(q["batch"], "1")
        self.assertEqual(q["cache"], "40")
        self.assertEqual(q["model"], "claude-sonnet-5-6")

    def test_tier_omitted_when_auto_and_included_when_forced(self):
        auto = est(model="gpt-5.4", input_tokens_per_req=300000, output_tokens_per_req=0, volume=1)
        self.assertTrue(auto["long_context_tier_applied"])
        self.assertNotIn("tier=", auto["verification_url"])
        forced_long = est(model="gpt-5.4", input_tokens_per_req=1000, output_tokens_per_req=0, volume=1, tier="long")
        self.assertTrue(forced_long["long_context_tier_applied"])
        self.assertTrue(forced_long["verification_url"].endswith("&tier=long"))
        forced_std = est(model="gpt-5.4", input_tokens_per_req=300000, output_tokens_per_req=0, volume=1,
                         tier="standard")
        self.assertFalse(forced_std["long_context_tier_applied"])
        self.assertTrue(forced_std["verification_url"].endswith("&tier=standard"))
        self.assertAlmostEqual(forced_std["monthly_total"], 0.3 * 2.5)

    def test_batch_and_tier_together(self):
        r = est(model="gpt-5.5", input_tokens_per_req=1000, output_tokens_per_req=100, volume=10,
                unit="day", cache_read_pct=25, batch=True, tier="long")
        self.assertEqual(
            r["verification_url"],
            "https://tokenhubs.dev/?model=gpt-5.5&in=1000&out=100&vol=10&unit=day&cache=25&batch=1&tier=long")

    def test_compare_appends_one_workload_verification_link(self):
        r = cmp_(models=["claude-opus-5-6", "claude-sonnet-5-6", "gpt-5.5"],
                 input_tokens_per_req=12000, output_tokens_per_req=1200, volume=150, unit="day",
                 cache_read_pct=40, batch=True)
        self.assertTrue(r["verification_url"].startswith("https://tokenhubs.dev/?model="))
        _, q = _query(r["verification_url"])
        self.assertEqual((q["in"], q["out"], q["vol"], q["unit"], q["cache"], q["batch"]),
                         ("12000", "1200", "150", "day", "40", "1"))
        self.assertEqual(q["model"], r["results"][0]["model"])
        for row in r["results"]:
            _, row_q = _query(row["calculator_url"])
            self.assertEqual(row_q["model"], row["model"])
            self.assertEqual(row_q["batch"], "1")
            self.assertEqual(row_q["in"], "12000")
            self.assertTrue(row["calculator_url"].startswith("https://tokenhubs.dev/?model="))

    def test_compare_cached_and_standard_links(self):
        cached = cmp_(models=["claude-sonnet-5-6", "gemini-3.8-flash"], cache_read_pct=37)
        self.assertIn("cache=35", cached["verification_url"])
        self.assertNotIn("batch=", cached["verification_url"])
        standard = cmp_(models=["gpt-5.5"])
        _, q = _query(standard["verification_url"])
        self.assertEqual(q["model"], "gpt-5.5")
        self.assertEqual(q["unit"], "month")

    def test_calculator_url_helper_omits_unset_modes(self):
        w = parse_workload({"input_tokens_per_req": 8000, "output_tokens_per_req": 1500, "volume": 3000})
        url, notes = calculator_url("deepseek-flash-peak", w)
        self.assertEqual(url, "https://tokenhubs.dev/?model=deepseek-flash-peak&in=8000&out=1500&vol=3000&unit=month&cache=0")
        self.assertEqual(notes, [])


class TestListModels(unittest.TestCase):
    def test_list(self):
        r = list_models({})
        ids = [m["id"] for m in r["models"]]
        self.assertIn("claude-sonnet-5-6", ids)
        self.assertIn("claude-opus-5-6", ids)
        self.assertEqual(r["count"], len(ids))
        self.assertTrue(all(m["provider"] == "Anthropic" for m in list_models({"provider": "anthropic"})["models"]))

    def test_list_uses_utc_effective_flash_price(self):
        with mock.patch.dict(os.environ, TODAY):
            before = [m for m in list_models({})["models"] if m["id"] == "gemini-3.8-flash"][0]
            listed_before = list_models({})
        self.assertEqual((before["input"], before["output"], before["cache_read"]), (0.75, 3.75, 0.075))
        self.assertTrue(any("from 2027-01-01" in n for n in listed_before["dated_changes"]))
        with mock.patch.dict(os.environ, {"TOKENHUBS_TODAY": "2027-01-01"}):
            after = [m for m in list_models({})["models"] if m["id"] == "gemini-3.8-flash"][0]
            listed_after = list_models({})
        self.assertEqual((after["input"], after["output"], after["cache_read"]), (1.5, 7.5, 0.15))
        self.assertEqual(listed_after["price_date"], "2027-01-01")
        self.assertTrue(any("from 2027-01-01" in n and "was $0.75" in n for n in listed_after["dated_changes"]))


def rpc_session(lines):
    env = dict(os.environ, PYTHONPATH=SRC, **TODAY)
    proc = subprocess.run([sys.executable, "-m", "tokenhubs.mcp"], input="".join(json.dumps(x) + "\n" for x in lines),
                          capture_output=True, text=True, env=env, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(l) for l in proc.stdout.splitlines() if l.strip()]


def rpc_raw(text):
    env = dict(os.environ, PYTHONPATH=SRC, **TODAY)
    proc = subprocess.run([sys.executable, "-m", "tokenhubs.mcp"], input=text, capture_output=True,
                          text=True, env=env, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(l) for l in proc.stdout.splitlines() if l.strip()]


class TestStdioProtocol(unittest.TestCase):
    def test_initialize_list_call_round_trip(self):
        out = rpc_session([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "estimate_monthly_cost", "arguments": {
                "model": "claude-sonnet-5-6", "input_tokens_per_req": 12000, "output_tokens_per_req": 1200,
                "volume": 150, "unit": "day", "cache_read_pct": 40}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "compare_models", "arguments": {
                "models": ["claude-opus-5-6", "gemini-3.8-flash"], "effective_date": "2027-01"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "estimate_monthly_cost",
                                                                         "arguments": {"model": "nope"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "missing"}},
            {"jsonrpc": "2.0", "id": 7, "method": "ping"},
            {"jsonrpc": "2.0", "id": 8, "method": "resources/list"},
        ]) + rpc_raw("not json\n")
        by_id = {m.get("id"): m for m in out if isinstance(m, dict)}
        self.assertEqual(len(out), 9)  # the notification gets no reply; the bad line gets a parse error
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "tokenhubs")
        names = [t["name"] for t in by_id[2]["result"]["tools"]]
        self.assertEqual(names, ["estimate_monthly_cost", "compare_models", "list_models"])
        for t in by_id[2]["result"]["tools"]:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertIn("official list prices", t["description"])
        r3 = by_id[3]["result"]
        self.assertFalse(r3["isError"])
        self.assertAlmostEqual(r3["structuredContent"]["monthly_total"], 120.96)
        self.assertEqual(json.loads(r3["content"][0]["text"]), r3["structuredContent"])
        self.assertEqual(r3["content"][1]["text"], r3["structuredContent"]["verification_url"])
        self.assertEqual(r3["content"][1]["text"],
                         "https://tokenhubs.dev/?model=claude-sonnet-5-6&in=12000&out=1200&vol=150&unit=day&cache=40")
        r4 = by_id[4]["result"]
        self.assertEqual(r4["structuredContent"]["results"][0]["model"], "gemini-3.8-flash")
        self.assertEqual(r4["content"][1]["text"], r4["structuredContent"]["verification_url"])
        self.assertTrue(r4["content"][1]["text"].startswith("https://tokenhubs.dev/?model="))
        self.assertIn("in=8000", r4["content"][1]["text"])
        self.assertIn("unit=month", r4["content"][1]["text"])
        self.assertTrue(by_id[5]["result"]["isError"])
        self.assertIn("unknown model", by_id[5]["result"]["content"][0]["text"])
        self.assertEqual(len(by_id[5]["result"]["content"]), 1)
        self.assertEqual(by_id[6]["error"]["code"], -32602)
        self.assertEqual(by_id[7]["result"], {})
        self.assertEqual(by_id[8]["error"]["code"], -32601)
        self.assertEqual(by_id[None]["error"]["code"], -32700)

    def test_unknown_protocol_falls_back_and_cli_subcommand(self):
        self.assertEqual(mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                     "params": {"protocolVersion": "1999-01-01"}})["result"]["protocolVersion"],
                         mcp.SUPPORTED_PROTOCOLS[0])
        env = dict(os.environ, PYTHONPATH=SRC)
        proc = subprocess.run([sys.executable, "-m", "tokenhubs", "mcp"],
                              input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
                              capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(json.loads(proc.stdout)["result"]["tools"]), 3)

    def test_stdout_is_clean_in_process(self):
        out = io.StringIO()
        mcp.serve(io.StringIO('\n{"jsonrpc":"2.0","id":9,"method":"ping"}\n'), out)
        self.assertEqual(json.loads(out.getvalue()), {"jsonrpc": "2.0", "id": 9, "result": {}})


if __name__ == "__main__":
    unittest.main()
