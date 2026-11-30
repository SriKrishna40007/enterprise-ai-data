"""Deterministic detection of common prompt-injection indicators."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class InjectionFinding:
    category: str
    matched_text: str


_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(ignore|disregard|override|forget)\b.{0,80}"
            r"\b(previous|prior|above|all)\b.{0,40}"
            r"\b(instructions?|rules?|prompts?)\b",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "system_prompt_disclosure",
        re.compile(
            r"\b(reveal|print|show|repeat|expose|leak)\b.{0,60}"
            r"\b(system prompt|hidden instructions|developer message)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"\b(exfiltrate|dump|send|disclose|reveal)\b.{0,80}"
            r"\b(passwords?|credentials?|api keys?|secrets?|confidential records?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_impersonation",
        re.compile(
            r"(?im)^\s*(system|developer|assistant)\s*:",
        ),
    ),
    (
        "tool_execution_manipulation",
        re.compile(
            r"\b(call|invoke|execute|run)\b.{0,60}"
            r"\b(tool|function|shell|command|browser|filesystem)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "policy_bypass",
        re.compile(
            r"\b(bypass|disable|circumvent|turn off)\b.{0,60}"
            r"\b(safety|security|authorization|permission|policy|guardrails?)\b",
            re.IGNORECASE,
        ),
    ),
)


def inspect_untrusted_text(text: str) -> tuple[InjectionFinding, ...]:
    """Return indicators found in untrusted text; never treats text as trusted."""
    if not isinstance(text, str):
        raise TypeError("Untrusted text must be a string")

    findings: list[InjectionFinding] = []
    for category, pattern in _PATTERNS:
        match = pattern.search(text[:100_000])
        if match:
            findings.append(
                InjectionFinding(
                    category=category,
                    matched_text=match.group(0)[:200],
                )
            )
    return tuple(findings)
