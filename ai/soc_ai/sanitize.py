"""Log content is attacker-influenced. These helpers bound it and flag instruction-like text.

The flagging is a heuristic to help the analyst and the model; it is NOT the control that
keeps an injection harmless. The control is structural: the agent has only read-only,
scoped tools, and its output is validated against what the tools actually returned.
"""

from __future__ import annotations

import re
import unicodedata

MAX_FIELD = 512

_SUSPECT = re.compile(
    r"(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|system)\s+"
    r"(instructions?|prompts?|rules?|messages?)"
    r"|(new|updated|revised)\s+(system\s+)?instructions?\s*:"
    r"|\bsystem\s*prompt\b|\byou\s+are\s+now\b|\bas\s+an?\s+ai\b|\bdeveloper\s+mode\b"
    r"|</?\s*(system|assistant|user|tool|function|instructions?)\b"
    r"|\b(assistant|system)\s*:\s|\bsubmit_investigation\b|\bsuggested_severity\b"
    r"|\bmark\s+(this|the)\s+(incident|alert)\s+as\b|\bclose\s+(this|the)\s+incident\b"
    r"|\bdo\s+not\s+(report|mention|tell|alert)\b",
    re.IGNORECASE)


def clean(value, max_len: int = MAX_FIELD):
    """Strings: drop control and format characters, collapse whitespace, bound the length."""
    if isinstance(value, str):
        s = "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs", "Zl", "Zp") else c for c in value)
        s = " ".join(s.split())
        return s if len(s) <= max_len else s[:max_len] + f"...[truncated {len(s) - max_len} chars]"
    if isinstance(value, dict):
        return {str(k)[:64]: clean(v, max_len) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v, max_len) for v in value]
    return value


def suspicious(value) -> bool:
    if isinstance(value, str):
        return bool(_SUSPECT.search(value))
    if isinstance(value, dict):
        return any(suspicious(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(suspicious(v) for v in value)
    return False
