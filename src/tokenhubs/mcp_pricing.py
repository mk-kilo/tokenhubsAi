"""Cost estimates for the MCP server, priced like the tokenhubs.dev calculator.

Standard library only, no network access. Prices come from the bundled snapshot
data/mcp_prices.json, which is generated from the tokenhubs.dev calculator data
(scripts/build_mcp_data.py). Every result is based on bundled published official
list prices: not live quotes, not measured or benchmarked.
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

from .schedule import (FLASH_ID, GEMINI_4_IDS, GEMINI_4_MIN_INPUT, GEMINI_4_WRITE_DATE,
                       GEMINI_4_WRITE_MULTIPLIER, flash_note, flash_rates, flash_schedule, usd, utc_today)

_DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "mcp_prices.json")
_DATA: Optional[Dict[str, Any]] = None

SITE_BASE = "https://tokenhubs.dev/"
SITE_MAX_CACHE_PCT = 100  # tokenhubs.dev snaps cache to 5% steps and allows 0-100
MTOK = 1_000_000
BASIS = ("Based on bundled published official list prices (the prices shown by the tokenhubs.dev calculator). "
         "Not live quotes, not measured or benchmarked. Estimates, not invoices.")

DEFAULT_COMPARE = ["claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5", "gpt-5.5", "gpt-6.2-sol",
                   "gemini-4-hydrogen", "gemini-3.8-flash", "deepseek-flash-peak"]

_ALIASES = {
    "deepseek-flash": "deepseek-flash-peak",
    "deepseek-v4-flash": "deepseek-flash-peak",
    "deepseek-v4.1-flash": "deepseek-flash-peak",
    "deepseek-v4-pro": "deepseek-v4-pro-peak",
    "deepseek-v4-pro-0813": "deepseek-v4-pro-peak",
}


class McpInputError(ValueError):
    """Invalid tool argument."""


def _load() -> Dict[str, Any]:
    global _DATA
    if _DATA is None:
        with open(_DATA_PATH, encoding="utf-8") as f:
            _DATA = json.load(f)
    return _DATA


def _norm(name: str) -> str:
    n = str(name).strip().lower()
    if "/" in n:
        n = n.rsplit("/", 1)[1]
    return re.sub(r"[._\s]+", "-", n)


def _index() -> Dict[str, Dict[str, Any]]:
    idx: Dict[str, Dict[str, Any]] = {}
    for m in _load()["models"]:
        idx[_norm(m["id"])] = m
        idx.setdefault(_norm(m["name"]), m)
    for a, target in _ALIASES.items():
        if _norm(target) in idx:
            idx.setdefault(_norm(a), idx[_norm(target)])
    return idx


def resolve(name: Any) -> Dict[str, Any]:
    if not isinstance(name, str) or not name.strip():
        raise McpInputError("model must be a non-empty string")
    m = _index().get(_norm(name))
    if m is None:
        ids = ", ".join(x["id"] for x in _load()["models"])
        raise McpInputError("unknown model %r; known ids: %s" % (name, ids))
    return m


def _today() -> _dt.date:
    return utc_today()


def resolve_date(effective_date: Any) -> Tuple[str, _dt.date]:
    """Return (label, date). 'current' (default) uses today's UTC date, like the site."""
    if effective_date is None or effective_date == "" or effective_date == "current":
        return "current", _today()
    if not isinstance(effective_date, str):
        raise McpInputError("effective_date must be 'current', 'YYYY-MM' or 'YYYY-MM-DD'")
    s = effective_date.strip().lower()
    if s == "current":
        return "current", _today()
    if re.fullmatch(r"\d{4}-\d{2}", s):
        s += "-01"
    try:
        return effective_date, _dt.date.fromisoformat(s)
    except ValueError:
        raise McpInputError("effective_date must be 'current', 'YYYY-MM' or 'YYYY-MM-DD', got %r" % effective_date)


def _num(args: Dict[str, Any], key: str, default: float, *, minimum: float = 0.0,
         maximum: Optional[float] = None) -> float:
    v = args.get(key, default)
    if v is None:
        v = default
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise McpInputError("%s must be a number" % key)
    if v < minimum or (maximum is not None and v > maximum):
        rng = ">= %g" % minimum if maximum is None else "between %g and %g" % (minimum, maximum)
        raise McpInputError("%s must be %s" % (key, rng))
    return float(v)


