"""
Cross-source duplicate job detection and merging.

Detects duplicate job postings across sources (Greenhouse, Ashby, SerpAPI, etc.)
using a layered matching strategy from exact match to fuzzy/semantic similarity.
"""

import logging
import re
from collections import defaultdict
from functools import lru_cache

from src.models import Job

logger = logging.getLogger(__name__)

# ── Title normalisation ──

_PUNCT = re.compile(r"[^\w\s]")
_MULTI_SPACE = re.compile(r"\s+")

# Common abbreviation mappings
_ABBREVS = {
    "p2p": "procure to pay",
    "o2c": "order to cash",
    "q2c": "quote to cash",
    "r2r": "record to report",
    "fp&a": "financial planning and analysis",
    "fpa": "financial planning and analysis",
    "mgr": "manager",
    "dir": "director",
    "vp": "vice president",
    "svp": "senior vice president",
    "ops": "operations",
    "eng": "engineering",
    "dev": "development",
    "hr": "human resources",
    "it": "information technology",
}


# Pre-compile abbreviation patterns once (avoids re-compiling per call)
_ABBREV_PATTERNS = [(re.compile(r"\b" + re.escape(abbr) + r"\b"), full) for abbr, full in _ABBREVS.items()]
_SR_PAT = re.compile(r"\bsr\.?\b")
_JR_PAT = re.compile(r"\bjr\.?\b")
_STAFF_PAT = re.compile(r"\bstaff\+?\b")


@lru_cache(maxsize=32768)
def _normalise_title(title: str) -> str:
    """Normalise a job title for fuzzy comparison."""
    t = title.lower().strip()
    for pat, full in _ABBREV_PATTERNS:
        t = pat.sub(full, t)
    t = _SR_PAT.sub("senior", t)
    t = _JR_PAT.sub("junior", t)
    t = _STAFF_PAT.sub("staff", t)
    t = _PUNCT.sub(" ", t)
    t = _MULTI_SPACE.sub(" ", t).strip()
    return t


@lru_cache(maxsize=32768)
def _title_words(title: str) -> frozenset[str]:
    """Extract word set from a normalised title."""
    return frozenset(_normalise_title(title).split())


def _word_overlap(a: set[str], b: set[str]) -> float:
    """Compute Jaccard-like word overlap between two word sets."""
    if not a or not b:
        return 0.0
    intersection = a & b
    union = a | b
    return len(intersection) / len(union)


def _normalise_location(loc: str) -> str:
    """Normalise a location string for comparison."""
    if not loc:
        return ""
    loc = loc.lower().strip()
    # Remove common suffixes
    for suffix in (", united states", ", usa", ", us"):
        loc = loc.replace(suffix, "")
    # Collapse multiple locations to a sorted set for comparison
    parts = sorted(set(p.strip() for p in loc.replace(";", ",").split(",") if p.strip()))
    return ",".join(parts)


def _locations_similar(a: str, b: str) -> bool:
    """Check if two location strings are similar enough to be the same role."""
    na, nb = _normalise_location(a), _normalise_location(b)
    if not na or not nb:
        return True  # missing location = don't disqualify
    if na == nb:
        return True
    # Check if one is a subset of the other (e.g. "SF" vs "SF, NYC, Seattle")
    parts_a = set(na.split(","))
    parts_b = set(nb.split(","))
    overlap = parts_a & parts_b
    if not overlap:
        return False
    # At least 50% overlap required (prevents matching "SF" with "LA" when both
    # are in a multi-location listing like "SF, LA, NYC")
    smaller = min(len(parts_a), len(parts_b))
    return len(overlap) / smaller >= 0.5


# ── Source preference for merge ──

_SOURCE_RANK = {
    "greenhouse": 0,
    "ashby": 1,
    "lever": 2,
    "builtin": 3,
    "serpapi": 4,
    "google_jobs": 5,
}


def _completeness_score(job: Job) -> int:
    """Score how complete a job's data is (higher = more complete)."""
    score = 0
    if job.description and len(job.description) > 100:
        score += 3
    if job.posted_date:
        score += 2
    if job.location:
        score += 1
    if job.url:
        score += 1
    return score


# ── Core dedup logic ──

