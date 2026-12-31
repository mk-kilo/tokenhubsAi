"""Pricing math, usage parsing and share links. Standard library only, no network access."""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import quote

from .schedule import apply_scheduled_model, apply_scheduled_price, utc_today

_DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "prices.json")
_DATA: Optional[Dict[str, Any]] = None

SITE_BASE = "https://tokenhubs.dev/"
SITE_MAX_CACHE_PCT = 90  # the tokenhubs.dev slider stops at 90% and moves in 5% steps
STALE_DAYS = 30
MTOK = 1_000_000


class UnknownModelError(KeyError):
    """Raised when a model id is not in the bundled price data."""

    def __str__(self) -> str:  # KeyError would print the repr
        return str(self.args[0]) if self.args else "unknown model"


def _load() -> Dict[str, Any]:
    global _DATA
    if _DATA is None:
        with open(_DATA_PATH, encoding="utf-8") as f:
            _DATA = json.load(f)
    return _DATA


def _norm(name: str) -> str:
    """Normalise a model name for matching: lower case, no provider prefix, '.' and '_' -> '-'."""
    n = name.strip().lower()
    if "/" in n:
        n = n.rsplit("/", 1)[1]
    return re.sub(r"[._\s]+", "-", n)


def _index() -> Dict[str, Tuple[Dict[str, Any], Optional[str]]]:
    idx: Dict[str, Tuple[Dict[str, Any], Optional[str]]] = {}
    for m in _load()["models"]:
        idx[_norm(m["id"])] = (m, None)
        for a in m.get("aliases", []):
            mm = re.match(r"^(.*)-(peak|offpeak)$", a)
            idx[_norm(a)] = (m, mm.group(2) if mm and mm.group(1) == m["id"] else None)
    return idx


def get_model(name: str) -> Tuple[Dict[str, Any], Optional[str]]:
    """Return (model record, period implied by the name or None). Raises UnknownModelError.

    Prices on the returned record are the rates in effect on today's UTC date.
    """
    hit = _index().get(_norm(name))
    if hit is None:
        raise UnknownModelError("unknown model %r (run `tokenhubs models` to list ids)" % name)
    model, implied = hit
    return apply_scheduled_model(model), implied


def list_models(provider: Optional[str] = None) -> List[Dict[str, Any]]:
    ms = _load()["models"]
    if provider:
        p = provider.lower()
        ms = [m for m in ms if p in m["provider"].lower()]
    return [apply_scheduled_model(m) for m in ms]


def data_info() -> Dict[str, Any]:
    d = _load()
    return {
        "schema_version": d["schema_version"],
        "unit": d["unit"],
        "oldest_checked_at": d["oldest_checked_at"],
        "newest_checked_at": d["newest_checked_at"],
        "generated_from": d["generated_from"],
        "models": len(d["models"]),
    }


def _today() -> _dt.date:
    return utc_today()  # UTC, same calendar day as tokenhubs.dev and the MCP server


def _pick_price(model: Dict[str, Any], period: Optional[str], currency: Optional[str]) -> Dict[str, Any]:
    prices = model["prices"]
    if currency:
        c = currency.upper()
        prices = [p for p in prices if p["currency"] == c]
        if not prices:
            raise ValueError("%s has no official %s price in the data (available: %s)" % (
                model["id"], c, ", ".join(model["currencies"])))
    else:
        first = model["currencies"][0]  # USD when the provider publishes USD, else its own currency
        prices = [p for p in prices if p["currency"] == first]
    if model.get("periods"):
        want = period or "peak"
        if want not in model["periods"]:
            raise ValueError("%s period must be one of %s" % (model["id"], ", ".join(model["periods"])))
        prices = [p for p in prices if p["period"] == want]
    elif period:
        raise ValueError("%s has a single price; it has no peak/off-peak periods" % model["id"])
    return apply_scheduled_price(model["id"], prices[0])


