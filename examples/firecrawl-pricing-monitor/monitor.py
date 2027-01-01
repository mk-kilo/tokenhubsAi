#!/usr/bin/env python3
"""AI Model Pricing Page Scraper & Change Monitor.

Fetches official LLM provider pricing pages as Markdown through the Firecrawl
``/v1/scrape`` API, stores normalized snapshots on disk, and reports diffs.

Network access is isolated in :func:`http_post` so tests can mock Firecrawl
without leaving the machine. ``--sample`` / ``--dry-run`` run entirely from
bundled fixtures and do not need ``FIRECRAWL_API_KEY``.

Python 3.10+, standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
DEFAULT_SNAPSHOT_DIR = HERE / "snapshots"

# Task default: Firecrawl scrape v1. Override with --api-url or FIRECRAWL_SCRAPE_URL.
DEFAULT_SCRAPE_URL = "https://api.firecrawl.dev/v1/scrape"
# Firecrawl removed /v1/scrape on 2026-12-17; v2 is the current scrape endpoint.
FALLBACK_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"

# Official pricing pages used by the tokenhubs dataset (see data/prices.json).
DEFAULT_PAGES: tuple[dict[str, str], ...] = (
    {
        "id": "openai",
        "provider": "OpenAI",
        "url": "https://platform.openai.com/docs/pricing",
    },
    {
        "id": "anthropic",
        "provider": "Anthropic",
        "url": "https://platform.claude.com/docs/en/about-claude/pricing",
    },
    {
        "id": "gemini",
        "provider": "Google Gemini",
        "url": "https://ai.google.dev/gemini-api/docs/pricing",
    },
)

HttpPost = Callable[[str, Mapping[str, str], Mapping[str, Any], float], tuple[int, Any]]

PRICE_LINE = re.compile(
    r"(\$|¥|€|£|USD|CNY|EUR|/ ?1M|/ ?MTok|per 1M|per million)",
    re.IGNORECASE,
)


class FirecrawlError(RuntimeError):
    """Raised when a Firecrawl scrape response cannot be used."""


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_markdown(text: str) -> str:
    """Return a stable Markdown snapshot for hashing and diffing.

    Line endings are unified, trailing whitespace is stripped, and runs of
    blank lines collapse to a single blank line. Leading/trailing blank lines
    are removed so cosmetic scrape noise is less likely to look like a price
    change.
    """
    if text is None:
        return ""
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in unified.split("\n")]
    collapsed: list[str] = []
    blank = False
    for line in lines:
        if line == "":
            if not blank and collapsed:
                collapsed.append("")
            blank = True
            continue
        collapsed.append(line)
        blank = False
    while collapsed and collapsed[-1] == "":
        collapsed.pop()
    return "\n".join(collapsed) + ("\n" if collapsed else "")


def snapshot_digest(markdown: str) -> str:
    return hashlib.sha256(markdown.encode("utf-8")).hexdigest()


def snapshot_path(snapshot_dir: Path, page_id: str) -> Path:
    return snapshot_dir / f"{page_id}.json"


def build_snapshot(
    page: Mapping[str, str],
    markdown: str,
    *,
    fetched_at: str | None = None,
    source: str = "firecrawl",
) -> dict[str, Any]:
    normalized = normalize_markdown(markdown)
    return {
        "id": page["id"],
        "provider": page["provider"],
        "url": page["url"],
        "fetched_at": fetched_at or utc_now(),
        "source": source,
        "sha256": snapshot_digest(normalized),
        "markdown": normalized,
    }


def save_snapshot(snapshot_dir: Path, snapshot: Mapping[str, Any]) -> Path:
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    path = snapshot_path(snapshot_dir, str(snapshot["id"]))
    payload = json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n"
    path.write_text(payload, encoding="utf-8")
    return path


def load_snapshot(snapshot_dir: Path, page_id: str) -> dict[str, Any] | None:
    path = snapshot_path(snapshot_dir, page_id)
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or "markdown" not in data:
        raise FirecrawlError(f"snapshot {path} is missing markdown")
    data["markdown"] = normalize_markdown(str(data.get("markdown") or ""))
    data["sha256"] = snapshot_digest(data["markdown"])
    return data


def price_like_lines(lines: Iterable[str]) -> list[str]:
    return [line for line in lines if PRICE_LINE.search(line)]


def diff_markdown(previous: str, current: str) -> dict[str, Any]:
    """Compare two normalized Markdown snapshots."""
    prev_lines = previous.splitlines()
    curr_lines = current.splitlines()
    unified = list(
        difflib.unified_diff(
            prev_lines,
            curr_lines,
            fromfile="previous",
            tofile="current",
            lineterm="",
        )
    )
    added = [line[1:] for line in unified if line.startswith("+") and not line.startswith("+++")]
    removed = [line[1:] for line in unified if line.startswith("-") and not line.startswith("---")]
    changed = previous != current
    return {
        "changed": changed,
        "added": len(added),
        "removed": len(removed),
        "added_lines": added,
        "removed_lines": removed,
        "price_lines_added": price_like_lines(added),
        "price_lines_removed": price_like_lines(removed),
        "unified_diff": "\n".join(unified) + ("\n" if unified else ""),
        "previous_sha256": snapshot_digest(previous),
        "current_sha256": snapshot_digest(current),
    }


def http_post(
    url: str,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    timeout: float = 60.0,
) -> tuple[int, Any]:
    """POST JSON and return ``(status_code, parsed_json_or_text)``.

    Isolated so unit tests can replace this function and stay offline.
    """
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    for key, value in headers.items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            status = getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp is not None else b""
        status = exc.code
    except urllib.error.URLError as exc:
        raise FirecrawlError(f"network error calling Firecrawl: {exc.reason}") from exc

    text = raw.decode("utf-8", errors="replace") if raw else ""
    if not text:
        return status, {}
    try:
        return status, json.loads(text)
    except json.JSONDecodeError:
        return status, {"error": text}


def extract_markdown(response_body: Any) -> str:
    """Pull Markdown out of a Firecrawl scrape payload (v1 or v2 shape)."""
    if not isinstance(response_body, dict):
        raise FirecrawlError("Firecrawl response was not a JSON object")
    if response_body.get("success") is False:
        error = response_body.get("error") or response_body.get("message") or "scrape failed"
        raise FirecrawlError(str(error))
    data = response_body.get("data", response_body)
    if isinstance(data, dict):
        markdown = data.get("markdown")
        if isinstance(markdown, str) and markdown.strip():
            return markdown
        pages = data.get("pages")
        if isinstance(pages, list):
            chunks = [
                str(page.get("markdown"))
                for page in pages
                if isinstance(page, dict) and page.get("markdown")
            ]
            if chunks:
                return "\n\n".join(chunks)
    markdown = response_body.get("markdown")
    if isinstance(markdown, str) and markdown.strip():
        return markdown
    raise FirecrawlError("Firecrawl response did not include markdown")


def scrape_page(
    url: str,
    api_key: str,
    *,
    scrape_url: str = DEFAULT_SCRAPE_URL,
    http_post_fn: HttpPost | None = None,
    timeout: float = 60.0,
    allow_v2_fallback: bool = True,
) -> str:
    """Fetch one URL as Markdown via Firecrawl ``/v1/scrape``.

    ``http_post_fn`` defaults to :func:`http_post` and is the mock point for tests.
    When the default v1 URL returns HTTP 404 or 410, the client retries
    ``/v2/scrape`` once unless ``allow_v2_fallback`` is false.
    """
    poster = http_post_fn or http_post
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "url": url,
        "formats": ["markdown"],
        "onlyMainContent": True,
    }
    status, body = poster(scrape_url, headers, payload, timeout)
    if (
        allow_v2_fallback
        and scrape_url.rstrip("/") == DEFAULT_SCRAPE_URL
        and status in (404, 410)
    ):
        status, body = poster(FALLBACK_SCRAPE_URL, headers, payload, timeout)
        scrape_url = FALLBACK_SCRAPE_URL
    if status < 200 or status >= 300:
        detail = ""
        if isinstance(body, dict):
            detail = str(body.get("error") or body.get("message") or "")
        elif body:
            detail = str(body)
        suffix = f": {detail}" if detail else ""
        raise FirecrawlError(f"Firecrawl scrape failed with HTTP {status}{suffix}")
    return extract_markdown(body)


def load_fixture_markdown(kind: str, page_id: str) -> str:
    path = FIXTURES / kind / f"{page_id}.md"
    if not path.is_file():
        raise FirecrawlError(f"missing sample fixture {path}")
    return path.read_text(encoding="utf-8")


def select_pages(ids: Sequence[str] | None) -> list[dict[str, str]]:
    if not ids:
        return [dict(page) for page in DEFAULT_PAGES]
    wanted = {item.strip().lower() for item in ids if item.strip()}
    known = {page["id"]: dict(page) for page in DEFAULT_PAGES}
    missing = sorted(wanted - set(known))
    if missing:
        raise FirecrawlError(
            "unknown provider id(s): "
            + ", ".join(missing)
            + ". Choose from: "
            + ", ".join(known)
        )
    return [known[page_id] for page_id in known if page_id in wanted]


def compare_page(
    page: Mapping[str, str],
    current_markdown: str,
    previous: Mapping[str, Any] | None,
    *,
    fetched_at: str | None = None,
    source: str = "firecrawl",
) -> dict[str, Any]:
    current = build_snapshot(page, current_markdown, fetched_at=fetched_at, source=source)
    result: dict[str, Any] = {
        "id": page["id"],
        "provider": page["provider"],
        "url": page["url"],
        "fetched_at": current["fetched_at"],
        "current_sha256": current["sha256"],
        "snapshot": current,
    }
    if previous is None:
        result.update(
            {
                "status": "baseline",
                "changed": False,
                "added": 0,
                "removed": 0,
                "price_lines_added": [],
                "price_lines_removed": [],
                "unified_diff": "",
                "previous_sha256": None,
            }
        )
        return result
    diff = diff_markdown(str(previous.get("markdown") or ""), current["markdown"])
    result.update(diff)
    result["status"] = "changed" if diff["changed"] else "unchanged"
    result["previous_fetched_at"] = previous.get("fetched_at")
    return result


def render_human(report: Mapping[str, Any]) -> str:
    lines = [
        "AI Model Pricing Page Scraper & Change Monitor",
        f"mode: {report['mode']}",
        f"checked_at: {report['checked_at']}",
        "",
    ]
    for page in report["pages"]:
        status = page["status"]
        header = f"{page['id']} ({page['provider']}): {status}"
        if status == "changed":
            header += f"  +{page['added']} / -{page['removed']} lines"
        lines.append(header)
        lines.append(f"  {page['url']}")
        if status == "baseline":
            lines.append("  no previous snapshot; stored current Markdown as the baseline")
        elif status == "unchanged":
            lines.append("  snapshot matches the previous normalized Markdown")
        elif status == "changed":
            if page.get("price_lines_removed") or page.get("price_lines_added"):
                lines.append("  price-like line changes:")
                for line in page.get("price_lines_removed") or []:
                    lines.append(f"    - {line}")
                for line in page.get("price_lines_added") or []:
                    lines.append(f"    + {line}")
            diff_text = (page.get("unified_diff") or "").rstrip()
            if diff_text:
                lines.append("  unified diff:")
                for diff_line in diff_text.splitlines():
                    lines.append(f"    {diff_line}")
        elif status == "error":
            lines.append(f"  error: {page.get('error')}")
        lines.append("")
    changed = sum(1 for page in report["pages"] if page["status"] == "changed")
    lines.append(
        f"{changed} page(s) changed, "
        f"{sum(1 for page in report['pages'] if page['status'] == 'unchanged')} unchanged, "
        f"{sum(1 for page in report['pages'] if page['status'] == 'baseline')} baseline, "
        f"{sum(1 for page in report['pages'] if page['status'] == 'error')} error."
    )
    lines.append(
        "Snapshots are Markdown copies of official pricing pages. "
        "Confirm any price on the provider page before relying on it. "
        "Cost estimates from tokenhubs are estimated from published official list prices."
    )
    return "\n".join(lines) + "\n"


def public_report(report: Mapping[str, Any]) -> dict[str, Any]:
    """Drop bulky snapshot bodies from JSON unless they are needed for diffs."""
    pages = []
    for page in report["pages"]:
        item = {k: v for k, v in page.items() if k != "snapshot"}
        pages.append(item)
    out = dict(report)
    out["pages"] = pages
    return out


def run_monitor(
    *,
    pages: Sequence[Mapping[str, str]],
    snapshot_dir: Path,
    mode: str,
    api_key: str | None = None,
    scrape_url: str = DEFAULT_SCRAPE_URL,
    http_post_fn: HttpPost | None = None,
    update: bool = True,
    persist: bool = True,
    fetched_at: str | None = None,
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    stamp = fetched_at or utc_now()
    for page in pages:
        try:
            if mode == "sample":
                previous_md = load_fixture_markdown("baseline", page["id"])
                current_md = load_fixture_markdown("current", page["id"])
                previous = build_snapshot(
                    page, previous_md, fetched_at="sample-baseline", source="sample"
                )
                compared = compare_page(
                    page, current_md, previous, fetched_at=stamp, source="sample"
                )
            else:
                previous = load_snapshot(snapshot_dir, page["id"]) if persist else None
                if mode == "dry-run":
                    current_md = load_fixture_markdown("current", page["id"])
                    source = "dry-run"
                    if previous is None:
                        previous = build_snapshot(
                            page,
                            load_fixture_markdown("baseline", page["id"]),
                            fetched_at="sample-baseline",
                            source="sample",
                        )
                else:
                    if not api_key:
                        raise FirecrawlError(
                            "FIRECRAWL_API_KEY is required unless --sample or --dry-run is set"
                        )
                    current_md = scrape_page(
                        page["url"],
                        api_key,
                        scrape_url=scrape_url,
                        http_post_fn=http_post_fn,
                    )
                    source = "firecrawl"
                compared = compare_page(
                    page, current_md, previous, fetched_at=stamp, source=source
                )
                if persist and mode != "sample" and (update or previous is None or compared["status"] == "baseline"):
                    # Always write a first baseline. Later runs write only with --update
                    # (the default) so a monitor pass refreshes the stored snapshot.
                    if update or previous is None:
                        save_snapshot(snapshot_dir, compared["snapshot"])
            results.append(compared)
        except (FirecrawlError, OSError, json.JSONDecodeError) as exc:
            results.append(
                {
                    "id": page["id"],
                    "provider": page["provider"],
                    "url": page["url"],
                    "status": "error",
                    "changed": False,
                    "error": str(exc),
                    "added": 0,
                    "removed": 0,
                    "price_lines_added": [],
                    "price_lines_removed": [],
                    "unified_diff": "",
                }
            )
    return {
        "mode": mode,
        "checked_at": stamp,
        "snapshot_dir": str(snapshot_dir),
        "pages": results,
        "changed": any(page.get("status") == "changed" for page in results),
        "errors": any(page.get("status") == "error" for page in results),
    }


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Scrape official LLM pricing pages with the Firecrawl /v1/scrape API, "
            "store Markdown snapshots, and report pricing-page diffs."
        )
    )
    parser.add_argument(
        "--providers",
        default="openai,anthropic,gemini",
        help="Comma-separated page ids (default: openai,anthropic,gemini)",
    )
    parser.add_argument(
        "--snapshot-dir",
        default=str(DEFAULT_SNAPSHOT_DIR),
        help="Directory for normalized JSON snapshots",
    )
    parser.add_argument(
        "--api-url",
        default=os.environ.get("FIRECRAWL_SCRAPE_URL", DEFAULT_SCRAPE_URL),
        help="Firecrawl scrape endpoint (default: /v1/scrape)",
    )
    parser.add_argument(
        "--sample",
        action="store_true",
        help="Diff bundled sample Markdown; no API key and no network",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Skip the network; compare fixtures (or existing snapshots) without an API key",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the report as JSON",
    )
    parser.add_argument(
        "--no-update",
        action="store_true",
        help="Do not overwrite existing snapshots after a live scrape",
    )
    parser.add_argument(
        "--fail-on-change",
        action="store_true",
        help="Exit with status 2 when any page changed",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="HTTP timeout in seconds for each Firecrawl scrape",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None, http_post_fn: HttpPost | None = None) -> int:
    args = parse_args(argv)
    try:
        pages = select_pages(args.providers.split(","))
    except FirecrawlError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.sample:
        mode = "sample"
    elif args.dry_run:
        mode = "dry-run"
    else:
        mode = "live"

    snapshot_dir = Path(args.snapshot_dir)
    persist = mode == "live"
    api_key = os.environ.get("FIRECRAWL_API_KEY", "").strip() or None

    if mode == "live" and not api_key:
        print(
            "FIRECRAWL_API_KEY is not set. Use --sample or --dry-run to see diffs offline, "
            "or export a key from https://firecrawl.link/mPFqdkA "
            "(Affiliate link: we may earn a commission at no extra cost to you).",
            file=sys.stderr,
        )
        return 1

    # --timeout is applied by wrapping the poster so scrape_page stays simple.
    poster = http_post_fn
    if poster is None and mode == "live":
        timeout = args.timeout

        def poster(url: str, headers: Mapping[str, str], payload: Mapping[str, Any], _timeout: float) -> tuple[int, Any]:
            return http_post(url, headers, payload, timeout)

    report = run_monitor(
        pages=pages,
        snapshot_dir=snapshot_dir,
        mode=mode,
        api_key=api_key,
        scrape_url=args.api_url,
        http_post_fn=poster,
        update=not args.no_update,
        persist=persist,
    )
    if args.json:
        json.dump(public_report(report), sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(render_human(report))

    if report["errors"]:
        return 1
    if args.fail_on_change and report["changed"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
