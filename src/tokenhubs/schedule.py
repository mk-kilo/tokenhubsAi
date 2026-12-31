"""Scheduled list-price changes shared by the CLI and the MCP server.

Standard library only. Dates are UTC calendar dates, matching tokenhubs.dev
(`new Date().toISOString().slice(0, 10)`). TOKENHUBS_TODAY overrides today for
tests and reproducible output.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
from typing import Any, Dict, Optional

FLASH_ID = "gemini-3.8-flash"
GEMINI_4_IDS = ("gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen")
GEMINI_4_WRITE_DATE = "2027-01-12"
GEMINI_4_WRITE_MULTIPLIER = 1.25
GEMINI_4_MIN_INPUT = 4096

_MCP_DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "mcp_prices.json")
_FLASH_SCHEDULE: Optional[Dict[str, Any]] = None


def utc_today() -> _dt.date:
    """Today's UTC date, or TOKENHUBS_TODAY when that env var is set."""
    env = os.environ.get("TOKENHUBS_TODAY")
    return _dt.date.fromisoformat(env) if env else _dt.datetime.now(_dt.timezone.utc).date()


def flash_schedule() -> Dict[str, Any]:
    """Gemini 3.8 Flash promo/regular rates from the bundled MCP snapshot (generated from the site)."""
    global _FLASH_SCHEDULE
    if _FLASH_SCHEDULE is None:
        with open(_MCP_DATA_PATH, encoding="utf-8") as f:
            _FLASH_SCHEDULE = json.load(f)["gemini_3_8_flash_schedule"]
    return _FLASH_SCHEDULE


def flash_change_date() -> str:
    return flash_schedule()["change_date"]


def flash_rates(day: Optional[_dt.date] = None) -> Dict[str, float]:
    """Effective Gemini 3.8 Flash rates per 1M tokens on `day` (default: UTC today)."""
    day = utc_today() if day is None else day
    sched = flash_schedule()
    row = sched["from_change_date"] if day.isoformat() >= sched["change_date"] else sched["before"]
    return {"input": row["in"], "output": row["out"], "cache_read": row["cache"]}


def usd(v: float) -> str:
    """Format a USD list price with at least two decimal places ($1.50, $0.075)."""
    text = ("%.4f" % float(v)).rstrip("0")
    if text.endswith("."):
        text += "00"
    elif len(text.split(".", 1)[1]) == 1:
        text += "0"
    return "$" + text


def flash_note(day: Optional[_dt.date] = None, stored_note: str = "") -> str:
    """Note for Gemini 3.8 Flash: upcoming-change text before the date, active-price text on/after."""
    day = utc_today() if day is None else day
    sched = flash_schedule()
    change = sched["change_date"]
    if day.isoformat() < change:
        return stored_note or (
            "Paid tier through the day before %s (%s/%s from %s)" % (
                change, usd(sched["from_change_date"]["in"]), usd(sched["from_change_date"]["out"]), change))
    before, after = sched["before"], sched["from_change_date"]
    return ("Paid tier from %s (%s/%s input/output, %s cache read per 1M). "
            "Through the day before, the paid tier was %s/%s/%s." % (
                change, usd(after["in"]), usd(after["out"]), usd(after["cache"]),
                usd(before["in"]), usd(before["out"]), usd(before["cache"])))


def apply_scheduled_price(model_id: str, price: Dict[str, Any],
                          day: Optional[_dt.date] = None) -> Dict[str, Any]:
    """Return a copy of `price` with any scheduled list-price change applied for `day`."""
    day = utc_today() if day is None else day
    out = dict(price)
    if model_id == FLASH_ID:
        rates = flash_rates(day)
        out["input"] = rates["input"]
        out["output"] = rates["output"]
        out["cache_read"] = rates["cache_read"]
        out["note"] = flash_note(day, price.get("note", ""))
    return out


def apply_scheduled_model(model: Dict[str, Any], day: Optional[_dt.date] = None) -> Dict[str, Any]:
    """Return a copy of a CLI model record with scheduled prices applied."""
    out = dict(model)
    if "aliases" in model:
        out["aliases"] = list(model["aliases"])
    if "site_ids" in model:
        out["site_ids"] = dict(model["site_ids"])
    if "periods" in model:
        out["periods"] = list(model["periods"])
    if "currencies" in model:
        out["currencies"] = list(model["currencies"])
    out["prices"] = [apply_scheduled_price(model["id"], p, day) for p in model["prices"]]
    return out