@dataclass
class Estimate:
    model: str
    name: str
    provider: str
    currency: str
    period: Optional[str]
    requests: float
    input_tokens: float          # uncached input tokens billed at the input price
    cache_read_tokens: float     # input tokens billed at the cache-read price
    output_tokens: float
    input_cost: float
    cache_read_cost: float
    output_cost: float
    price: Dict[str, Any]
    notes: List[str] = field(default_factory=list)

    @property
    def total(self) -> float:
        return self.input_cost + self.cache_read_cost + self.output_cost

    @property
    def checked_at(self) -> str:
        return self.price["checked_at"]

    @property
    def source_url(self) -> str:
        return self.price["source_url"]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model": self.model, "name": self.name, "provider": self.provider, "currency": self.currency,
            "period": self.period, "requests": self.requests, "input_tokens": self.input_tokens,
            "cache_read_tokens": self.cache_read_tokens, "output_tokens": self.output_tokens,
            "input_cost": self.input_cost, "cache_read_cost": self.cache_read_cost, "output_cost": self.output_cost,
            "total": self.total,
            "price_per_mtok": {k: self.price[k] for k in ("input", "output", "cache_read")},
            "source_url": self.price["source_url"], "source_type": self.price["source_type"],
            "checked_at": self.price["checked_at"], "price_note": self.price.get("note", ""), "notes": self.notes,
        }


def _cost(model: Dict[str, Any], price: Dict[str, Any], requests: float, uncached_in: float, cache_read: float,
          out: float, notes: Optional[List[str]] = None) -> Estimate:
    notes = list(notes or [])
    cr_price = price.get("cache_read")
    if cr_price is None:
        cr_price = price["input"]
        if cache_read:
            notes.append("no cache-read price in the data; cached tokens billed at the input price")
    return Estimate(
        model=model["id"], name=model["name"], provider=model["provider"], currency=price["currency"],
        period=price.get("period"), requests=requests, input_tokens=uncached_in, cache_read_tokens=cache_read,
        output_tokens=out,
        input_cost=uncached_in / MTOK * price["input"],
        cache_read_cost=cache_read / MTOK * cr_price,
        output_cost=out / MTOK * price["output"],
        price=price, notes=notes,
    )


def estimate(model: str, input_tokens: float, output_tokens: float, requests: float, cache_hit: float = 0.0,
             *, period: Optional[str] = None, currency: Optional[str] = None) -> Estimate:
    """Cost of `requests` calls, each with `input_tokens` in and `output_tokens` out.

    cache_hit is the share of input tokens served from the prompt cache (0.0-1.0), billed at the
    cache-read price; the rest is billed at the input price (same formula as tokenhubs.dev).
    For models with peak/off-peak prices (DeepSeek), period defaults to "peak".
    currency defaults to USD where the provider publishes USD, otherwise the provider's own currency.
    """
    for label, v in (("input_tokens", input_tokens), ("output_tokens", output_tokens), ("requests", requests)):
        if v < 0:
            raise ValueError("%s must be >= 0" % label)
    if not 0.0 <= cache_hit <= 1.0:
        raise ValueError("cache_hit must be between 0.0 and 1.0 (a share, not a percent)")
    m, implied = get_model(model)
    p = _pick_price(m, period or implied, currency)
    total_in = input_tokens * requests
    return _cost(m, p, requests, total_in * (1 - cache_hit), total_in * cache_hit, output_tokens * requests)


# ---------------------------------------------------------------- usage parsing

