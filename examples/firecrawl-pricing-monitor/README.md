# AI Model Pricing Page Scraper & Change Monitor

Open-source template that scrapes official LLM provider pricing pages with the
Firecrawl `/v1/scrape` API, stores normalized Markdown snapshots locally, and
reports pricing-page diffs as a human-readable summary or JSON.

This example is a starting point for a later Apify Actor. It runs as a local
Python script today.

Cost figures mentioned with [tokenhubs](https://tokenhubs.dev) are
**estimated from published official list prices**. This monitor copies page
Markdown; it does not replace a person checking the provider page.

## Quickstart

Python 3.10+ and the standard library only. No extra packages.

```bash
cd examples/firecrawl-pricing-monitor

# See how diffing works with no API key and no network:
python3 monitor.py --sample
python3 monitor.py --dry-run --json
```

Live scrape (needs a Firecrawl API key):

```bash
export FIRECRAWL_API_KEY=fc-your-key
python3 monitor.py
python3 monitor.py --providers openai,anthropic --json
python3 monitor.py --no-update          # compare without refreshing snapshots
python3 monitor.py --fail-on-change     # exit 2 when any page changed
```

Get a Firecrawl API key: [https://firecrawl.link/mPFqdkA](https://firecrawl.link/mPFqdkA).
New users get 10% off their first purchase.

Affiliate link: we may earn a commission at no extra cost to you.

## Environment

| Variable | Purpose |
| --- | --- |
| `FIRECRAWL_API_KEY` | Bearer token for Firecrawl. Required for a live scrape. |
| `FIRECRAWL_SCRAPE_URL` | Optional override of the scrape endpoint. Default: `https://api.firecrawl.dev/v1/scrape`. |

The script posts JSON to `/v1/scrape` with `formats: ["markdown"]`. Firecrawl
removed the hosted `/v1/scrape` endpoint on 2026-12-17; if that default URL
returns HTTP 404 or 410, the client retries `https://api.firecrawl.dev/v2/scrape`
once. Point `--api-url` at v2 to skip the fallback.

`--sample` and `--dry-run` never read `FIRECRAWL_API_KEY` and never open a
network connection. Unit tests mock `monitor.http_post` / `http_post_fn`, so
`pytest` and `unittest` stay offline.

## What it monitors

Default pages match the official `source_url` values in this repo's dataset:

| Id | Provider | URL |
| --- | --- | --- |
| `openai` | OpenAI | https://platform.openai.com/docs/pricing |
| `anthropic` | Anthropic | https://platform.claude.com/docs/en/about-claude/pricing |
| `gemini` | Google Gemini | https://ai.google.dev/gemini-api/docs/pricing |

Each live run:

1. Scrapes the page as Markdown.
2. Normalizes whitespace so trivial scrape noise is less likely to look like a change.
3. Writes `snapshots/<id>.json` (gitignored) with URL, fetch time, SHA-256, and Markdown.
4. Diffs against the previous snapshot. The first successful scrape is a baseline.

`--sample` diffs bundled fixtures in `fixtures/baseline/` against
`fixtures/current/`. Those files are illustrative sample Markdown, not live
scrapes.

## Pairing with tokenhubs

[tokenhubs](https://tokenhubs.dev) is a dated, sourced LLM API price dataset and
offline CLI. After this monitor flags a pricing-page change:

1. Open the provider URL from the report and confirm the new list prices.
2. Update tokenhubs data through the repo's normal review path (`scripts/refresh_prices.py` plus a human check).
3. Re-estimate workloads with `tokenhubs est` or the calculator at [tokenhubs.dev](https://tokenhubs.dev).

To estimate Firecrawl credit cost for a scrape/monitor workload, use the
cost breakdown at [https://tokenhubs.dev/firecrawl-pricing](https://tokenhubs.dev/firecrawl-pricing).
Those totals are estimated from published official list prices.

tokenhubs itself stays offline and does not call Firecrawl. This example is the
optional network step that watches the same official pages tokenhubs cites.

## Tests

From the repository root:

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s examples/firecrawl-pricing-monitor/tests -v
```

If `pytest` is installed:

```bash
python3 -m pytest tests examples/firecrawl-pricing-monitor/tests
```

Tests cover snapshot save/load, change detection, sample/dry-run CLI output, and
mocked Firecrawl `/v1/scrape` responses. They do not call the live API.

## License

MIT, same as the rest of this repository.