def _bool(args: Dict[str, Any], key: str, default: bool = False) -> bool:
    v = args.get(key, default)
    if v is None:
        return default
    if not isinstance(v, bool):
        raise McpInputError("%s must be true or false" % key)
    return v


def parse_workload(args: Dict[str, Any]) -> Dict[str, Any]:
    inp = _num(args, "input_tokens_per_req", 8000)
    out = _num(args, "output_tokens_per_req", 1500)
    vol = _num(args, "volume", 3000)
    unit = args.get("unit") or "month"
    if unit not in ("day", "month"):
        raise McpInputError("unit must be 'day' or 'month'")
    read = _num(args, "cache_read_pct", 0, maximum=100)
    write = _num(args, "cache_write_pct", 0, maximum=100)
    if read + write > 100 + 1e-9:
        raise McpInputError("cache_read_pct + cache_write_pct cannot exceed 100")
    batch = _bool(args, "batch", False)
    tier = args.get("tier") or "auto"
    if isinstance(tier, str):
        tier = tier.strip().lower()
    if tier not in ("auto", "standard", "long"):
        raise McpInputError("tier must be 'auto', 'standard' or 'long'")
    label, day = resolve_date(args.get("effective_date"))
    monthly = vol * 30 if unit == "day" else vol
    return {"input_tokens_per_req": inp, "output_tokens_per_req": out, "volume": vol, "unit": unit,
            "monthly_requests": monthly, "cache_read_pct": read, "cache_write_pct": write, "batch": batch,
            "tier": tier, "effective_date": label, "price_date": day.isoformat()}


def _rates(m: Dict[str, Any], w: Dict[str, Any], notes: List[str]) -> Dict[str, Any]:
    inp, out, cr = m["input"], m["output"], m.get("cache_read")
    if m["id"] == FLASH_ID:
        r = flash_rates(_dt.date.fromisoformat(w["price_date"]))
        inp, out, cr = r["input"], r["output"], r["cache_read"]
    long_applied = False
    lg = m.get("long")
    if lg:
        t = w["input_tokens_per_req"]
        long_by_tokens = (t >= lg["th"]) if lg.get("ge") else (t > lg["th"])
        tier = w.get("tier") or "auto"
        # Same rule as tokenhubs.dev: auto uses the prompt length; standard/long force the tier.
        if tier == "long" or (tier != "standard" and long_by_tokens):
            inp, out = lg["in"], lg["out"]
            cr = lg["cached"] if lg.get("cached") is not None else cr
            long_applied = True
    batch_applied = False
    if w["batch"]:
        if m.get("batch") is not None:
            f = m["batch"]
            inp, out = inp * f, out * f
            cr = None if cr is None else cr * f
            batch_applied = True
        else:
            notes.append("%s: no official Batch price is applied%s; standard rates kept" % (
                m["id"], (" (" + m["batch_note"] + ")") if m.get("batch_note") else ""))
    if cr is None:
        cr = inp
        if w["cache_read_pct"]:
            notes.append("%s: no cache-read price is published; cached input is billed at the input rate" % m["id"])
    return {"input": inp, "output": out, "cache_read": cr, "long": long_applied, "batch": batch_applied}


def _site_num(v: float) -> str:
    return str(int(round(v))) if abs(v - round(v)) < 1e-9 or v >= 1000 else ("%.6f" % v).rstrip("0").rstrip(".")


def site_cache_pct(cache_pct: float) -> int:
    """Cache percent tokenhubs.dev applies: nearest 5% (JS Math.round), capped at 100."""
    cache = min(float(SITE_MAX_CACHE_PCT), max(0.0, float(cache_pct)))
    return int(min(SITE_MAX_CACHE_PCT, math.floor(cache / 5.0 + 0.5) * 5))


def calculator_url(model_id: str, w: Dict[str, Any]) -> Tuple[str, List[str]]:
    """tokenhubs.dev share link for this workload.

    Query params match the live calculator: model, in, out, vol, unit, cache, and
    optionally batch=1 and tier=standard|long. Workload values are always written
    because the site's page defaults (1500 in / 400 out / 500 per day) differ from
    the MCP defaults, so omitting them would open a different calculation.
    batch and tier are omitted when unset or left at the site default.
    """
    notes: List[str] = []
    cache = w["cache_read_pct"]
    snapped = site_cache_pct(cache)
    if snapped != cache:
        notes.append("tokenhubs.dev snaps the cache share to 5%% steps, so the link opens with cache=%d" % snapped)
    parts = [("model", model_id), ("in", _site_num(w["input_tokens_per_req"])),
             ("out", _site_num(w["output_tokens_per_req"])), ("vol", _site_num(w["volume"])),
             ("unit", w["unit"]), ("cache", str(snapped))]
    if w.get("batch"):
        parts.append(("batch", "1"))
    tier = w.get("tier") or "auto"
    if tier in ("standard", "long"):
        parts.append(("tier", tier))
    return SITE_BASE + "?" + "&".join("%s=%s" % (k, quote(v, safe="/")) for k, v in parts), notes


