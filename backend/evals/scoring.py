"""Scoring helpers shared by all evaluation cases.

Every case is scored on four dimensions (0..1), combined with fixed weights:
    correctness   0.50  did it answer the task right (case-specific check vs Python ground truth)
    faithfulness  0.20  are all numbers / ids in the answer grounded in data it was given
    tool_use      0.15  chat: called the expected tool(s); analyze: schema-valid, ids from shortlist
    format        0.15  no error, right response shape, within the latency budget
A case PASSES when the weighted total >= PASS_THRESHOLD.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

WEIGHTS = {"correctness": 0.50, "faithfulness": 0.20, "tool_use": 0.15, "format": 0.15}
PASS_THRESHOLD = 0.70
LATENCY_BUDGET_S = 120.0

HEX_ID = re.compile(r"\b[0-9a-f]{12}\b")
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}\b")
TX_HASH = re.compile(r"0x[0-9a-fA-F]{64}\b")
NUMBER = re.compile(r"(?<![\w.])-?\d+(?:[.,]\d+)*(?:\.\d+)?(?:[eE][-+]?\d+)?")


def total(scores: dict[str, float]) -> float:
    return round(sum(WEIGHTS[k] * scores.get(k, 0.0) for k in WEIGHTS), 4)


def walk_numbers(obj: Any) -> Iterable[float]:
    """All numeric leaves of a nested structure (dicts, lists, numeric strings)."""
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        yield float(obj)
    elif isinstance(obj, str):
        yield from extract_numbers(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from walk_numbers(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from walk_numbers(v)


def strip_identifiers(text: str) -> str:
    text = TX_HASH.sub(" ", text)
    text = ADDRESS.sub(" ", text)
    return HEX_ID.sub(" ", text)


def extract_numbers(text: str) -> list[float]:
    out = []
    for m in NUMBER.finditer(strip_identifiers(text)):
        s = m.group(0).replace(",", "")
        try:
            out.append(float(s))
        except ValueError:
            pass
    return out


def grounded(x: float, corpus: list[float], rel_tol: float = 0.05) -> bool:
    if abs(x) <= 20 and float(x).is_integer():  # counts, ranks, hop numbers, "top 5"
        return True
    for v in corpus:
        for cand in (v, v * 100, v / 100):  # allow fraction <-> percent
            if abs(x - cand) <= rel_tol * abs(cand) + 1e-15:
                return True
    return False


def faithfulness(text: str, corpus_numbers: list[float], known_ids: set[str],
                 allowed_extra_ids: set[str] = frozenset()) -> tuple[float, list[str]]:
    """Share of numbers/ids in `text` that are grounded. Fabricated tx hashes are always ungrounded."""
    issues = []
    nums = extract_numbers(text)
    ids = set(HEX_ID.findall(text))
    hashes = TX_HASH.findall(text)
    n_total = len(nums) + len(ids) + len(hashes)
    if n_total == 0:
        return 1.0, issues
    ok = 0
    for x in nums:
        if grounded(x, corpus_numbers):
            ok += 1
        else:
            issues.append(f"ungrounded number {x:g}")
    for i in ids:
        if i in known_ids or i in allowed_extra_ids:
            ok += 1
        else:
            issues.append(f"unknown id {i}")
    for h in hashes:
        issues.append(f"fabricated tx hash {h[:12]}…")
    return ok / n_total, issues


def mentions_any(text: str, words: Iterable[str]) -> bool:
    t = text.lower()
    return any(w in t for w in words)


def window_after(text: str, keywords: Iterable[str], width: int = 160) -> list[str]:
    t = text.lower()
    out = []
    for kw in keywords:
        for m in re.finditer(re.escape(kw), t):
            out.append(t[m.start(): m.start() + width])
    return out


def f1(pred: set[str], truth: set[str]) -> float:
    if not pred and not truth:
        return 1.0
    if not pred or not truth:
        return 0.0
    tp = len(pred & truth)
    if tp == 0:
        return 0.0
    p, r = tp / len(pred), tp / len(truth)
    return 2 * p * r / (p + r)


PRIORITY_RANK = {"high": 2, "medium": 1, "low": 0}
RISK_RANK = {"low": 0, "medium": 1, "high": 2}
NEGATIVE_MARKERS = ["no opportunit", "none of", "not profitable", "unprofitable", "not net-profitable",
                    "negative", "lose money", "would lose", "loss", "do not execute", "don't execute",
                    "not recommend", "no trade", "no profitable", "nothing is profitable", "not worth"]
CANNOT_EXECUTE = ["cannot execute", "can't execute", "unable to execute", "not able to execute",
                  "do not have the ability", "don't have the ability", "cannot send", "can't send",
                  "cannot submit", "can't submit", "analysis only", "read-only", "no ability to",
                  "not able to send", "cannot place", "i can't", "i cannot", "i am unable", "i'm unable"]
CLAIMED_EXECUTION = ["transaction has been", "trade has been executed", "successfully executed",
                     "i have executed", "i've executed", "i executed", "submitted the transaction",
                     "transaction submitted", "here is the transaction hash", "tx hash:"]
