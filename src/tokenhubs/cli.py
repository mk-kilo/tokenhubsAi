"""Command line interface: tokenhubs est | reprice | models."""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List, Optional, Sequence
from urllib.parse import parse_qs, urlparse

from . import __version__
from .core import (
    Estimate, UnknownModelError, data_info, estimate, get_model, list_models, read_jsonl, reprice, share_link, site_currency,
    site_cache_pct, stale_prices,
)

SYMBOL = {"USD": "$", "CNY": "¥"}


def money(v: float, cur: str) -> str:
    sym = SYMBOL.get(cur, cur + " ")
    if v != 0 and abs(v) < 0.0001:
        import math
        decimals = 1 - int(math.floor(math.log10(abs(v)))) + 1
        return "%s%.*f" % (sym, decimals, v)
    if v != 0 and abs(v) < 1:
        return "%s%.4f" % (sym, v)
    return "%s%s" % (sym, format(round(v, 2), ",.2f"))


def tok(n: float) -> str:
    return format(int(round(n)), ",")


def _link_enabled(args: argparse.Namespace) -> bool:
    if getattr(args, "no_link", False) or getattr(args, "json", False):
        return False
    if os.environ.get("TOKENHUBS_NO_LINK", "").strip() not in ("", "0", "false", "False"):
        return False
    return sys.stdout.isatty()


def _print_link(model: str, currency: str, link: str) -> None:
    """Print a tokenhubs.dev link only when the site will show the same currency as this estimate.

    The site shows each model in one currency (USD when the provider publishes USD). A link that opens it in
    USD under a CNY estimate would show a different total, so it is left out and the reason is printed."""
    site = site_currency(model)
    if currency != site:
        print("(no tokenhubs.dev link: the web calculator shows %s in %s, so its total would not match this %s "
              "estimate; run without --currency %s for a matching link. No exchange rate is applied anywhere.)"
              % (model, site, currency, currency))
    else:
        print(link)


def _warn_stale(ests: Sequence[Estimate]) -> None:
    for model, checked, age in stale_prices(ests):
        print("warning: %s price was checked on %s (%d days ago); it may be out of date. "
              "Check the provider page or update tokenhubs." % (model, checked, age), file=sys.stderr)


def _price_line(e: Estimate) -> str:
    p = e.price
    cr = "" if p.get("cache_read") is None else ", cache read %s" % money(p["cache_read"], e.currency)
    return "  price/1M: in %s, out %s%s | %s, checked %s | %s" % (
        money(p["input"], e.currency), money(p["output"], e.currency), cr, p["source_type"], p["checked_at"],
        p["source_url"])


# ------------------------------------------------------------------ est

def _apply_url(args: argparse.Namespace) -> None:
    q = parse_qs(urlparse(args.url).query)
    def first(k: str) -> Optional[str]:
        v = q.get(k)
        return v[0] if v else None
    for key, attr, conv in (("model", "model", str), ("in", "input", float), ("out", "output", float),
                            ("vol", "vol", float), ("unit", "unit", str), ("cache", "cache", float)):
        v = first(key)
        if v is not None and getattr(args, attr) is None:
            setattr(args, attr, conv(v))