def _r(v: float) -> float:
    return round(v, 6)


def price(m: Dict[str, Any], w: Dict[str, Any]) -> Dict[str, Any]:
    notes: List[str] = []
    rates = _rates(m, w, notes)
    reqs = w["monthly_requests"]
    total_in = reqs * w["input_tokens_per_req"]
    read_tok = total_in * w["cache_read_pct"] / 100
    write_tok = total_in * w["cache_write_pct"] / 100
    plain_tok = max(0.0, total_in - read_tok - write_tok)
    out_tok = reqs * w["output_tokens_per_req"]

    write_rate = rates["input"]
    write_kind = "ordinary input rate"
    if write_tok:
        if m["id"] in GEMINI_4_IDS:
            if w["price_date"] < GEMINI_4_WRITE_DATE:
                notes.append("%s: before %s cache writes pay the ordinary input rate" % (m["id"], GEMINI_4_WRITE_DATE))
            elif rates["batch"]:
                notes.append("%s: Batch is exempt from paid cache writes for now; writes pay the Batch input rate" % m["id"])
            elif w["input_tokens_per_req"] < GEMINI_4_MIN_INPUT:
                notes.append("%s: below %d input tokens per request, implicit caching does not apply; writes pay the input rate"
                             % (m["id"], GEMINI_4_MIN_INPUT))
            else:
                write_rate = rates["input"] * GEMINI_4_WRITE_MULTIPLIER
                write_kind = "paid cache write (1.25x input, from %s)" % GEMINI_4_WRITE_DATE
        elif m["provider"] == "Anthropic":
            notes.append("%s: Anthropic bills cache writes at a premium (5-minute and 1-hour writes); this estimate "
                         "bills the cache_write_pct share at the base input rate, so it is a lower bound" % m["id"])
        else:
            notes.append("%s: cache writes billed at the base input rate" % m["id"])
    elif m["id"] in GEMINI_4_IDS and w["price_date"] >= GEMINI_4_WRITE_DATE and not rates["batch"]:
        notes.append("%s: from %s eligible Standard cache writes cost 1.25x the input price; pass cache_write_pct "
                     "(share of input tokens newly written) to include them. A cache miss alone is not a write"
                     % (m["id"], GEMINI_4_WRITE_DATE))

    costs = {
        "uncached_input": plain_tok / MTOK * rates["input"],
        "cache_read": read_tok / MTOK * rates["cache_read"],
        "cache_write": write_tok / MTOK * write_rate,
        "output": out_tok / MTOK * rates["output"],
    }
    total = sum(costs.values())
    url, url_notes = calculator_url(m["id"], w)
    notes.extend(url_notes)
    if w["cache_write_pct"]:
        notes.append("the tokenhubs.dev main calculator excludes cache-write charges, so the link shows the estimate without them")
    if m["id"] == "gemini-3.8-flash":
        notes.append("the tokenhubs.dev calculator shows the Gemini 3.8 Flash price in effect on the day the link is opened")
    return {
        "model": m["id"], "name": m["name"], "provider": m["provider"], "currency": m["currency"],
        "price_date": w["price_date"],
        "rates_per_mtok": {"input": _r(rates["input"]), "cache_read": _r(rates["cache_read"]),
                           "cache_write": _r(write_rate), "output": _r(rates["output"])},
        "cache_write_rate_basis": write_kind,
        "long_context_tier_applied": rates["long"],
        "batch_applied": rates["batch"],
        "monthly_tokens": {"uncached_input": _r(plain_tok), "cache_read": _r(read_tok),
                           "cache_write": _r(write_tok), "output": _r(out_tok)},
        "monthly_cost": {k: _r(v) for k, v in costs.items()},
        "monthly_total": _r(total),
        "source_url": m["source_url"], "checked_at": m["checked_at"],
        "price_note": (flash_note(_dt.date.fromisoformat(w["price_date"]), m.get("note", ""))
                       if m["id"] == FLASH_ID else m.get("note", "")),
        "calculator_url": url,
        "notes": notes,
    }


