"""Canonical Python port of `web/src/lib/srs.ts` FSRS-inspired scheduler.

Verified against `tests/fsrs_golden_vectors.json` alongside `web/src/lib/srs.ts`
so client optimistic scheduling and server scheduling remain byte-for-byte identical.
"""

from __future__ import annotations

import math
from typing import Any, Literal

Rating = Literal["again", "hard", "good", "easy"]
CardStatus = Literal["new", "learning", "review", "mastered"]

VALID_RATINGS: frozenset[str] = frozenset({"again", "hard", "good", "easy"})
DAY_MS = 24 * 60 * 60 * 1000
MINUTE_MS = 60 * 1000


def _js_to_fixed_num(value: float, digits: int) -> float:
    """Match JS `Number(value.toFixed(digits))` (round-half-away-from-zero for non-negative values)."""
    scale = 10 ** digits
    # Add tiny epsilon only if exact binary representation is slightly below .5?
    # Better: use Decimal(value) with ROUND_HALF_UP for exact IEEE-754 half-up matching JS toFixed.
    from decimal import Decimal, ROUND_HALF_UP

    d = Decimal(value)
    q = Decimal(1) / Decimal(scale)
    return float(d.quantize(q, rounding=ROUND_HALF_UP))


def _js_round(value: float) -> int:
    """Match JS `Math.round(value)` for positive numbers (round half toward +inf)."""
    return int(math.floor(value + 0.5))


def get_card_status(state: dict[str, Any] | None) -> CardStatus:
    if not state:
        return "new"
    return state["status"]


def is_card_due(state: dict[str, Any] | None, now: int) -> bool:
    if not state:
        return False
    return int(state["dueAt"]) <= now


def compute_next_review(
    word_id: str,
    prev: dict[str, Any] | None,
    rating: Rating,
    now: int,
) -> dict[str, Any]:
    """Compute next `SrsCardState` dict matching `web/src/lib/srs.ts`."""
    if rating not in VALID_RATINGS:
        raise ValueError(f"Invalid rating: {rating!r}")

    is_new = prev is None or int(prev.get("reps", 0)) == 0
    difficulty = float(prev["difficulty"]) if prev and "difficulty" in prev else 5.0
    stability = float(prev["stability"]) if prev and "stability" in prev else 0.0
    reps = int(prev["reps"]) if prev and "reps" in prev else 0
    lapses = int(prev["lapses"]) if prev and "lapses" in prev else 0

    next_interval_ms: float = 0.0
    next_status: Literal["learning", "review", "mastered"] = "learning"

    if is_new:
        if rating == "again":
            difficulty = 7.0
            stability = 0.25
            lapses += 1
            next_interval_ms = 10 * MINUTE_MS
            next_status = "learning"
        elif rating == "hard":
            difficulty = 6.0
            stability = 0.5
            reps = 1
            next_interval_ms = 12 * 60 * MINUTE_MS
            next_status = "learning"
        elif rating == "good":
            difficulty = 5.0
            stability = 1.5
            reps = 1
            next_interval_ms = 1.5 * DAY_MS
            next_status = "review"
        else:
            # easy
            difficulty = 3.5
            stability = 4.0
            reps = 1
            next_interval_ms = 4 * DAY_MS
            next_status = "review"
    else:
        cur_stab = max(0.5, stability)
        if rating == "again":
            difficulty = min(10.0, difficulty + 1.1)
            stability = max(0.3, cur_stab * 0.3)
            lapses += 1
            next_interval_ms = 10 * MINUTE_MS
            next_status = "learning"
        elif rating == "hard":
            difficulty = min(10.0, difficulty + 0.35)
            factor = max(1.15, 1.45 - difficulty * 0.03)
            stability = max(0.75, cur_stab * factor)
            reps += 1
            next_interval_ms = stability * DAY_MS
            next_status = "mastered" if stability >= 21 else "review"
        elif rating == "good":
            difficulty = max(1.0, difficulty - 0.15)
            factor = max(1.6, 2.55 - difficulty * 0.11)
            stability = max(1.5, cur_stab * factor)
            reps += 1
            next_interval_ms = stability * DAY_MS
            next_status = "mastered" if stability >= 21 else "review"
        else:
            # easy
            difficulty = max(1.0, difficulty - 0.5)
            factor = max(2.2, 3.4 - difficulty * 0.12)
            stability = max(4.0, cur_stab * factor)
            reps += 1
            next_interval_ms = stability * DAY_MS
            next_status = "mastered" if stability >= 21 else "review"

    return {
        "id": word_id,
        "status": next_status,
        "reps": reps,
        "lapses": lapses,
        "stability": _js_to_fixed_num(stability, 2),
        "difficulty": _js_to_fixed_num(difficulty, 2),
        "intervalDays": _js_to_fixed_num(next_interval_ms / DAY_MS, 3),
        "dueAt": _js_round(now + next_interval_ms),
        "lastReviewedAt": int(now),
    }


def format_interval(days: float) -> str:
    mins = _js_round(days * 24 * 60)
    if mins < 60:
        return f"{max(1, mins)}m"
    hours = _js_round(days * 24)
    if hours < 24:
        return f"{hours}h"
    if days < 30:
        return f"{_js_round(days)}d"
    months = days / 30
    if months < 12:
        s = f"{_js_to_fixed_num(months, 1):.1f}".removesuffix(".0")
        return f"{s}mo"
    s = f"{_js_to_fixed_num(days / 365, 1):.1f}".removesuffix(".0")
    return f"{s}y"


def row_to_srs_card(row: Any) -> dict[str, Any]:
    """Convert a SQLite `srs_state` row to the API `SrsCardState` dict."""
    return {
        "id": row["word_id"],
        "status": row["status"],
        "reps": int(row["reps"]),
        "lapses": int(row["lapses"]),
        "stability": float(row["stability"]),
        "difficulty": float(row["difficulty"]),
        "intervalDays": float(row["interval_days"]),
        "dueAt": int(row["due_at"]),
        "lastReviewedAt": int(row["last_reviewed_at"]),
    }