def find_duplicates(jobs: list[Job], use_semantic: bool = False) -> list[list[Job]]:
    """
    Group likely-duplicate jobs together using layered matching.

    Layer 1: Exact company + title + location match
    Layer 2: Same company + 80%+ title word overlap + similar location
    Layer 3: Same company + semantic description similarity > 0.85 (optional)

    Returns list of groups, where each group has 2+ duplicate jobs.
    """
    if not jobs:
        return []

    # Index by normalised company name
    by_company: dict[str, list[Job]] = defaultdict(list)
    for job in jobs:
        key = job.company.strip().lower()
        by_company[key].append(job)

    # Track which job_ids have been assigned to a group
    assigned: set[str] = set()
    groups: list[list[Job]] = []

    for company_key, company_jobs in by_company.items():
        if len(company_jobs) < 2:
            continue

        # Build adjacency: which jobs are duplicates of which
        n = len(company_jobs)
        adj: dict[int, set[int]] = defaultdict(set)

        # Pre-compute normalised titles for this company batch
        norm_titles = [j.title.lower().strip() for j in company_jobs]
        title_word_cache = [_title_words(j.title) for j in company_jobs]

        # Group by exact normalised title for O(n) exact-match dedup
        title_groups: dict[str, list[int]] = defaultdict(list)
        for i, nt in enumerate(norm_titles):
            title_groups[nt].append(i)

        # Layer 1: exact title matches (O(n) via grouping)
        for nt, indices in title_groups.items():
            if len(indices) < 2:
                continue
            for a_idx in range(len(indices)):
                i = indices[a_idx]
                if company_jobs[i].job_id in assigned:
                    continue
                for b_idx in range(a_idx + 1, len(indices)):
                    k = indices[b_idx]
                    if company_jobs[k].job_id in assigned:
                        continue
                    if _locations_similar(company_jobs[i].location, company_jobs[k].location):
                        adj[i].add(k)
                        adj[k].add(i)

        # Layer 2: fuzzy title match — only for companies with manageable job counts
        # Skip O(n²) fuzzy for companies with 500+ jobs (diminishing returns)
        if n <= 500:
            for i in range(n):
                if company_jobs[i].job_id in assigned:
                    continue
                for k in range(i + 1, n):
                    if company_jobs[k].job_id in assigned:
                        continue
                    if k in adj.get(i, set()):
                        continue  # already matched in layer 1

                    overlap = _word_overlap(title_word_cache[i], title_word_cache[k])
                    if overlap >= 0.85 and _locations_similar(
                            company_jobs[i].location, company_jobs[k].location):
                        adj[i].add(k)
                        adj[k].add(i)

        # Connected components from adjacency
        visited: set[int] = set()
        for i in range(n):
            if i in visited or i not in adj:
                continue
            # BFS
            component = []
            queue = [i]
            while queue:
                node = queue.pop(0)
                if node in visited:
                    continue
                visited.add(node)
                component.append(node)
                for neighbor in adj[node]:
                    if neighbor not in visited:
                        queue.append(neighbor)

            if len(component) >= 2:
                group = [company_jobs[idx] for idx in component]
                groups.append(group)
                for job in group:
                    assigned.add(job.job_id)

    # Layer 3: semantic similarity (optional, expensive)
    if use_semantic and groups is not None:
        try:
            groups = _semantic_dedup_pass(jobs, groups, assigned, by_company)
        except Exception as e:
            logger.warning(f"Semantic dedup failed: {e}")

    logger.info(f"Dedup: {len(groups)} duplicate groups found across {len(jobs)} jobs")
    return groups


def _semantic_dedup_pass(
    all_jobs: list[Job],
    existing_groups: list[list[Job]],
    assigned: set[str],
    by_company: dict[str, list[Job]],
) -> list[list[Job]]:
    """Layer 3: Use sentence-transformers for description similarity."""
    from sentence_transformers import SentenceTransformer
    import numpy as np

    model = SentenceTransformer("all-MiniLM-L6-v2")
    new_groups = []

    for company_key, company_jobs in by_company.items():
        unassigned = [j for j in company_jobs if j.job_id not in assigned]
        if len(unassigned) < 2:
            continue

        # Encode descriptions
        texts = [f"{j.title} {j.description[:500]}" for j in unassigned]
        embeddings = model.encode(texts, convert_to_numpy=True, show_progress_bar=False)
        norms = embeddings / (np.linalg.norm(embeddings, axis=1, keepdims=True) + 1e-10)
        sim_matrix = norms @ norms.T

        # Find pairs with similarity > 0.85
        adj: dict[int, set[int]] = defaultdict(set)
        for i in range(len(unassigned)):
            for k in range(i + 1, len(unassigned)):
                if sim_matrix[i][k] > 0.85:
                    adj[i].add(k)
                    adj[k].add(i)

        # Connected components
        visited: set[int] = set()
        for i in range(len(unassigned)):
            if i in visited or i not in adj:
                continue
            component = []
            queue = [i]
            while queue:
                node = queue.pop(0)
                if node in visited:
                    continue
                visited.add(node)
                component.append(node)
                for neighbor in adj[node]:
                    if neighbor not in visited:
                        queue.append(neighbor)
            if len(component) >= 2:
                group = [unassigned[idx] for idx in component]
                new_groups.append(group)
                for j in group:
                    assigned.add(j.job_id)

    if new_groups:
        logger.info(f"Semantic dedup: {len(new_groups)} additional groups found")
    return existing_groups + new_groups


