"""Shared data access for the web UI — reads the same files the CLI writes."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from rootfinder import decisions as dec
from rootfinder import store
from rootfinder.imagehash import hamming, phash_file

NEAR = 8


def catalogue() -> dict:
    return store.catalogue_load()


def catalogue_reviewed() -> dict:
    """Same catalogue, but candidates trimmed to only those with a Kept ad,
    and each candidate's examples narrowed to the kept ones."""
    cat = store.catalogue_load()
    D = dec.load()
    kept = {aid for aid, v in D.items() if v.get("status") == "works"}
    out = []
    for c in cat.get("candidates", []):
        kept_ex = [e for e in (c.get("examples") or []) if e.get("ad_id") in kept]
        if kept_ex:
            out.append({**c, "examples": kept_ex, "_total_examples": len(c.get("examples") or [])})
    cat = dict(cat)
    cat["candidates"] = sorted(out, key=lambda c: len(c["examples"]), reverse=True)
    return cat


def days_running(m: dict) -> int:
    s = (m.get("start_time") or "")[:10]
    try:
        d = datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
        return max((datetime.now(timezone.utc) - d).days, 0)
    except ValueError:
        return 0


@lru_cache(maxsize=4096)
def _phash_cached(path: str, mtime: float) -> str | None:
    return phash_file(path)


def ph(m: dict) -> str | None:
    if m.get("image_phash"):
        return m["image_phash"]
    p = m.get("image")
    if not p or str(p).startswith("http"):
        return None
    try:
        mt = Path(p).stat().st_mtime
    except OSError:
        return None
    return _phash_cached(p, mt)


def all_matches() -> list[dict]:
    out = store.matches_all()
    for m in out:
        m["_days"] = days_running(m)
    return out


def _auto_carry(real: list[dict]) -> int:
    D = dec.load()
    decided_ph = dec.decided_phashes()
    n = 0
    for m in real:
        if m["ad_id"] in D:
            continue
        h = ph(m)
        for phash, info in decided_ph.items():
            if hamming(h, phash) <= NEAR:
                dec.set_decision(m["ad_id"], info["status"], root_id=info.get("root_id"),
                                 note="auto (same creative)", phash=h)
                n += 1
                break
    return n


def cluster(items: list[dict]) -> list[list[dict]]:
    clusters: list[list[dict]] = []
    for m in items:
        h = ph(m)
        for c in clusters:
            if hamming(h, ph(c[0])) <= NEAR:
                c.append(m)
                break
        else:
            clusters.append([m])
    return clusters


def review_state():
    """Returns (pending_clusters, approved, maybe, D, auto_count)."""
    matches = all_matches()
    real = [m for m in matches if not m.get("is_noise")]
    auto = _auto_carry(real)
    D = dec.load()
    pending = [m for m in real if m["ad_id"] not in D]
    approved = [m for m in real if D.get(m["ad_id"], {}).get("status") == "works"]
    maybe = [m for m in real if D.get(m["ad_id"], {}).get("status") == "maybe"]
    clusters = cluster(pending)
    return clusters, approved, maybe, D, auto


def review_state_paged(page: int = 1, page_size: int = 100,
                       fit: str = "", brand: str = ""):
    """Paginated review — only fetches one page from Firestore.
    Returns dict with cards, pagination info, and filter counts."""
    page_matches, total_non_noise = store.matches_page(page, page_size)
    for m in page_matches:
        m["_days"] = days_running(m)

    D = dec.load()
    pending = [m for m in page_matches if m["ad_id"] not in D]

    if brand:
        b = brand.lower()
        pending = [m for m in pending
                   if b in (m.get("_competitor_file") or "").lower()
                   or b in (m.get("page_name") or "").lower()]

    fit_counts = {"yes": 0, "conditional": 0, "no": 0}
    for m in pending:
        f = ((m.get("root") or {}).get("fits_our_brand") or "").lower()
        if f in fit_counts:
            fit_counts[f] += 1

    if fit in ("yes", "conditional", "no"):
        shown = [m for m in pending
                 if ((m.get("root") or {}).get("fits_our_brand") or "").lower() == fit]
    else:
        shown = pending

    cards = [{
        "lead": m,
        "ids": [m["ad_id"]],
        "copies": 1,
        "root": m.get("root") or {},
        "phash": ph(m),
    } for m in shown]

    n_pages = max(1, -(-total_non_noise // page_size))

    return {
        "cards": cards,
        "fit": fit,
        "fit_counts": fit_counts,
        "brand": brand,
        "page": page,
        "n_pages": n_pages,
        "page_size": page_size,
        "n_pending": len(pending),
        "n_unique": len(pending),
        "n_shown": len(shown),
        "n_approved": 0,
        "n_maybe": 0,
        "auto": 0,
    }
