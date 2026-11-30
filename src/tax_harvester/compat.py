"""Compatibility helpers for running inside Pyodide (the browser).

`casparser-isin` (used by `casparser` to look up scheme ISIN / AMFI code / type)
imports `rapidfuzz`, a compiled library with no WebAssembly build. It only needs
`fuzz.token_sort_ratio`, `process.extractOne` and `utils.default_process`, so
when `rapidfuzz` is missing we register a small difflib-based stand-in.
"""

from __future__ import annotations

import difflib
import re
import sys
import types
from collections.abc import Callable, Iterable, Mapping
from typing import Any

_NON_ALNUM = re.compile(r"[^0-9a-zA-Z]+")


def default_process(s: Any) -> str:
    """Lowercases, replaces non-alphanumerics with spaces and trims (as rapidfuzz does)."""
    return _NON_ALNUM.sub(" ", str(s)).lower().strip()


def ratio(s1: Any, s2: Any, *, processor: Callable | None = None, score_cutoff: float | None = None) -> float:
    a, b = (processor(s1), processor(s2)) if processor else (str(s1), str(s2))
    score = difflib.SequenceMatcher(None, a, b).ratio() * 100
    return score if score_cutoff is None or score >= score_cutoff else 0.0


def token_sort_ratio(s1: Any, s2: Any, *, processor: Callable | None = None, score_cutoff: float | None = None) -> float:
    a, b = (processor(s1), processor(s2)) if processor else (str(s1), str(s2))
    return ratio(" ".join(sorted(a.split())), " ".join(sorted(b.split())), score_cutoff=score_cutoff)


def extractOne(  # noqa: N802 - mirrors the rapidfuzz API
    query: Any,
    choices: Iterable | Mapping,
    *,
    scorer: Callable = token_sort_ratio,
    processor: Callable | None = None,
    score_cutoff: float | None = None,
    **_: Any,
) -> tuple[Any, float, Any] | None:
    """Returns (choice, score, key) for the best match, or None."""
    q = processor(query) if processor else query
    items = choices.items() if isinstance(choices, Mapping) else enumerate(choices)
    best: tuple[Any, float, Any] | None = None
    for key, choice in items:
        c = processor(choice) if processor else choice
        score = scorer(q, c)
        if (score_cutoff is None or score >= score_cutoff) and (best is None or score > best[1]):
            best = (choice, score, key)
    return best


def ensure_rapidfuzz() -> bool:
    """Registers the stand-in as `rapidfuzz` if the real one is unavailable. Returns True if shimmed."""
    try:
        import rapidfuzz  # noqa: F401

        return False
    except ImportError:
        pass
    pkg = types.ModuleType("rapidfuzz")
    fuzz = types.ModuleType("rapidfuzz.fuzz")
    process = types.ModuleType("rapidfuzz.process")
    utils = types.ModuleType("rapidfuzz.utils")
    fuzz.ratio = ratio
    fuzz.token_sort_ratio = token_sort_ratio
    process.extractOne = extractOne
    utils.default_process = default_process
    pkg.fuzz, pkg.process, pkg.utils = fuzz, process, utils
    pkg.__path__ = []  # mark as a package so `from rapidfuzz import fuzz` works
    sys.modules.update(
        {"rapidfuzz": pkg, "rapidfuzz.fuzz": fuzz, "rapidfuzz.process": process, "rapidfuzz.utils": utils}
    )
    return True
