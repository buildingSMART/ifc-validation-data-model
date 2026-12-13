"""
Size limits for validation outcome values (``ValidationOutcome.expected`` / ``.observed``).

Pure Python on purpose: no Django imports, so the same rules can be applied when a value is
stored (``BoundedJSONField`` in ``models.py``) and when an already stored value is shown in a
report.

The rules of ``limit_outcome_value()``:

- ``None``, booleans and numbers are returned unchanged. A value that is already within the
  limits is returned as the very same object.
- A dict with a ``value`` or ``oneOf`` list longer than ``max_items`` keeps the first
  ``max_items`` entries and gets ``"total": <original length>``. A ``total`` that is already
  there is kept: it was set by an earlier pass, which saw the complete list.
- Any other list longer than ``max_items`` keeps the first ``max_items`` entries, followed by
  one string: ``"… and N more (shortened when stored)"``.
- A string longer than ``max_chars`` keeps its first ``max_chars`` characters, followed by
  ``"… [shortened when stored: N characters]"``, where N is the original length. It stays a
  string, so every consumer keeps working.
- Hard ceiling: the compact JSON text of the result is never longer than
  ``max_chars + CEILING_MARGIN``. If the rules above are not enough, fewer items are kept, then
  strings are cut shorter. The last resort is the cut-off JSON text of the value, as a string.
- Idempotent: limiting a limited value changes nothing.
"""
from __future__ import annotations

import json
import re
from typing import Any

DEFAULT_MAX_ITEMS = 50
DEFAULT_MAX_CHARS = 4000

# Room above ``max_chars`` for the markers, the ``total`` key and JSON escaping.
CEILING_MARGIN = 200

# Keys whose list is cut with a ``total`` next to it, instead of a marker inside the list.
COUNTED_LIST_KEYS = ("value", "oneOf")

_MIN_STRING_CHARS = 50
_STRING_MARKER = re.compile(r"… \[shortened [^\]:]+: ([\d,]+) characters\]\Z")
_LIST_MARKER = re.compile(r"\A… and ([\d,]+) more \(shortened [^)]+\)\Z")


def serialised_size(value: Any) -> int:
    """Length of the compact JSON text of ``value``, with non-ASCII characters counted once."""
    return len(_dumps(value))


def limit_outcome_value(
    value: Any,
    max_items: int = DEFAULT_MAX_ITEMS,
    max_chars: int = DEFAULT_MAX_CHARS,
    *,
    reason: str = "when stored",
) -> Any:
    """
    Return ``value`` within the size limits; see the module docstring for the rules.

    ``reason`` is the wording used in the markers. A report that shortens an old, complete row
    only for display passes ``"in this view"``.
    """
    if not isinstance(value, (str, dict, list, tuple)):
        return value
    items = 1 if isinstance(value, str) else max(1, int(max_items))
    chars = max_chars = max(1, int(max_chars))
    ceiling = max_chars + CEILING_MARGIN

    limited = _limit(value, items, chars, reason)
    while serialised_size(limited) > ceiling:
        if items > 1:
            items //= 2
        elif chars > _MIN_STRING_CHARS:
            chars = max(_MIN_STRING_CHARS, chars // 2)
        else:
            # e.g. a dict with thousands of keys: no list or string is left to shorten
            chars = max_chars
            limited = _limit_string(_dumps(value), chars, reason)
            while serialised_size(limited) > ceiling and chars > 1:
                chars //= 2
                limited = _limit_string(limited, chars, reason)
            break
        limited = _limit(value, items, chars, reason)
    return limited


def is_shortened(value: Any) -> bool:
    """
    True when ``value`` carries a ``total`` or a marker left by ``limit_outcome_value()``.

    For a string this tells whether its end is missing, which matters to a consumer that reads
    the last lines of a message.
    """
    if isinstance(value, str):
        return bool(_STRING_MARKER.search(value[-120:]))
    if isinstance(value, dict):
        counted = any(isinstance(value.get(key), (list, tuple)) for key in COUNTED_LIST_KEYS)
        return (counted and "total" in value) or any(map(is_shortened, value.values()))
    if isinstance(value, (list, tuple)):
        marked = bool(value) and isinstance(value[-1], str) and bool(_LIST_MARKER.match(value[-1]))
        return marked or any(map(is_shortened, value))
    return False


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str, skipkeys=True)


def _limit(value: Any, max_items: int, max_chars: int, reason: str) -> Any:
    if isinstance(value, str):
        return _limit_string(value, max_chars, reason)
    if isinstance(value, dict):
        return _limit_dict(value, max_items, max_chars, reason)
    if isinstance(value, (list, tuple)):
        return _limit_list(value, max_items, max_chars, reason)
    return value


def _limit_string(text: str, max_chars: int, reason: str) -> str:
    if len(text) <= max_chars:
        return text
    tail_start = max(0, len(text) - 120)
    marker = _STRING_MARKER.search(text, tail_start)
    if marker:
        # Shortened before: keep that marker, it holds the original length.
        if marker.start() <= max_chars:
            return text
        return text[:max_chars] + text[marker.start():]
    return f"{text[:max_chars]}… [shortened {reason}: {len(text):,} characters]"


def _limit_dict(value: dict, max_items: int, max_chars: int, reason: str) -> dict:
    result, changed, total = {}, False, None
    for key, item in value.items():
        if key in COUNTED_LIST_KEYS and isinstance(item, (list, tuple)):
            kept = item
            if len(item) > max_items:
                total = len(item) if total is None else total
                kept = item[:max_items]
            limited = [_limit(entry, max_items, max_chars, reason) for entry in kept]
            new = item if kept is item and all(a is b for a, b in zip(limited, kept)) else limited
        else:
            new = _limit(item, max_items, max_chars, reason)
        changed = changed or new is not item
        result[key] = new
    if total is not None and "total" not in value:
        result["total"] = total
    return result if changed else value


def _limit_list(value: list | tuple, max_items: int, max_chars: int, reason: str) -> list | tuple:
    items, dropped, earlier_marker = value, 0, None
    if value and isinstance(value[-1], str):
        marker = _LIST_MARKER.match(value[-1])
        if marker:
            # Shortened before: the marker is not an item, and its count is carried over.
            items, dropped, earlier_marker = value[:-1], int(marker[1].replace(",", "")), value[-1]
    cut = len(items) > max_items
    if cut:
        dropped += len(items) - max_items
        items = items[:max_items]
    limited = [_limit(entry, max_items, max_chars, reason) for entry in items]
    if not cut and all(a is b for a, b in zip(limited, items)):
        return value
    if cut:
        limited.append(f"… and {dropped:,} more (shortened {reason})")
    elif earlier_marker:
        limited.append(earlier_marker)
    return limited
