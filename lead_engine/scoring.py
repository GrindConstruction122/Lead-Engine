"""Lead scoring for a GC targeting $250K–$1M commercial, residential and municipal work.

Score 0–100. The weights are a starting point: tune them after the client reviews
the first 4–6 weeks of leads. Nothing here is a fact about a project; it ranks follow-up.
"""
from __future__ import annotations

import re

TARGET_LOW, TARGET_HIGH = 250_000, 1_000_000

STAGE_POINTS = {   # best time to reach out = preliminary through approved
    "sketch": 10, "preliminary": 30, "public_hearing": 30, "final": 35,
    "approved": 30, "bid": 35, "other": 5,
}
MARKET_POINTS = {"commercial": 20, "residential": 15, "municipal": 20, None: 5}

SMALL_WORK = re.compile(r"(?i)\b(shed|deck|pool|fence|sign permit|solar panel|generator|lot line)\b")
TOO_BIG = re.compile(r"(?i)\b(warehouse|distribution center|logistics|data center|\d{3,},?\d{3} ?(sf|square))")


def size_points(p: dict) -> int:
    low, high = p.get("est_value_low"), p.get("est_value_high")
    if low or high:
        mid = ((low or high) + (high or low)) / 2
        if TARGET_LOW <= mid <= TARGET_HIGH:
            return 35
        if TARGET_LOW * 0.6 <= mid <= TARGET_HIGH * 1.5:
            return 20
        return 0
    sf, lots = p.get("building_sf"), p.get("lots")
    if sf:
        return 30 if 1_500 <= sf <= 12_000 else (10 if sf <= 20_000 else 0)
    if lots:
        return 25 if 1 <= lots <= 10 else 5
    return 10  # unknown size: keep it visible, rank it lower


def score(p: dict) -> int:
    text = f"{p.get('name', '')} {p.get('description', '')} {p.get('project_type', '')}"
    if SMALL_WORK.search(text) and not p.get("building_sf"):
        return 5
    s = STAGE_POINTS.get(p.get("stage"), 5) + MARKET_POINTS.get(p.get("market"), 5) + size_points(p)
    if TOO_BIG.search(text):
        s -= 30
    if p.get("engineer"):
        s += 5   # a named engineer is someone to call
    return max(0, min(100, s))
