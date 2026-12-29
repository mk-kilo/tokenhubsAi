#!/usr/bin/env python3
"""Build src/tokenhubs/data/mcp_prices.json from a tokenhubs.dev calculator page (site/index.html or the live page).

The MCP server prices workloads the way the tokenhubs.dev calculator does, so its data is read from the
calculator itself: the MODELS list (official list prices in the currency the site shows) and PRICE_RULES
(official Batch multipliers and long-context tiers). Run by hand after the site changes:

    python3 scripts/build_mcp_data.py path/to/index.html
"""
import json
import re
import sys


def js_objects(block):
    out = []
    for m in re.finditer(r"\{(.*?)\n      \}", block, re.S):
        body = m.group(1)
        rec = {}
        for k, v in re.findall(r'(\w+): ("(?:[^"\\]|\\.)*"|null|-?[\d.]+)', body):
            rec[k] = json.loads(v) if v.startswith('"') or v == "null" else float(v)
        out.append(rec)
    return out


def main(path, out_path):
    s = open(path, encoding="utf-8").read()
    i = s.find("const MODELS = [")
    j = s.find("\n    ];", i)
    models = js_objects(s[i:j])
    rules = {}
    ri = s.find("const PRICE_RULES = {")
    rj = s.find("\n};", ri)
    for line in s[ri:rj].splitlines()[1:]:
        m = re.match(r'\s*"([^"]+)": (\{.*\}),?\s*$', line)
        if m:
            rules[m.group(1)] = json.loads(re.sub(r'([{,]\s*)(\w+):', r'\1"\2":', m.group(2)))
    flash = {}
    for name in ("FLASH_CHANGE", "FLASH_PROMO", "FLASH_REGULAR"):
        m = re.search(r"const %s = (\"[^\"]+\"|\{[^}]*\});" % name, s)
        v = m.group(1)
        flash[name] = json.loads(v) if v.startswith('"') else json.loads(re.sub(r"(\w+):", r'"\1":', v))
    rows = []
    for m in models:
        mid = m["id"]
        rule = rules.get(mid, {})
        row = {
            "id": mid, "name": m["name"], "provider": m["provider"],
            "currency": m.get("currency", "USD"),
            "input": m["input"], "output": m["output"], "cache_read": m.get("cached"),
            "source_url": m["sourceUrl"], "checked_at": m.get("officialChecked", "2026-12-01"),
            "note": m.get("note", ""),
            "batch": rule.get("batch"),
        }
        if rule.get("why"):
            row["batch_note"] = rule["why"]
        if rule.get("unsupported"):
            row["batch_note"] = "Batch unsupported for this model on the official page."
        if rule.get("long"):
            row["long"] = rule["long"]
        rows.append(row)
    missing = [r["id"] for r in rows if r["id"] not in rules]
    data = {
        "schema_version": 1,
        "unit": "per 1M tokens",
        "description": "Official list prices as shown by the tokenhubs.dev calculator, with the calculator's official Batch and long-context rules. Estimates, not invoices.",
        "source": "tokenhubs.dev calculator data (MODELS, PRICE_RULES)",
        "gemini_3_8_flash_schedule": {
            "change_date": flash["FLASH_CHANGE"],
            "before": flash["FLASH_PROMO"],
            "from_change_date": flash["FLASH_REGULAR"],
        },
        "models": rows,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(len(rows), "models; without rules:", missing)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "src/tokenhubs/data/mcp_prices.json")