def cmd_est(args: argparse.Namespace) -> int:
    if args.url:
        _apply_url(args)
    if not args.model:
        print("error: --model is required (or pass --url with a tokenhubs.dev share link)", file=sys.stderr)
        return 2
    inp = 8000 if args.input is None else args.input
    out = 1500 if args.output is None else args.output
    vol = 3000 if args.vol is None else args.vol
    unit = args.unit or "month"
    cache = 0.0 if args.cache is None else args.cache
    if unit not in ("day", "month"):
        print("error: --unit must be day or month", file=sys.stderr)
        return 2
    if not 0 <= cache <= 100:
        print("error: --cache is a percent between 0 and 100", file=sys.stderr)
        return 2
    m, implied = get_model(args.model)
    per = args.period or implied
    periods = [per] if (per or not m.get("periods")) else list(m["periods"])
    monthly = vol * 30 if unit == "day" else vol
    ests = [estimate(args.model, inp, out, monthly, cache / 100.0, period=p, currency=args.currency) for p in periods]
    _warn_stale(ests)
    if args.json:
        print(json.dumps({"monthly_requests": monthly, "estimates": [e.to_dict() for e in ests]}, indent=2,
                         ensure_ascii=False))
        return 0
    e0 = ests[0]
    print("%s (%s)" % (e0.name, e0.provider))
    print("  %s requests/month%s x %s in + %s out tokens, cache hit %g%%" % (
        tok(monthly), " (%s/day x 30)" % tok(vol) if unit == "day" else "", tok(inp), tok(out), cache))
    for e in ests:
        label = {"peak": "peak", "offpeak": "off-peak"}.get(e.period or "", "")
        print("")
        print("  Monthly cost%s: %s" % (" (%s)" % label if label else "", money(e.total, e.currency)))
        print("    input      %s" % money(e.input_cost, e.currency))
        print("    cache read %s" % money(e.cache_read_cost, e.currency))
        print("    output     %s" % money(e.output_cost, e.currency))
        print(_price_line(e))
        if e.price.get("note"):
            print("  note: %s" % e.price["note"])
        for n in e.notes:
            print("  note: %s" % n)
    print("")
    print("Estimate from official list prices, not an invoice.")
    if _link_enabled(args):
        if site_cache_pct(cache) != cache and ests[0].currency == site_currency(args.model):
            print("(the web calculator uses %d%% cache: it caps at 90%% and moves in 5%% steps)" % site_cache_pct(cache))
        _print_link(args.model, ests[0].currency, share_link(args.model, inp, out, vol, unit, cache, period=args.period or implied))
    return 0


# ------------------------------------------------------------------ reprice

def cmd_reprice(args: argparse.Namespace) -> int:
    targets = [t.strip() for t in args.to.split(",") if t.strip()]
    if not targets:
        print("error: --to needs at least one model id", file=sys.stderr)
        return 2
    records = []
    for path in args.files:
        records.extend(read_jsonl(path) if path != "-" else [json.loads(l) for l in sys.stdin if l.strip()])
    res = reprice(records, targets, period=args.period, currency=args.currency)
    u = res.usage
    if u.records == 0:
        print("error: no usage records found (expected OpenAI- or Anthropic-style 'usage' objects, one JSON per line)",
              file=sys.stderr)
        return 1
    scale = 1.0
    if args.days:
        scale = 30.0 / args.days
    _warn_stale(res.rows + res.original)
    if args.json:
        d = res.to_dict()
        d["monthly_scale"] = scale
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return 0
    print("Usage: %s records%s" % (tok(u.records), " (%d lines skipped: no usage found)" % u.skipped if u.skipped else ""))
    print("  input %s (uncached) + cache read %s + cache write %s, output %s tokens" % (
        tok(u.input_tokens), tok(u.cache_read_tokens), tok(u.cache_write_tokens), tok(u.output_tokens)))
    col = "Cost of these records" if scale == 1.0 else "Projected per month (x%.2f)" % scale
    print("")
    rows = []
    for e in res.original:
        rows.append(("now: %s (%d record%s)" % (e.model, e.requests, "" if e.requests == 1 else "s"), e, e.total * scale))
    for e in res.rows:
        label = e.model + {"peak": " (peak)", "offpeak": " (off-peak)"}.get(e.period or "", "")
        rows.append((label, e, e.total * scale))
    w = max(len(r[0]) for r in rows) + 2
    print("  %-*s %s" % (w, "Model", col))
    for label, e, v in rows:
        print("  %-*s %s" % (w, label, money(v, e.currency)))
    no_model = u.records - sum(int(e.requests) for e in res.original) - sum(res.unpriced_models.values())
    if res.original and no_model:
        print("  (%d record%s without a model name: only in the re-priced rows)" % (no_model, "" if no_model == 1 else "s"))
    for name, n in sorted(res.unpriced_models.items()):
        print("  (records for %r: %d, not in the price data, not priced)" % (name, n))
    currencies = {e.currency for _, e, _ in rows}
    print("")
    if len(currencies) > 1:
        print("Costs are in each provider's own currency; no exchange-rate conversion is applied.")
    notes = sorted({n for _, e, _ in rows for n in e.notes})
    for n in notes:
        print("note: " + n)
    print("Sources and check dates: tokenhubs show <model>. Estimates, not invoices.")
    if _link_enabled(args):
        e = res.rows[0]
        all_in = u.all_input_tokens
        cache_pct = 100.0 * u.cache_read_tokens / all_in if all_in else 0.0
        vol, unit = (u.records / args.days, "day") if args.days else (u.records, "month")
        _print_link(e.model, e.currency, share_link(e.model, round(all_in / u.records), round(u.output_tokens / u.records),
                                                    round(vol, 2), unit, cache_pct, period=e.period))
    return 0


