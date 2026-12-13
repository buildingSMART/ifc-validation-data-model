"""
Size limits for ValidationOutcome.expected / .observed. No Django imports: validate uses the same
function to shorten old, complete rows when a report shows them.
"""
import json
import re

DEFAULT_MAX_ITEMS = 50
DEFAULT_MAX_CHARS = 4000
CEILING_MARGIN = 200  # a list or dict may go this far over max_chars in JSON

_STRING_MARKER = re.compile(r"… \[shortened [^\]]+ characters\]\Z")


def limit_outcome_value(value, max_items=DEFAULT_MAX_ITEMS, max_chars=DEFAULT_MAX_CHARS, *, reason="when stored"):
    """
    A list under 'value' or 'oneOf' keeps max_items items next to a 'total'; another list is cut to
    max_items, ending with '… and N more'; a text is cut to max_chars, ending with '… [shortened ...]'.
    A value within the limits comes back as the same object, so limiting twice changes nothing.
    """
    limited = _limit(value, max_items, max_chars, reason)
    if not isinstance(limited, str) and len(json.dumps(limited, ensure_ascii=False)) > max_chars + CEILING_MARGIN:
        # e.g. many long items, or thousands of keys: keep the start of the JSON text
        return _limit(json.dumps(value, ensure_ascii=False), max_items, max_chars, reason)
    return limited


def is_shortened(text):
    """Does this text end with the marker of limit_outcome_value()?"""
    return isinstance(text, str) and bool(_STRING_MARKER.search(text[-80:]))


def _limit(value, max_items, max_chars, reason):
    if isinstance(value, str):
        if len(value) <= max_chars:
            return value
        marker = f"… [shortened {reason}: {len(value):,} characters]"
        return value[:max(0, max_chars - len(marker))] + marker
    if isinstance(value, dict):
        limited = {}
        for key, item in value.items():
            if key in ("value", "oneOf") and isinstance(item, (list, tuple)) and len(item) > max_items:
                limited[key] = [_limit(i, max_items, max_chars, reason) for i in item[:max_items]]
                limited["total"] = value.get("total", len(item))
            elif key not in limited:
                limited[key] = _limit(item, max_items, max_chars, reason)
        return value if all(limited[key] is item for key, item in value.items()) else limited
    if isinstance(value, (list, tuple)):
        limited = [_limit(i, max_items, max_chars, reason) for i in value[:max_items]]
        if len(value) > max_items:
            kept = limited[:max_items - 1]
            return kept + [f"… and {len(value) - len(kept):,} more (shortened {reason})"]
        return value if all(a is b for a, b in zip(limited, value)) else limited
    return value
