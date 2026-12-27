"""Offline monthly budget check. No caller checkout, subprocess or network."""
import datetime
import json
import os
import re
import sys
from decimal import Decimal, getcontext
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Standalone release layout or the CLI repository's actions/budget directory.
ROOT = HERE if (HERE / "src").is_dir() else HERE.parents[1]
sys.path.insert(0, str(ROOT / "src"))
from tokenhubs import __version__, core  # noqa: E402

getcontext().prec = 60
LIMITS = {"gpt-5.4": 271999, "claude-haiku-5-5": 100000,
          "grok-4.7": 199999, "grok-4.3": 199999, "qwen-plus": 256000,
          "qwen-flash": 256000, "doubao-seed-2.1-turbo": 256000}


def number(value, label, places=0):
    pattern = r"[0-9]{1,12}"
    if places:
        pattern += r"(?:\.[0-9]{1,%d})?" % places
    if not re.fullmatch(pattern, value):
        raise ValueError("Invalid " + label + ". Use unsigned plain decimal notation.")
    return Decimal(value) if places else int(value)


def plain(value):
    return format(value.normalize(), "f")


def calculate(env):
    for key in ("TH_FAIL", "TH_LINK"):
        if env[key] not in ("true", "false"):
            raise ValueError("Flags must be true or false.")
    name = env["TH_MODEL"]
    model = next((m for m in core.list_models() if m["id"] == name), None)
    if model is None:
        raise ValueError("Unknown model. Use a canonical ID from tokenhubs models.")
    inp = number(env["TH_INPUT"], "input-tokens")
    out = number(env["TH_OUTPUT"], "output-tokens")
    count = number(env["TH_REQUESTS"], "requests")
    pct = number(env["TH_CACHE"], "cache-percent", 4)
    budget = number(env["TH_BUDGET"], "budget", 18)
    if not count or not (inp or out) or pct > 100 or (pct and not inp):
        raise ValueError("Check monthly volume, token counts and cache percentage (0–100).")
    if inp > LIMITS.get(name, 272000 if name.startswith("gpt-") else 1000000):
        raise ValueError("Input exceeds the supported base-price range.")
    period = env["TH_PERIOD"] or None
    if period not in (model["periods"] or [None]):
        raise ValueError("Use peak or offpeak for time-based models only. A period is mandatory there.")
    currency = env["TH_CURRENCY"]
    if currency not in ("USD", "CNY") or currency not in model["currencies"]:
        raise ValueError("No listed rate for the selected currency.")
    # Reuse the CLI selector and cost engine, changing only the numeric type.
    price = core._pick_price(model, period, currency).copy()
    if price.get("source_type") != "official" or not price.get("source_url", "").startswith("https://"):
        raise ValueError("No sourced official price available.")
    checked = datetime.date.fromisoformat(price["checked_at"])
    today = datetime.datetime.now(datetime.timezone.utc).date()
    if name == "gemini-3.8-flash" and checked.year < 2027 and today >= datetime.date(2027, 1, 1):
        raise ValueError("Bundled Gemini 3.8 Flash promotion expired. Review updated pricing.")
    for field in ("input", "output", "cache_read"):
        if field == "cache_read" and not pct and price.get(field) is None:
            continue
        rate = Decimal(str(price.get(field)))
        if not rate.is_finite() or rate <= 0:
            raise ValueError("Missing or invalid token rate.")
        price[field] = rate
    total_input = Decimal(inp * count)
    reads = total_input * pct / 100
    est = core._cost(model, price, count, total_input - reads, reads, Decimal(out * count))
    result = est.to_dict()
    result.update(cli_version=__version__, budget=plain(budget), exceeded=est.total > budget,
                  requests_per_month=count, input_per_request=inp, output_per_request=out,
                  cache_percent=plain(pct), stale=(today - checked).days > core.STALE_DAYS,
                  exclusions="Cache writes, storage, tools, taxes, Batch and long-context adjustments")
    if env["TH_LINK"] == "true":
        if core.site_currency(name) != currency or core.site_cache_pct(pct) != pct:
            raise ValueError("Site link would change currency or cache share. Disable include-link.")
        result["link"] = core.share_link(name, inp, out, count, cache_pct=pct,
                                         period=period).split("&utm_source=")[0]
    return result


def summary(r):
    decision = "Over budget" if r["exceeded"] else "Within budget"
    lines = [
        "## TokenHubs · " + decision,
        "",
        f"**{r['currency']} {plain(r['total'])} / {r['budget']} per month** · "
        f"`{r['model']}` · {r['period'] or 'single list rate'}",
        "",
        f"{r['requests']} requests × ({r['input_per_request']} input + {r['output_per_request']} output) "
        f"with {r['cache_percent']}% of input read from cache.",
        "",
        "| Component | Monthly tokens | Rate / 1M | Cost |",
        "|---|---:|---:|---:|",
    ]
    for key in ("input", "cache_read", "output"):
        rate = r["price_per_mtok"].get(key)
        lines.append(f"| {key.replace('_', ' ')} | {plain(r[key + '_tokens'])} | "
                     f"{plain(rate) if rate is not None else 'unlisted'} | {plain(r[key + '_cost'])} |")
    lines.extend(["", f"TokenHubs CLI {__version__} · [Official price]({r['source_url']}) "
                  f"checked {r['checked_at']}. {r['price_note']}", "",
                  f"Fixed workload at the bundled rates. Excludes {r['exclusions']}. "
                  "Actual bills and model quality are not measured."])
    if r["stale"]:
        lines.append("\n**Price check older than 30 days. Review the source before relying on this estimate.**")
    if "link" in r:
        lines.append(f"\n[Recalculate at current site rates]({r['link']})")
    return "\n".join(lines) + "\n"


def main():
    try:
        report = calculate(os.environ)
        outputs = {"cost": plain(report["total"]), "currency": report["currency"],
                   "exceeded": str(report["exceeded"]).lower(),
                   "report": json.dumps(report, default=plain, separators=(",", ":"))}
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as dest:
            dest.write(summary(report))
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as dest:
            for key, value in outputs.items():
                print(f"{key}={value}", file=dest)
    except (KeyError, TypeError, ArithmeticError, IndexError, OSError):
        sys.exit("::error::Missing input, unavailable pricing or runner output. Check the selected rate.")
    except ValueError as exc:
        sys.exit("::error::" + str(exc))


if __name__ == "__main__":
    main()
