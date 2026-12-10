"""Local token counting. Approximate by default (stdlib only); uses tiktoken o200k_base for OpenAI
models when the optional `tiktoken` package is installed. Counts for non-OpenAI models are always approximate."""
from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".mypy_cache",
             ".pytest_cache", ".idea", ".vscode", "dist", "build", ".next", "target", ".cache"}
SKIP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z",
            ".tar", ".whl", ".so", ".dylib", ".dll", ".exe", ".bin", ".class", ".jar", ".pyc", ".o", ".a", ".woff",
            ".woff2", ".ttf", ".otf", ".mp3", ".mp4", ".mov", ".wav", ".sqlite", ".db", ".lock"}
MAX_FILE_BYTES = 2_000_000

_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]")


def approx_tokens(text: str) -> int:
    """Rough token estimate: ~1 token per CJK character, ~4 characters per token for everything else.
    This is a heuristic, not any model's tokenizer."""
    cjk = len(_CJK.findall(text))
    rest = len(text) - cjk
    return cjk + (rest + 3) // 4


def tiktoken_counter() -> Optional[Callable[[str], int]]:
    try:
        import tiktoken  # type: ignore
    except Exception:
        return None
    try:
        enc = tiktoken.get_encoding("o200k_base")
    except Exception:  # e.g. encoding file not cached and no network
        return None
    return lambda s: len(enc.encode(s, disallowed_special=()))


def _gitignore_patterns(root: str) -> List[str]:
    path = os.path.join(root, ".gitignore")
    pats: List[str] = []
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and not line.startswith("!"):
                    pats.append(line.rstrip("/").lstrip("/"))
    return pats


def _ignored(rel: str, name: str, pats: List[str]) -> bool:
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) for p in pats)


def _is_binary(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return b"\0" in f.read(8192)
    except OSError:
        return True


@dataclass
class TextSet:
    texts: List[Tuple[str, str]] = field(default_factory=list)   # (name, text)
    skipped: Dict[str, int] = field(default_factory=dict)        # reason -> count

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1


def collect(path: str) -> TextSet:
    """Read a file or walk a directory (skipping VCS/dependency/build dirs, binaries, big files, root .gitignore)."""
    ts = TextSet()
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            ts.texts.append((path, f.read()))
        return ts
    if not os.path.isdir(path):
        raise OSError("no such file or directory: %s" % path)
    pats = _gitignore_patterns(path)
    for dirpath, dirnames, filenames in os.walk(path):
        rel_dir = os.path.relpath(dirpath, path)
        keep = []
        for d in sorted(dirnames):
            rel = os.path.normpath(os.path.join(rel_dir, d))
            if d in SKIP_DIRS or _ignored(rel, d, pats):
                ts.skip("ignored directory")
            else:
                keep.append(d)
        dirnames[:] = keep
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            rel = os.path.normpath(os.path.join(rel_dir, fn))
            if _ignored(rel, fn, pats):
                ts.skip("gitignored")
            elif os.path.splitext(fn)[1].lower() in SKIP_EXT:
                ts.skip("binary/lock extension")
            elif os.path.islink(full) or not os.path.isfile(full):
                ts.skip("not a regular file")
            elif os.path.getsize(full) > MAX_FILE_BYTES:
                ts.skip("larger than 2 MB")
            elif _is_binary(full):
                ts.skip("binary content")
            else:
                with open(full, encoding="utf-8", errors="replace") as f:
                    ts.texts.append((rel, f.read()))
    return ts


@dataclass
class Counts:
    files: int
    chars: int
    approx: int
    o200k: Optional[int]   # tiktoken o200k_base count, when tiktoken is available
    skipped: Dict[str, int]


def count_texts(ts: TextSet, use_tiktoken: bool = True) -> Counts:
    enc = tiktoken_counter() if use_tiktoken else None
    chars = sum(len(t) for _, t in ts.texts)
    approx = sum(approx_tokens(t) for _, t in ts.texts)
    o200k = sum(enc(t) for _, t in ts.texts) if enc else None
    return Counts(files=len(ts.texts), chars=chars, approx=approx, o200k=o200k, skipped=dict(ts.skipped))