@dataclass
class UsageTotals:
    records: int = 0
    skipped: int = 0
    input_tokens: int = 0         # uncached input
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0   # Anthropic cache_creation_input_tokens (billed at the input price, see notes)
    output_tokens: int = 0
    by_model: Dict[str, Dict[str, int]] = field(default_factory=dict)

    @property
    def all_input_tokens(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens


def _int(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 0
    return int(v)


def parse_usage(record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Normalise one record to {model, input, cache_read, cache_write, output}; None if no usage is found.

    Accepts a full API response ({"model": ..., "usage": {...}}) or a bare usage object, in these shapes:
      OpenAI Chat Completions: prompt_tokens, completion_tokens, prompt_tokens_details.cached_tokens
                               (prompt_tokens includes the cached tokens)
      OpenAI Responses:        input_tokens, output_tokens, input_tokens_details.cached_tokens
                               (input_tokens includes the cached tokens)
      Anthropic Messages:      input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens
                               (input_tokens excludes both cache fields)
    """
    if not isinstance(record, dict):
        return None
    u = record.get("usage") if isinstance(record.get("usage"), dict) else record
    model = record.get("model") if isinstance(record.get("model"), str) else None
    if "prompt_tokens" in u or "completion_tokens" in u:
        cached = _int((u.get("prompt_tokens_details") or {}).get("cached_tokens"))
        prompt = _int(u.get("prompt_tokens"))
        return {"model": model, "input": max(prompt - cached, 0), "cache_read": min(cached, prompt),
                "cache_write": 0, "output": _int(u.get("completion_tokens")), "format": "openai-chat"}
    if "input_tokens" in u or "output_tokens" in u:
        if "cache_read_input_tokens" in u or "cache_creation_input_tokens" in u:
            return {"model": model, "input": _int(u.get("input_tokens")), "cache_read": _int(u.get("cache_read_input_tokens")),
                    "cache_write": _int(u.get("cache_creation_input_tokens")), "output": _int(u.get("output_tokens")),
                    "format": "anthropic"}
        cached = _int((u.get("input_tokens_details") or {}).get("cached_tokens"))
        inp = _int(u.get("input_tokens"))
        return {"model": model, "input": max(inp - cached, 0), "cache_read": min(cached, inp), "cache_write": 0,
                "output": _int(u.get("output_tokens")),
                "format": "openai-responses" if "input_tokens_details" in u else "input/output"}
    return None


def total_usage(records: Iterable[Any]) -> UsageTotals:
    t = UsageTotals()
    for r in records:
        p = parse_usage(r)
        if p is None:
            t.skipped += 1
            continue
        t.records += 1
        t.input_tokens += p["input"]
        t.cache_read_tokens += p["cache_read"]
        t.cache_write_tokens += p["cache_write"]
        t.output_tokens += p["output"]
        key = p["model"] or ""
        b = t.by_model.setdefault(key, {"records": 0, "input": 0, "cache_read": 0, "cache_write": 0, "output": 0})
        b["records"] += 1
        for k in ("input", "cache_read", "cache_write", "output"):
            b[k] += p[k]
    return t


@dataclass
class RepriceResult:
    usage: UsageTotals
    rows: List[Estimate]                       # one per target model (and per period for peak/off-peak models)
    original: List[Estimate]                   # cost at the models named in the records, where known
    unpriced_models: Dict[str, int]            # model names in the records that are not in the data -> record count

    def to_dict(self) -> Dict[str, Any]:
        u = self.usage
        return {
            "usage": {"records": u.records, "skipped": u.skipped, "input_tokens": u.input_tokens,
                      "cache_read_tokens": u.cache_read_tokens, "cache_write_tokens": u.cache_write_tokens,
                      "output_tokens": u.output_tokens},
            "original": [e.to_dict() for e in self.original],
            "targets": [e.to_dict() for e in self.rows],
            "unpriced_models": self.unpriced_models,
        }


def _usage_estimate(m: Dict[str, Any], p: Dict[str, Any], records: int, inp: int, cr: int, cw: int, out: int) -> Estimate:
    notes = []
    if cw:
        notes.append("%d cache-write tokens billed at the base input price; any cache-write premium is not in the data" % cw)
    return _cost(m, p, records, inp + cw, cr, out, notes)


def reprice(usage_records: Iterable[Any], to_models: Sequence[str], *, period: Optional[str] = None,
            currency: Optional[str] = None) -> RepriceResult:
    """Price the token usage in `usage_records` at each model in `to_models`.

    usage_records: iterable of dicts (API responses or usage objects, see parse_usage).
    For peak/off-peak models, both periods are returned unless `period` is given.
    """
    records = list(usage_records)
    t = total_usage(records)
    targets = []
    for name in to_models:
        m, implied = get_model(name)
        want = period or implied
        if m.get("periods"):
            periods: List[Optional[str]] = [want] if want else list(m["periods"])
        else:
            periods = [None]
        for per in periods:
            p = _pick_price(m, per, currency)
            targets.append(_usage_estimate(m, p, t.records, t.input_tokens, t.cache_read_tokens,
                                           t.cache_write_tokens, t.output_tokens))
    original: List[Estimate] = []
    unpriced: Dict[str, int] = {}
    for name, b in t.by_model.items():
        if not name:
            continue
        try:
            m, implied = get_model(name)
            p = _pick_price(m, (period or implied) if m.get("periods") else None,
                            currency if currency and currency.upper() in m["currencies"] else None)
        except (UnknownModelError, ValueError):
            unpriced[name] = b["records"]
            continue
        original.append(_usage_estimate(m, p, b["records"], b["input"], b["cache_read"], b["cache_write"], b["output"]))
    return RepriceResult(usage=t, rows=targets, original=original, unpriced_models=unpriced)


def read_jsonl(path: str) -> List[Any]:
    """Read a JSONL file (one JSON object per line) or a JSON array file. Bad lines are kept as None."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    s = text.lstrip()
    if s.startswith("["):
        return list(json.loads(s))
    out: List[Any] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append(None)
    return out


# ---------------------------------------------------------------- staleness and links

def stale_prices(estimates: Iterable[Estimate], days: int = STALE_DAYS) -> List[Tuple[str, str, int]]:
    """(model, checked_at, age in days) for every price older than `days`."""
    today = _today()
    seen = set()
    out = []
    for e in estimates:
        key = (e.model, e.checked_at)
        if key in seen:
            continue
        seen.add(key)
        age = (today - _dt.date.fromisoformat(e.checked_at)).days
        if age > days:
            out.append((e.model, e.checked_at, age))
    return out


def _site_num(v: float) -> str:
    v = max(0.0, float(v))
    return str(int(round(v))) if abs(v - round(v)) < 1e-9 or v >= 1000 else ("%.6f" % v).rstrip("0").rstrip(".")


def site_cache_pct(cache_pct: float) -> int:
    """The cache value tokenhubs.dev will actually apply: capped at 90 and snapped to 5% steps."""
    return int(min(SITE_MAX_CACHE_PCT, round(max(0.0, cache_pct) / 5) * 5))


def site_currency(model: str) -> str:
    """The currency tokenhubs.dev shows for this model (USD when the provider publishes USD, else its own)."""
    m, _ = get_model(model)
    return m["currencies"][0]


def share_link(model: str, input_tokens: float, output_tokens: float, volume: float, unit: str = "month",
               cache_pct: float = 0, *, period: Optional[str] = None, utm_source: str = "cli") -> str:
    """A tokenhubs.dev link that opens the calculator with this workload.

    Uses the calculator's own model id (e.g. claude-sonnet-5-5, deepseek-flash-offpeak), which the site
    accepts in ?model=. The site recomputes with the prices it lists when the link is opened.
    """
    m, implied = get_model(model)
    per = period or implied or ("peak" if m.get("periods") else None)
    sid = m["site_ids"].get(per or "default") or m["site_ids"].get("default") or next(iter(m["site_ids"].values()))
    if unit not in ("day", "month"):
        raise ValueError("unit must be 'day' or 'month'")
    parts = [("model", sid), ("in", _site_num(input_tokens)), ("out", _site_num(output_tokens)),
             ("vol", _site_num(volume)), ("unit", unit), ("cache", str(site_cache_pct(cache_pct))),
             ("utm_source", utm_source)]
    return SITE_BASE + "?" + "&".join("%s=%s" % (k, quote(v, safe="/")) for k, v in parts)
