"""
Semantic matching using sentence-transformers.

Encodes the user's profile (titles, keywords, resume text) into a single
embedding and computes cosine similarity against each job's text.
Uses all-MiniLM-L6-v2 (~80MB, CPU-friendly).
"""

import logging
from pathlib import Path

import numpy as np
import yaml

from src.models import Job

logger = logging.getLogger(__name__)

MODEL_NAME = "all-MiniLM-L6-v2"
DATA_DIR = Path(__file__).parent.parent / "data"
EMBEDDING_PATH = DATA_DIR / "profile_embedding.npy"
PROFILE_PATH = Path(__file__).parent.parent / "config" / "profile.yaml"
RESUMES_DIR = Path(__file__).parent.parent / "resumes"


def _load_profile_text() -> str:
    """Build a single text document from profile keywords and resume files."""
    parts = []

    # Load profile.yaml
    try:
        with open(PROFILE_PATH) as f:
            profile = yaml.safe_load(f)
    except Exception as e:
        logger.warning(f"Could not load profile for semantic matching: {e}")
        profile = {}

    # Add target titles
    for title in profile.get("target_titles", []):
        parts.append(title)

    # Add all keyword tiers
    for tier in ("high_weight", "medium_weight", "low_weight"):
        for kw in profile.get("keywords", {}).get(tier, []):
            parts.append(kw)

    # Add resume text from .docx files
    try:
        from docx import Document
        for docx_path in RESUMES_DIR.glob("*.docx"):
            doc = Document(str(docx_path))
            for p in doc.paragraphs:
                if p.text.strip():
                    parts.append(p.text.strip())
            for table in doc.tables:
                for row in table.rows:
                    for cell in row.cells:
                        if cell.text.strip():
                            parts.append(cell.text.strip())
            logger.info(f"Semantic: loaded resume {docx_path.name}")
    except ImportError:
        logger.warning("python-docx not available for resume parsing")
    except Exception as e:
        logger.warning(f"Error reading resumes: {e}")

    return " ".join(parts)


class SemanticMatcher:
    """Computes semantic similarity between a profile and job listings."""

    def __init__(self, rebuild: bool = False):
        from sentence_transformers import SentenceTransformer

        logger.info(f"Semantic: loading model {MODEL_NAME}")
        self.model = SentenceTransformer(MODEL_NAME)
        self.profile_embedding = self._get_profile_embedding(rebuild)

    def _get_profile_embedding(self, rebuild: bool) -> np.ndarray:
        """Load cached profile embedding or compute it."""
        if not rebuild and EMBEDDING_PATH.exists():
            logger.info("Semantic: using cached profile embedding")
            return np.load(str(EMBEDDING_PATH))

        logger.info("Semantic: computing profile embedding...")
        text = _load_profile_text()
        if not text.strip():
            logger.warning("Semantic: empty profile text, using zero embedding")
            embedding = np.zeros(self.model.get_sentence_embedding_dimension())
        else:
            embedding = self.model.encode(text, convert_to_numpy=True)

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        np.save(str(EMBEDDING_PATH), embedding)
        logger.info(f"Semantic: profile embedding cached to {EMBEDDING_PATH}")
        return embedding

    def score_jobs(self, jobs: list[Job], cached_scores: dict[str, tuple[float, str]] | None = None) -> dict[str, float]:
        """
        Compute cosine similarity of each job against the profile.

        Uses cached scores when the description hash hasn't changed.
        cached_scores: dict mapping job_id -> (semantic_score, description_hash)

        Returns dict mapping job_id -> similarity score (0.0 to 1.0).
        Also populates self.new_scores with {job_id: (score, hash)} for cache saving.
        """
        if not jobs:
            return {}

        import hashlib
        cached_scores = cached_scores or {}
        self.new_scores: dict[str, tuple[float, str]] = {}

        # Separate jobs into cached (unchanged) and needs-scoring
        result = {}
        to_score = []
        to_score_jobs = []
        cache_hits = 0

        for job in jobs:
            text = f"{job.title} {job.description}"
            desc_hash = hashlib.md5(text.encode()).hexdigest()

            cached = cached_scores.get(job.job_id)
            if cached and cached[1] == desc_hash:
                # Cache hit — description unchanged
                result[job.job_id] = cached[0]
                cache_hits += 1
            else:
                to_score.append(text)
                to_score_jobs.append((job, desc_hash))

        if to_score:
            logger.info(f"Semantic: encoding {len(to_score)} jobs ({cache_hits} cached)...")
            job_embeddings = self.model.encode(to_score, convert_to_numpy=True, show_progress_bar=False)

            profile_norm = self.profile_embedding / (np.linalg.norm(self.profile_embedding) + 1e-10)
            job_norms = job_embeddings / (np.linalg.norm(job_embeddings, axis=1, keepdims=True) + 1e-10)

            similarities = job_norms @ profile_norm

            for (job, desc_hash), sim in zip(to_score_jobs, similarities):
                score = float(max(0.0, sim))
                result[job.job_id] = score
                self.new_scores[job.job_id] = (score, desc_hash)
        else:
            logger.info(f"Semantic: all {cache_hits} jobs served from cache")

        avg_sim = sum(result.values()) / len(result) if result else 0
        max_sim = max(result.values()) if result else 0
        logger.info(f"Semantic: avg similarity {avg_sim:.3f}, max {max_sim:.3f}")

        return result
