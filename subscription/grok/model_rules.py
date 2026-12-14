"""Grok CLI syntax shared by installation, execution and local evidence checks."""
from __future__ import annotations

import re


_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
# These are distinct canonical CLI values. The client's model menu determines
# availability. Never translate menu shortcuts or fall back to another level.
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def valid_model(model: object) -> bool:
    return (isinstance(model, str) and bool(_MODEL.fullmatch(model))
            and not model.lower().startswith(("sk-ant-", "xai-")))


def valid_effort(effort: object) -> bool:
    return isinstance(effort, str) and effort in EFFORTS
