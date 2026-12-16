"""Deterministic page sampling for long documents."""

from __future__ import annotations

import random

from .config import SEED_MAX


def derive_seed(base_seed: int, page_count: int) -> int:
    return (base_seed * 2654435761 + page_count * 40503 + 17) & SEED_MAX


def select_page_positions(
    page_count: int, max_samples: int, base_seed: int, threshold: int
) -> tuple[list[int], int] | None:
    """Return (sorted positions, derived seed) for a long document, else None.

    Every sampled set includes the first page, the last page and the middle
    page when the sample budget allows it, and fills the rest with seeded
    random distinct positions.  Positions are 1-based.
    """
    if page_count <= threshold:
        return None
    derived = derive_seed(base_seed, page_count)
    rng = random.Random(derived)
    k = max(1, min(page_count, max_samples))
    anchors = [1, page_count, (page_count + 1) // 2]
    if k >= 3:
        chosen = list(dict.fromkeys(anchors))
        remaining = k - len(chosen)
        if remaining > 0:
            pool = [p for p in range(1, page_count + 1) if p not in chosen]
            chosen.extend(rng.sample(pool, min(remaining, len(pool))))
    else:
        chosen = rng.sample(range(1, page_count + 1), k)
    return sorted(set(chosen))[:k], derived