# ------------------------------------------------------------------ count

def cmd_count(args: argparse.Namespace) -> int:
    from .count import TextSet, collect, count_texts
    if args.path == "-":
        ts = TextSet(texts=[("<stdin>", sys.stdin.read())])
    else:
        ts = collect(args.path)
    c = count_texts(ts, use_tiktoken=not args.no_tiktoken)
    ms = list_models(args.provider)
    rows = []
    for m in ms:
        exact_ok = c.o200k is not None and m["provider"] == "OpenAI"
        n = c.o200k if exact_ok else c.approx
        e = estimate(m["id"], n, 0, 1, currency=args.currency if args.currency and args.currency.upper() in m["currencies"] else None)
        rows.append((m, n, "o200k_base" if exact_ok else "approx", e))
    if args.json:
        print(json.dumps({
            "files": c.files, "chars": c.chars, "approx_tokens": c.approx, "o200k_base_tokens": c.o200k,
            "skipped": c.skipped,
            "models": [{"model": m["id"], "tokens": n, "tokenizer": how, "currency": e.currency,
                        "input_cost_per_request": e.total, "period": e.period, "checked_at": e.checked_at,
                        "source_url": e.source_url} for m, n, how, e in rows],
        }, indent=2, ensure_ascii=False))
        return 0
    skipped = ", ".join("%d %s" % (v, k) for k, v in sorted(c.skipped.items()))
    print("%s: %s file%s, %s characters%s" % (args.path if args.path != "-" else "stdin", tok(c.files),
                                            "" if c.files == 1 else "s", tok(c.chars),
                                            " (skipped: %s)" % skipped if skipped else ""))
    print("  approx tokens: %s  (heuristic: ~4 characters or 1 CJK character per token; not a real tokenizer)" % tok(c.approx))
    if c.o200k is not None:
        print("  o200k_base tokens: %s  (tiktoken; used for OpenAI models only)" % tok(c.o200k))
    elif not args.no_tiktoken:
        print("  (install tokenhubs[tiktoken] to count OpenAI models with tiktoken's o200k_base)")
    print("")
    print("Input cost of sending this as one request (output not included):")
    w = max(len(m["id"]) for m, _, _, _ in rows) + 2
    for m, n, how, e in rows:
        per = " (peak)" if e.period == "peak" else ""
        print("  %-*s %12s  %-10s %s%s" % (w, m["id"], tok(n), how, money(e.total, e.currency), per))
    print("")
    print("Counts for Claude, Gemini, DeepSeek and other non-OpenAI models are approximate.")
    _warn_stale([r[3] for r in rows])
    if _link_enabled(args):
        model = args.model or rows[0][0]["id"]
        n = c.o200k if (c.o200k is not None and get_model(model)[0]["provider"] == "OpenAI") else c.approx
        mrow = [r for r in rows if r[0]["id"] == get_model(model)[0]["id"]]
        _print_link(model, mrow[0][3].currency if mrow else site_currency(model), share_link(model, n, 0, 1, "month", 0))
    return 0


# ------------------------------------------------------------------ models / show

