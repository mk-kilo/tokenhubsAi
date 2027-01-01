"""Minimal MCP server over stdio for tokenhubs (JSON-RPC 2.0, newline-delimited).

Standard library only. Start it with `tokenhubs mcp`, `tokenhubs-mcp` or `python -m tokenhubs.mcp`.
Only stdout carries protocol messages; diagnostics go to stderr.
"""
from __future__ import annotations

import json
import sys
from typing import Any, Dict, Optional, TextIO

from . import __version__
from .mcp_pricing import (BASIS, DEFAULT_COMPARE, McpInputError, compare_models, estimate_monthly_cost,
                          list_models)

SERVER_NAME = "tokenhubs"
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

_WORKLOAD_PROPS: Dict[str, Any] = {
    "input_tokens_per_req": {"type": "number", "minimum": 0, "default": 8000,
                             "description": "Input tokens per request (prompt, including any cached part)."},
    "output_tokens_per_req": {"type": "number", "minimum": 0, "default": 1500,
                              "description": "Output tokens per request (include thinking tokens)."},
    "volume": {"type": "number", "minimum": 0, "default": 3000, "description": "Requests per unit."},
    "unit": {"type": "string", "enum": ["day", "month"], "default": "month",
             "description": "Volume unit. 'day' is multiplied by 30 for the monthly total, as on tokenhubs.dev."},
    "cache_read_pct": {"type": "number", "minimum": 0, "maximum": 100, "default": 0,
                       "description": "Percent of input tokens served from the prompt cache (cache hits), 0-100."},
    "cache_write_pct": {"type": "number", "minimum": 0, "maximum": 100, "default": 0,
                        "description": "Optional percent of input tokens newly written to the cache, 0-100. "
                                       "cache_read_pct + cache_write_pct cannot exceed 100. From 2027-01-12, eligible "
                                       "Gemini 4 Standard writes cost 1.25x the input price; otherwise writes are "
                                       "billed at the base input rate."},
    "batch": {"type": "boolean", "default": False,
              "description": "Price with the Batch API where the provider officially lists a Batch price "
                             "(for example 50% of standard for OpenAI, Anthropic and Google)."},
    "tier": {"type": "string", "enum": ["auto", "standard", "long"], "default": "auto",
             "description": "Prompt-length tier, matching tokenhubs.dev. 'auto' (default) uses input tokens "
                            "per request; 'standard' or 'long' forces that tier where the provider lists one."},
    "effective_date": {"type": "string", "default": "current",
                       "description": "Price date: 'current' (today, UTC), 'YYYY-MM' or 'YYYY-MM-DD'. Use '2027-01' "
                                      "or '2027-01-01' for prices from January 1, 2027 (Gemini 3.8 Flash doubles) and "
                                      "'2027-01-12' for Gemini 4 paid cache writes."},
}

_MODEL_DESC = ("Model id as used by tokenhubs.dev, e.g. claude-sonnet-5-6, claude-opus-5-6, gpt-5.5, "
               "gemini-4-hydrogen, gemini-3.8-flash, deepseek-flash-offpeak. Names such as 'Claude Sonnet 5.6' "
               "and provider/model ids are also accepted. Call list_models for all ids.")

TOOLS = [
    {
        "name": "estimate_monthly_cost",
        "title": "Estimate monthly LLM API cost",
        "description": "Estimate the monthly cost of an LLM API workload for one model: uncached input, cache reads, "
                       "cache writes and output, plus a clickable tokenhubs.dev verification link prefilled with "
                       "the workload. " + BASIS,
        "inputSchema": {
            "type": "object",
            "properties": {"model": {"type": "string", "description": _MODEL_DESC}, **_WORKLOAD_PROPS},
            "required": ["model"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "compare_models",
        "title": "Compare monthly LLM API costs",
        "description": "Compare the monthly cost of one workload across several models, ranked lowest first, each with "
                       "its tokenhubs.dev calculator link, plus a clickable verification link for the shared workload. "
                       "Without 'models', compares common coding/agent models: "
                       + ", ".join(DEFAULT_COMPARE) + ". " + BASIS,
        "inputSchema": {
            "type": "object",
            "properties": {"models": {"type": "array", "items": {"type": "string"},
                                      "description": "Model ids to compare (default: common coding/agent models)."},
                           **_WORKLOAD_PROPS},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "list_models",
        "title": "List models and official list prices",
        "description": "List the model ids, providers and bundled official list prices per 1M tokens (input, output, "
                       "cache read) and Batch multipliers. " + BASIS,
        "inputSchema": {
            "type": "object",
            "properties": {"provider": {"type": "string", "description": "Optional provider filter, e.g. Anthropic."}},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]

_HANDLERS = {"estimate_monthly_cost": estimate_monthly_cost, "compare_models": compare_models,
             "list_models": list_models}


def _result(id_: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _error(id_: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def _tool_result(payload: Dict[str, Any], is_error: bool = False) -> Dict[str, Any]:
    # Keep the JSON body first so existing callers can json.loads(content[0].text).
    # Append the verification URL as its own text item so editors can click it.
    content = [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=False)}]
    url = payload.get("verification_url") if not is_error else None
    if isinstance(url, str) and url.startswith("https://tokenhubs.dev/"):
        content.append({"type": "text", "text": url})
    res: Dict[str, Any] = {"content": content, "isError": is_error}
    if not is_error:
        res["structuredContent"] = payload
    return res


def handle(msg: Any) -> Optional[Dict[str, Any]]:
    """Handle one decoded JSON-RPC message; return the response, or None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        id_ = msg.get("id") if isinstance(msg, dict) else None
        return _error(id_, -32600, "invalid request")
    method = msg["method"]
    is_notification = "id" not in msg
    id_ = msg.get("id")
    params = msg.get("params") or {}
    if is_notification:
        return None  # notifications/initialized, notifications/cancelled, ...
    if method == "initialize":
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return _result(id_, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": "TokenHubs LLM API cost", "version": __version__},
            "instructions": "Estimate and compare monthly LLM API costs. " + BASIS,
        })
    if method == "ping":
        return _result(id_, {})
    if method == "tools/list":
        return _result(id_, {"tools": TOOLS})
    if method == "tools/call":
        if not isinstance(params, dict):
            return _error(id_, -32602, "params must be an object")
        name = params.get("name")
        args = params.get("arguments") or {}
        if name not in _HANDLERS:
            return _error(id_, -32602, "unknown tool %r" % name)
        if not isinstance(args, dict):
            return _result(id_, _tool_result({"error": "arguments must be an object"}, True))
        try:
            return _result(id_, _tool_result(_HANDLERS[name](args)))
        except McpInputError as exc:
            return _result(id_, _tool_result({"error": str(exc)}, True))
        except Exception as exc:  # never crash the server on a bad call
            return _result(id_, _tool_result({"error": "internal error: %s" % exc}, True))
    return _error(id_, -32601, "method not found: %s" % method)


def serve(stdin: Optional[TextIO] = None, stdout: Optional[TextIO] = None) -> int:
    inp = stdin or sys.stdin
    out = stdout or sys.stdout
    for line in inp:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp: Optional[Any] = _error(None, -32700, "parse error")
        else:
            if isinstance(msg, list):  # batching was removed in protocol 2025-06-18; answer each item
                resp = [r for r in (handle(m) for m in msg) if r is not None] or None
            else:
                resp = handle(msg)
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()
    return 0


def main() -> int:
    try:
        return serve()
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
