# TokenHubs Offline LLM Budget Check

Check a planned change in context length, output size or traffic against a monthly
API token budget. The action reads the **same packaged dataset and cost engine**
as the TokenHubs CLI. A standard Linux runner with Bash and Python 3.9+ needs no
pip install, API key, prompt, log upload or external pricing request.

## Try it in a workflow

For review, run this in a checkout containing the action. After approval, external
consumers can replace both the checkout and local step reference with a remote
`uses: mk-kilo/tokenhubsAi/actions/budget@<reviewed-full-commit-SHA>`.
Pin the exact revision you reviewed. The action itself reads no caller files.

```yaml
name: Planned API spend
on: [pull_request]
permissions:
  contents: read
jobs:
  estimate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
        with:
          persist-credentials: false
      - uses: ./actions/budget
        id: plan
        with:
          model: claude-sonnet-5-5
          input-tokens: '8000'
          output-tokens: '1500'
          requests: '3000'
          cache-percent: '35'
          budget: '77.04'
          currency: USD
          fail-on-exceed: 'true'
```

[Example job summary](example.md) uses these inputs with the optional link enabled.
The monthly costs are 31.20 for uncached input, 0.84 for reads and 45 for output.
**USD 77.04 passes at equality.** Increasing output to 1,600 tokens per call
adds USD 3 and fails the same budget. Leave enforcement off to review a forecast
before making it a required check.

## Contract

| Input | Meaning |
| --- | --- |
| `model` | Canonical ID from `tokenhubs models` at this revision. No aliases or provider prefixes. |
| `input-tokens`, `output-tokens` | Per request, whole numbers. Input includes reads. Count all billable output, including thinking where applicable. |
| `requests` | Positive whole monthly count. Multiply daily volume by 30 for CLI day-mode parity. |
| `cache-percent` | 0–100, up to four decimal places, default 0. Nonzero requires a listed read rate. |
| `budget` | Nonnegative monthly amount, up to 18 fractional digits. Compare before display rounding. |
| `currency` | USD (default) or CNY. No exchange conversion. |
| `period` | For DeepSeek use exactly `peak` or `offpeak` for all requests. Omit for single-rate models. Split mixed windows into separate estimates. |
| `fail-on-exceed` | `false` by default. With `true`, a separate gate fails on a strict overrun after writing the summary. Invalid inputs always fail. |
| `include-link` | `false` by default. Set `true` only for shareable inputs. |

Quote inputs as strings. Use unsigned decimal notation with up to 12 integer
digits. No scientific notation, separators or percent sign. Supply at least one
billable token per request. Missing or unpriced inputs fail without a zero estimate.

Outputs are `steps.plan.outputs.cost` (plain decimal), `currency`, `exceeded`
(`true` or `false`) and `report` (single-line JSON). In JSON, monetary values,
rates, cache percentage and aggregate token volumes are decimal strings,
request counts and per-request tokens are integers, and the decision is boolean.
A missing unused read rate is null. For later steps pass JSON via an environment
variable and parse it, without interpolating it into shell code.

## Pricing and privacy

The estimate applies one dated rate to the whole month. It uses
`(uncached × input rate + reads × read rate + output × output rate) / 1,000,000`.
Read volume is an expected share and may be fractional. The CLI uses floats for
display. The action passes decimal quantities and prices to the same cost function
for exact comparisons. Check the source and date in every summary. Rates older
than 30 days are flagged. The bundled 2026 Gemini 3.8 Flash promotion is rejected
from January 1, 2027 UTC. Refresh the pinned dataset before a price change.

This is a base-rate forecast. Excludes cache creation, storage, tools, taxes,
Batch and long-context adjustments. The action rejects known out-of-tier
inputs and caps other scenarios at 1M input tokens. Limits are conservative
guardrails, not a check of model availability or context/output capacity.
It cannot measure quality, actual usage or invoices. Allow separately for
Gemini 4 write charges and other provider-specific fees.

GitHub downloads a remote action before execution. Computation runs offline.
Workflow inputs, command outputs and summaries can be visible to repository
readers. **Never supply sensitive data or secrets.** No telemetry or user IDs.
The opt-in [TokenHubs calculator](https://tokenhubs.dev/) link carries only model,
token counts, volume, unit and cache share. Clicking it sends those parameters
to the site and recalculates at its then-current rates. Requests that would
change currency or round the cache percentage in the CLI link are rejected.
The CLI currently supports links in 5-point steps through 90%. The budget is
never included. Optional background reading: [JXZNE API setup guide](https://jxzne.com/en/start-api.html).

## Review and standalone packaging

Run `python3 actions/budget/test_budget.py` from the CLI root. The PR smoke
workflow also exercises the actual composite action, including a deliberately
over-budget check with `continue-on-error`. For an isolated local staging copy,
run these commands from the reviewed CLI commit on a clean checkout:

```bash
set -eu
stage="$(mktemp -d)"
git archive HEAD actions/budget src/tokenhubs LICENSE | tar -x -C "$stage"
mv "$stage"/actions/budget/* "$stage"/
rmdir "$stage/actions/budget" "$stage/actions"
python3 "$stage/test_budget.py"
printf 'Local package: %s\n' "$stage"
```

Keep the MIT license, record the reviewed source SHA, and regenerate the
package when updating prices. This copies the CLI source and its one packaged
dataset into a disposable folder. No second database is maintained here.

**Marketplace publication needs a separate owner decision.** GitHub lists an
action from a public repository with a single root metadata file and only the
necessary action files. This subdirectory is a preview. Do not publish a
release from the CLI repo for this purpose: its existing release workflow
publishes to PyPI. After explicit approval of a dedicated public repository,
stage the above files at its root, change the workflow example to reference the
new repository, and run a pinned consumer smoke test. Verify name availability,
metadata validation and category in GitHub, have the owner accept the Marketplace
Developer Agreement and enable 2FA, then obtain approval of the exact tag,
release notes and Marketplace listing before publishing. See
[GitHub’s publication requirements](https://docs.github.com/en/actions/how-tos/create-and-publish-actions/publish-in-github-marketplace).