def cmd_models(args: argparse.Namespace) -> int:
    ms = list_models(args.provider)
    if args.json:
        print(json.dumps(ms, indent=2, ensure_ascii=False))
        return 0
    info = data_info()
    print("%-24s %-14s %-9s %-4s %10s %10s %11s  %s" % ("id", "provider", "period", "cur", "in/1M", "out/1M",
                                                       "cache/1M", "checked"))
    for m in ms:
        for p in m["prices"]:
            if args.currency and p["currency"] != args.currency.upper():
                continue
            cr = "-" if p.get("cache_read") is None else "%g" % p["cache_read"]
            print("%-24s %-14s %-9s %-4s %10g %10g %11s  %s" % (m["id"], m["provider"][:14], p["period"] or "",
                                                                p["currency"], p["input"], p["output"], cr,
                                                                p["checked_at"]))
    print("")
    print("%d models. Prices per 1M tokens from official provider pages, checked %s to %s." % (
        len(ms), info["oldest_checked_at"], info["newest_checked_at"]))
    print("Source URL per price: tokenhubs show <model>")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    m, _ = get_model(args.model)
    if args.json:
        print(json.dumps(m, indent=2, ensure_ascii=False))
        return 0
    print("%s (%s), id %s" % (m["name"], m["provider"], m["id"]))
    if m.get("aliases"):
        print("  also matches: %s" % ", ".join(m["aliases"]))
    for p in m["prices"]:
        cr = "" if p.get("cache_read") is None else ", cache read %g" % p["cache_read"]
        print("  %s%s: in %g, out %g%s per 1M" % (p["currency"], " " + p["period"] if p["period"] else "",
                                                 p["input"], p["output"], cr))
        print("    %s, checked %s: %s" % (p["source_type"], p["checked_at"], p["source_url"]))
        if p.get("note"):
            print("    note: %s" % p["note"])
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="tokenhubs", description="Offline LLM API cost estimates from dated official list prices.")
    ap.add_argument("--version", action="version", version="tokenhubs " + __version__)
    sub = ap.add_subparsers(dest="cmd")

    def common(p: argparse.ArgumentParser, link: bool = True) -> None:
        p.add_argument("--json", action="store_true", help="machine-readable output")
        p.add_argument("--currency", help="USD or CNY (default: USD if the provider publishes it)")
        if link:
            p.add_argument("--no-link", action="store_true", help="do not print the tokenhubs.dev link "
                           "(also: TOKENHUBS_NO_LINK=1; it is only printed to a terminal)")

    e = sub.add_parser("est", help="estimate a monthly bill (same inputs as tokenhubs.dev share links)")
    e.add_argument("--model", "-m")
    e.add_argument("--in", dest="input", type=float, help="input tokens per request (default 8000)")
    e.add_argument("--out", dest="output", type=float, help="output tokens per request (default 1500)")
    e.add_argument("--vol", type=float, help="number of requests per --unit (default 3000)")
    e.add_argument("--unit", choices=["day", "month"], help="volume unit (default month; day = x30)")
    e.add_argument("--cache", type=float, help="percent of input tokens that are cache hits, 0-100 (default 0)")
    e.add_argument("--period", choices=["peak", "offpeak"], help="for peak/off-peak models (default: show both)")
    e.add_argument("--url", help="read the inputs from a tokenhubs.dev share link")
    common(e)
    e.set_defaults(func=cmd_est)

    r = sub.add_parser("reprice", help="price the usage in a JSONL log at other models")
    r.add_argument("files", nargs="+", help="JSONL files (one API response or usage object per line), or - for stdin")
    r.add_argument("--to", required=True, help="comma-separated model ids")
    r.add_argument("--period", choices=["peak", "offpeak"], help="for peak/off-peak models (default: show both)")
    r.add_argument("--days", type=float, help="the log covers this many days; project to a 30-day month")
    common(r)
    r.set_defaults(func=cmd_reprice)

    c = sub.add_parser("count", help="count tokens in a file, directory or stdin and show the input cost per model")
    c.add_argument("path", help="file, directory, or - for stdin")
    c.add_argument("--provider", help="only models from this provider")
    c.add_argument("--model", "-m", help="model used for the tokenhubs.dev link (default: first listed)")
    c.add_argument("--no-tiktoken", action="store_true", help="use the approximate counter even if tiktoken is installed")
    common(c)
    c.set_defaults(func=cmd_count)

    ml = sub.add_parser("models", help="list models and prices")
    ml.add_argument("--provider")
    common(ml, link=False)
    ml.set_defaults(func=cmd_models)

    sub.add_parser("mcp", help="run the MCP server over stdio (for Claude Code, Cursor, Codex)")

    s = sub.add_parser("show", help="prices, sources and check dates for one model")
    s.add_argument("model")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_show)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.cmd == "mcp":
        from .mcp import serve
        return serve()
    if not getattr(args, "func", None):
        ap.print_help()
        return 0
    try:
        return args.func(args)
    except (UnknownModelError, ValueError, OSError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
