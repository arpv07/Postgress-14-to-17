"""Type rules shared by the planner and the mapping agent."""

from __future__ import annotations

import re

_INT_RANK = {"smallint": 1, "integer": 2, "bigint": 3}


def is_safe_widening(source: str, target: str) -> bool:
    """True when every value of the source type fits in the target type."""
    if source == target:
        return True
    if source in _INT_RANK and target in _INT_RANK:
        return _INT_RANK[target] >= _INT_RANK[source]
    varchar = r"character varying(?:\((\d+)\))?"
    s, t = re.fullmatch(varchar, source), re.fullmatch(varchar, target)
    if s and target == "text":
        return True
    if s and t:
        return t.group(1) is None or (s.group(1) is not None and int(t.group(1)) >= int(s.group(1)))
    if source.startswith("numeric") and target == "numeric":
        return True
    return False