def _workload_out(w: Dict[str, Any]) -> Dict[str, Any]:
    return {k: w[k] for k in ("input_tokens_per_req", "output_tokens_per_req", "volume", "unit", "monthly_requests",
                              "cache_read_pct", "cache_write_pct", "batch", "tier", "effective_date", "price_date")} | {
        "month_definition": "a day volume is multiplied by 30, as on tokenhubs.dev"}


def estimate_monthly_cost(args: Dict[str, Any]) -> Dict[str, Any]:
    m = resolve(args.get("model"))
    w = parse_workload(args)
    res = price(m, w)
    return {"basis": BASIS, "workload": _workload_out(w), **res, "verification_url": res["calculator_url"]}


def compare_models(args: Dict[str, Any]) -> Dict[str, Any]:
    models = args.get("models")
    if models is None or models == []:
        models = list(DEFAULT_COMPARE)
        defaulted = True
    else:
        defaulted = False
        if isinstance(models, str):
            models = [x.strip() for x in models.split(",") if x.strip()]
        if not isinstance(models, list) or not all(isinstance(x, str) for x in models):
            raise McpInputError("models must be a list of model ids")
        if len(models) > 40:
            raise McpInputError("models: at most 40 entries")
    w = parse_workload(args)
    seen = set()
    rows = []
    for name in models:
        m = resolve(name)
        if m["id"] in seen:
            continue
        seen.add(m["id"])
        rows.append(price(m, w))
    usd = sorted([r for r in rows if r["currency"] == "USD"], key=lambda r: r["monthly_total"])
    other = sorted([r for r in rows if r["currency"] != "USD"], key=lambda r: (r["currency"], r["monthly_total"]))
    ranked = []
    for i, r in enumerate(usd, 1):
        ranked.append({"rank": i, **r})
    for r in other:
        ranked.append({"rank": None, **r,
                       "notes": r["notes"] + ["listed in %s; not ranked against USD models (no exchange rate applied)"
                                              % r["currency"]]})
    out: Dict[str, Any] = {"basis": BASIS, "workload": _workload_out(w),
                           "default_models_used": defaulted, "ranked_by": "monthly_total, lowest first (USD models)",
                           "results": ranked}
    if usd:
        best = usd[0]["monthly_total"]
        for r in ranked:
            if r["currency"] == "USD":
                r["vs_lowest_usd"] = _r(r["monthly_total"] - best)
    # One workload link is enough to compare: tokenhubs.dev shows every model for the same inputs.
    verify_model = (usd[0]["model"] if usd else (ranked[0]["model"] if ranked else None))
    if verify_model:
        out["verification_url"] = calculator_url(verify_model, w)[0]
    return out


def list_models(args: Dict[str, Any]) -> Dict[str, Any]:
    provider = args.get("provider")
    if provider is not None and not isinstance(provider, str):
        raise McpInputError("provider must be a string")
    rows = []
    day = _today()
    for m in _load()["models"]:
        if provider and provider.lower() not in m["provider"].lower():
            continue
        inp, out, cr = m["input"], m["output"], m.get("cache_read")
        if m["id"] == FLASH_ID:
            rates = flash_rates(day)
            inp, out, cr = rates["input"], rates["output"], rates["cache_read"]
        rows.append({"id": m["id"], "name": m["name"], "provider": m["provider"], "currency": m["currency"],
                     "input": inp, "output": out, "cache_read": cr,
                     "batch_multiplier": m.get("batch"), "checked_at": m["checked_at"], "source_url": m["source_url"]})
    sched = flash_schedule()
    before, after = sched["before"], sched["from_change_date"]
    if day.isoformat() >= sched["change_date"]:
        flash_change = ("gemini-3.8-flash: %s/%s from %s (was %s/%s through the day before)" % (
            usd(after["in"]), usd(after["out"]), sched["change_date"], usd(before["in"]), usd(before["out"])))
    else:
        flash_change = ("gemini-3.8-flash: %s/%s through the day before %s, %s/%s from %s" % (
            usd(before["in"]), usd(before["out"]), sched["change_date"],
            usd(after["in"]), usd(after["out"]), sched["change_date"]))
    dated = [flash_change,
             "gemini-4-carbon/neon/hydrogen: eligible Standard cache writes cost 1.25x input from %s"
             % GEMINI_4_WRITE_DATE]
    return {"basis": BASIS, "unit": "per 1M tokens", "count": len(rows), "models": rows,
            "price_date": day.isoformat(), "dated_changes": dated}
