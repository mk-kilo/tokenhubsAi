# tokenhubs

**A dated, sourced LLM API price dataset and a tiny offline CLI.** Every price links to the provider's official
pricing page and records the date it was checked. [tokenhubs.dev](https://tokenhubs.dev/?utm_source=github) is the
interactive front end for this data: compare models, change the workload, share a link.

- `tokenhubs est`: monthly cost for a workload (same inputs as tokenhubs.dev share links)
- `tokenhubs reprice`: price your real usage log (OpenAI- or Anthropic-style `usage` objects) at other models
- `tokenhubs count`: count tokens in a file, folder or stdin and show the input cost per model
- `tokenhubs mcp`: MCP server for Claude Code, Cursor and Codex (see below)
- `data/prices.json` / `data/prices.csv`: use the data directly, no install ([schema](data/SCHEMA.md))

Offline, no telemetry, no dependencies (Python 3.9+). See [Privacy](#privacy) for details.

```bash
pip install tokenhubs          # or: pipx install tokenhubs
```

```console
$ tokenhubs est --model claude-sonnet-5-5 --in 8000 --out 1500 --vol 3000 --unit month --cache 35
Claude Sonnet 5.5 (Anthropic)
  3,000 requests/month x 8,000 in + 1,500 out tokens, cache hit 35%

  Monthly cost: $77.04
    input      $31.20
    cache read $0.84
    output     $45.00
  price/1M: in $2.00, out $10.00, cache read $0.10 | official, checked 2026-12-01 | https://platform.claude.com/docs/en/about-claude/pricing
  note: Cache read 0.05x base input

Estimate from official list prices, not an invoice.
https://tokenhubs.dev/?model=claude-sonnet-5-5&in=8000&out=1500&vol=3000&unit=month&cache=35&utm_source=cli
```

```console
$ tokenhubs reprice usage.jsonl --to claude-haiku-5-5,deepseek-flash,doubao-seed-2.1-turbo --days 1
Usage: 3 records (2 lines skipped: no usage found)
  input 1,300 (uncached) + cache read 1,200 + cache write 100, output 350 tokens

  Model                               Projected per month (x30.00)
  now: gpt-5.4 (1 record)             $0.1380
  now: claude-sonnet-5-5 (1 record)   $0.0411
  claude-haiku-5-5                    $0.0098
  deepseek-flash (peak)               $0.0254
  deepseek-flash (off-peak)           $0.0127
  doubao-seed-2.1-turbo               ¥0.3051
  (1 record without a model name: only in the re-priced rows)
...
```

No install? Try the web calculator: **[tokenhubs.dev](https://tokenhubs.dev/?utm_source=github)**

---

## Privacy

The tokenhubs CLI, Python library and local MCP server run all cost calculations on your machine using bundled pricing
data. The MCP server communicates with your editor or coding agent over local standard input/output. tokenhubs collects
no telemetry: it does not send your prompts, files, usage logs, other user inputs or usage numbers to any server, and
it neither requires nor reads API keys.

- **Calculator links** returned by the CLI and MCP server include the model and workload numbers (token counts,
  request volume and cache settings) in the URL. Generating these links does not access the network. If you open or
  share a link, the parameters are visible to recipients and are sent when the page is requested.
  Use `--no-link` or `TOKENHUBS_NO_LINK=1` to disable the CLI link.
- **Your MCP client** receives the tool results. Your editor or AI agent may pass those results and inputs to its own
  model provider, depending on the client's settings.
- **Separate network access:** Installing packages, the optional tiktoken tokenizer's first-time encoding download,
  and the maintainer script `scripts/refresh_prices.py` can download data. These downloads do not upload your prompts
  or usage data. This local-only statement covers installations on your own machine, not online test environments such as Glama's
  MCP Inspector.

## What is in the data

31 models from OpenAI, Anthropic, Google Gemini, DeepSeek, xAI, Z.ai, Moonshot AI, Alibaba Qwen and Volcengine (`tokenhubs models`).

- **Official prices only**, each with `source_url`, `source_type` and `checked_at` (the date a person read the page).
- **Native currency.** Volcengine Doubao is listed in CNY only, as published. DeepSeek and Qwen are listed in USD and CNY,
  each from its own official page (Qwen: Alibaba Cloud Model Studio International/Singapore for USD, China/Beijing for CNY).
  No exchange-rate conversion anywhere.
- **Cache-read prices** where the provider publishes them (Qwen: only where the docs give a ratio; otherwise cached tokens are
  billed at the input price and the CLI says so), and **DeepSeek peak / off-peak** prices
  (peak = Mon–Fri 01:00–04:00 and 06:00–10:00 UTC, i.e. Beijing 9:00–12:00 and 14:00–18:00, excluding Chinese public holidays).
- Long-context tiers, batch discounts and cache-write premiums are not modelled. Qwen's input-token tiers are per request:
  the first tier is listed and the other tiers are written in the price's `note`.
- **Scheduled list prices** follow the UTC calendar date, the same rule as tokenhubs.dev and `tokenhubs mcp`.
  Gemini 3.8 Flash is $0.75 / $3.75 / $0.075 per 1M tokens through 2026-12-31 and $1.50 / $7.50 / $0.15 from 2027-01-01.
  `est`, `reprice`, `count`, `models` and `show` all use the rate in effect on that UTC date. Gemini 4 Hydrogen list
  prices do not change on that date; Gemini 4 Standard cache writes at 1.25x input from 2027-01-12 are modelled by the
  MCP server (`cache_write_pct`), not by the CLI.

The CLI prints a warning when a price it uses was checked more than 30 days ago.

## Commands

```bash
tokenhubs est -m gpt-5.4 --in 2000 --out 500 --vol 1000 --unit day --cache 50
tokenhubs est -m deepseek-flash --currency CNY            # shows peak and off-peak
tokenhubs est --url "https://tokenhubs.dev/?model=gpt-5.4&in=2000&out=500&vol=1000&unit=day&cache=50"
tokenhubs reprice logs/*.jsonl --to gemini-3.8-flash,deepseek-flash --days 7
tokenhubs count ./src --provider anthropic               # approx token count + input cost per model
cat prompt.txt | tokenhubs count -
tokenhubs models --provider deepseek
tokenhubs show deepseek-flash                             # prices, source URLs, check dates
```

Add `--json` to any command for machine-readable output.

**`reprice` input**: one JSON object per line, either a full API response (`{"model": ..., "usage": {...}}`) or a bare
usage object. Recognised fields:

| Format | Fields |
|---|---|
| OpenAI Chat Completions | `prompt_tokens`, `completion_tokens`, `prompt_tokens_details.cached_tokens` |
| OpenAI Responses | `input_tokens`, `output_tokens`, `input_tokens_details.cached_tokens` |
| Anthropic Messages | `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens` |

Anthropic cache-write tokens are billed at the base input price (the write premium is not in the data; the CLI says so).

**`count` accuracy**: by default counts are an **approximation** (about 4 characters, or 1 CJK character, per token).
With `pip install "tokenhubs[tiktoken]"`, OpenAI models are counted with tiktoken's `o200k_base` encoding and the
output says so (tiktoken downloads its encoding file the first time it runs; tokenhubs itself never goes online). Counts for Claude, Gemini, DeepSeek and other models are always approximate. Directories skip `.git`,
`node_modules`, build folders, binary files, files over 2 MB and patterns in the top-level `.gitignore`.

**The link line**: when output goes to a terminal, the last line is a tokenhubs.dev link that opens the same workload
in the web calculator. It is never printed when output is piped or with `--json`. Turn it off with `--no-link` or
`TOKENHUBS_NO_LINK=1`. The web page recomputes with the rates it lists when opened, which can differ slightly from this
package's bundled prices if one of them has been updated since. The web calculator shows each model in one currency
(USD when the provider publishes USD, otherwise the provider's own, e.g. CNY for Doubao). If you ask for another
currency (for example `--currency CNY` on DeepSeek), no link is printed and a line says why, because the page's total
would be in a different currency and would not match; no exchange rate is applied anywhere.

## MCP server (Claude Code, Cursor, Codex)

`tokenhubs mcp` (also installed as `tokenhubs-mcp`) runs a small [Model Context Protocol](https://modelcontextprotocol.io)
server over stdio, so an editor or coding agent can estimate LLM API costs directly. Standard library only, offline,
read-only. It prices workloads the way the tokenhubs.dev calculator does, from a bundled snapshot of that calculator's
official list prices (`src/tokenhubs/data/mcp_prices.json`, including Claude Sonnet 5.6 and Claude Opus 5.6), with the
calculator's official Batch multipliers and long-context tiers.

Tools:

- `estimate_monthly_cost`: `model`, `input_tokens_per_req`, `output_tokens_per_req`, `volume`, `unit` (`day` or `month`),
  `cache_read_pct`, optional `cache_write_pct`, `batch`, `tier` (`auto`, `standard` or `long`), `effective_date`
  (`current`, `2027-01`, `2027-01-12`, ...).
  Returns the monthly breakdown (uncached input, cache read, cache write, output, total) and a prefilled
  `https://tokenhubs.dev/?model=...&in=...&out=...&vol=...&unit=...&cache=...` link. The same URL is appended as a
  clickable verification line so the workload can be opened on tokenhubs.dev. `batch=1` and `tier=standard|long`
  are added only when those modes are on; cache is rounded to the site's 5% steps.
- `compare_models`: the same workload across a list of `models` (default: common coding/agent models), ranked by
  monthly total, each with its calculator link, plus one clickable verification link for the shared workload.
- `list_models`: model ids, providers and bundled list prices.

Every result says it is based on bundled published official list prices, not live quotes.

Add it to Claude Code:

```bash
claude mcp add tokenhubs -- uvx --from tokenhubs tokenhubs-mcp
```

Cursor (`~/.cursor/mcp.json`) and Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "tokenhubs": {
      "command": "uvx",
      "args": ["--from", "tokenhubs", "tokenhubs-mcp"]
    }
  }
}
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.tokenhubs]
command = "uvx"
args = ["--from", "tokenhubs", "tokenhubs-mcp"]
```

The MCP server is included in `tokenhubs` 0.2.0 and later on PyPI. Alternatively, `pip install tokenhubs`
(or `pipx install tokenhubs`), then run `tokenhubs-mcp`. From a checkout:
`PYTHONPATH=src python -m tokenhubs.mcp`.

`python3 scripts/build_mcp_data.py path/to/tokenhubs.dev-index.html` regenerates the MCP price snapshot from the
tokenhubs.dev calculator page.

### Glama

On the [tokenhubs Glama listing](https://glama.ai/mcp/servers/mk-kilo/tokenhubsAi), you can browse the server's tools and check its quality score, or test the server online using [MCP Inspector](https://glama.ai/mcp/inspector).

[![mk-kilo/tokenhubsAi MCP server](https://glama.ai/mcp/servers/mk-kilo/tokenhubsAi/badges/score.svg)](https://glama.ai/mcp/servers/mk-kilo/tokenhubsAi)

## Python

```python
from tokenhubs import estimate, reprice

e = estimate("claude-sonnet-5-5", input_tokens=8000, output_tokens=1500, requests=3000, cache_hit=0.35)
print(e.total, e.currency, e.checked_at, e.source_url)      # 77.04 USD 2026-12-01 https://...

r = reprice([{"usage": {"prompt_tokens": 1000, "completion_tokens": 200}}], ["deepseek-flash"])
for row in r.rows:
    print(row.model, row.period, row.total)
```

## Updating prices

`python3 scripts/refresh_prices.py` regenerates `data/` and the bundled copy from the tokenhubs.dev calculator data.
A weekly GitHub workflow runs it and opens a pull request; a person checks each change against the provider page before
merging. Price changes are never tagged or published automatically. Corrections are welcome as issues or PRs, with a
link to the official page.

## Example: Firecrawl pricing-page monitor

[`examples/firecrawl-pricing-monitor/`](examples/firecrawl-pricing-monitor/) is an open-source template that scrapes
official LLM pricing pages (OpenAI, Anthropic, Google Gemini) as Markdown with the Firecrawl `/v1/scrape` API, stores
local snapshots, and reports diffs. `--sample` runs offline with no API key. After a reported change, confirm the
provider page, then refresh tokenhubs data as above. Firecrawl credit cost for a scrape workload is
**estimated from published official list prices** at
[tokenhubs.dev/firecrawl-pricing](https://tokenhubs.dev/firecrawl-pricing).

Get a Firecrawl API key: [https://firecrawl.link/mPFqdkA](https://firecrawl.link/mPFqdkA). New users get 10% off their
first purchase. Affiliate link: we may earn a commission at no extra cost to you.

## License

MIT, code and data. Source and issues: [github.com/mk-kilo/tokenhubsAi](https://github.com/mk-kilo/tokenhubsAi).

---

*Disclosure: the author also runs tokenhubs.dev. tokenhubs.dev contains affiliate links. This README's Firecrawl
signup link ([https://firecrawl.link/mPFqdkA](https://firecrawl.link/mPFqdkA)) is an affiliate link: we may earn a
commission at no extra cost to you. The tokenhubs package itself does not include affiliate links.*
