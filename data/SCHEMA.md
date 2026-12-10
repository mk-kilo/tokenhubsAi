# `data/prices.json` and `data/prices.csv`

Dated LLM API list prices, one record per model, each price with its own source and check date.
The interactive front end for this data is [tokenhubs.dev](https://tokenhubs.dev/?utm_source=github).

Raw files (no install needed):

- `data/prices.json` – the full dataset (schema below)
- `data/prices.csv` – one row per price, same values

## Rules

- **Official prices only.** Every price was transcribed from the provider's own pricing page (`source_type: "official"`).
  Prices from resellers or aggregator catalogs are not included.
- **Native currency.** A price is stored in the currency the provider publishes. Where a provider publishes only CNY
  (Volcengine Doubao), only CNY is listed. Nothing is converted with an exchange rate.
- **`checked_at` is the date a person read the price on `source_url`.** It is not the build date.
- Prices are per **1M tokens**. They are list prices; discounts, batch prices, long-context tiers and taxes are not modelled
  unless stated in `note`.

## JSON shape

```jsonc
{
  "schema_version": 1,
  "unit": "per 1M tokens",
  "description": "...",
  "generated_from": "...",
  "oldest_checked_at": "YYYY-MM-DD",
  "newest_checked_at": "YYYY-MM-DD",
  "period_rules": { "deepseek": "peak = Mon-Fri 01:00-04:00 and 06:00-10:00 UTC ..." },
  "models": [
    {
      "id": "deepseek-flash",                 // stable id used by the CLI and library
      "name": "deepseek-flash",
      "provider": "DeepSeek",
      "aliases": ["deepseek-flash-peak", "deepseek-v4-flash"],   // other names that resolve to this model
      "site_ids": { "peak": "deepseek-flash-peak", "offpeak": "deepseek-flash-offpeak" },
                                              // ids accepted by tokenhubs.dev ?model= ("default" for single-price models)
      "periods": ["peak", "offpeak"],         // empty when the model has one price
      "currencies": ["USD", "CNY"],           // first entry is the library's default currency
      "prices": [
        {
          "currency": "USD",                  // ISO 4217
          "period": "peak",                   // "peak" | "offpeak" | null
          "input": 0.3,                       // uncached input tokens
          "output": 1.2,
          "cache_read": 0.006,                // cached input (cache hit); null if no cache price is listed
          "source_url": "https://api-docs.deepseek.com/quick_start/pricing/",
          "source_type": "official",
          "checked_at": "2026-12-01",
          "note": "..."
        }
      ]
    }
  ]
}
```

## CSV columns

`model, name, provider, currency, period, input_per_mtok, output_per_mtok, cache_read_per_mtok, source_type, source_url, checked_at, note`

## Updating

`python3 scripts/refresh_prices.py` regenerates both files (and the copy inside the Python package) from the
tokenhubs.dev calculator data plus `scripts/official_overrides.json`. A weekly workflow runs it and opens a pull request;
a person reviews every change against the provider page before merging. Nothing is published automatically.

License: the data files are released under the same MIT license as the code. Prices are facts published by the providers;
always confirm on the provider page before relying on them.