def merge_duplicates(groups: list[list[Job]]) -> tuple[list[Job], dict[str, dict]]:
    """
    Pick the best version from each duplicate group.

    Returns:
        merged_jobs: List of primary jobs (best version from each group)
        merge_info: Dict mapping primary job_id -> {
            "alt_urls": [list of alternate URLs],
            "found_on_sources": "source1, source2",
            "duplicate_ids": [list of duplicate job_ids],
        }
    """
    merged_jobs = []
    merge_info = {}

    for group in groups:
        # Sort by: source rank (prefer direct), then completeness (prefer more data)
        ranked = sorted(
            group,
            key=lambda j: (
                _SOURCE_RANK.get(j.source, 99),
                -_completeness_score(j),
            ),
        )

        primary = ranked[0]
        duplicates = ranked[1:]

        # Collect all unique URLs
        all_urls = []
        seen_urls = {primary.url} if primary.url else set()
        for dup in duplicates:
            if dup.url and dup.url not in seen_urls:
                all_urls.append(dup.url)
                seen_urls.add(dup.url)

        # Collect all sources
        all_sources = sorted(set(j.source for j in group))

        # Fill missing data from duplicates
        if not primary.posted_date:
            for dup in duplicates:
                if dup.posted_date:
                    primary.posted_date = dup.posted_date
                    break
        if not primary.location or primary.location.strip() == "":
            for dup in duplicates:
                if dup.location and dup.location.strip():
                    primary.location = dup.location
                    break
        if not primary.description or len(primary.description) < 100:
            for dup in duplicates:
                if dup.description and len(dup.description) > len(primary.description or ""):
                    primary.description = dup.description
                    break

        merge_info[primary.job_id] = {
            "alt_urls": all_urls,
            "found_on_sources": ", ".join(all_sources),
            "duplicate_ids": [d.job_id for d in duplicates],
            "source_count": len(all_sources),
        }

        merged_jobs.append(primary)

    total_dupes = sum(len(g) - 1 for g in groups)
    logger.info(
        f"Dedup merge: {len(groups)} groups, {total_dupes} duplicates merged, "
        f"{len(merged_jobs)} primary jobs kept"
    )

    return merged_jobs, merge_info


# Quick relevance filter — only dedup jobs likely to score 60+
# This avoids O(n²) comparisons on thousands of irrelevant jobs
_RELEVANT_TITLE_KEYWORDS = {
    "finance", "procurement", "p2p", "procure", "accounts payable", "ap ",
    "accounts receivable", "accounting", "controller", "treasury", "payroll",
    "fp&a", "financial", "operations manager", "transformation", "gbs",
    "shared services", "expense", "billing", "collections", "audit",
}


def _is_dedup_relevant(job: Job) -> bool:
    """Quick check if job is worth dedup effort (likely to score 60+)."""
    title_lower = job.title.lower()
    return any(kw in title_lower for kw in _RELEVANT_TITLE_KEYWORDS)


def deduplicate_jobs(jobs: list[Job], use_semantic: bool = False) -> tuple[list[Job], dict[str, dict], int]:
    """
    Full dedup pipeline: find duplicates, merge, return clean list.

    Only runs duplicate detection on potentially relevant jobs (likely score 60+)
    to avoid expensive O(n²) comparisons on thousands of irrelevant listings.

    Returns:
        clean_jobs: Deduplicated job list (primaries + non-duplicates)
        merge_info: Dict of primary_job_id -> merge metadata
        dupes_removed: Count of duplicates removed
    """
    # Split into relevant (worth deduping) and skip (pass through)
    relevant_jobs = [j for j in jobs if _is_dedup_relevant(j)]
    skip_jobs = [j for j in jobs if not _is_dedup_relevant(j)]
    logger.info(f"Dedup: {len(relevant_jobs)} relevant jobs for dedup, {len(skip_jobs)} skipped")

    groups = find_duplicates(relevant_jobs, use_semantic=use_semantic)

    if not groups:
        return jobs, {}, 0

    # Get all job_ids that are in any group
    grouped_ids = set()
    for group in groups:
        for job in group:
            grouped_ids.add(job.job_id)

    # Merge groups into primaries
    merged_jobs, merge_info = merge_duplicates(groups)

    # Build final list: merged primaries + non-duplicate relevant jobs + all skip jobs
    clean_jobs = []

    # Add non-duplicate relevant jobs
    for job in relevant_jobs:
        if job.job_id not in grouped_ids:
            clean_jobs.append(job)

    # Add merged primaries
    clean_jobs.extend(merged_jobs)

    # Add all skipped (non-relevant) jobs as-is
    clean_jobs.extend(skip_jobs)

    dupes_removed = len(jobs) - len(clean_jobs)
    logger.info(f"Dedup complete: {len(jobs)} -> {len(clean_jobs)} jobs ({dupes_removed} duplicates removed)")

    return clean_jobs, merge_info, dupes_removed
