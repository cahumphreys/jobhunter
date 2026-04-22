"""
Utility to parse resumes and suggest profile keywords.
Not part of the daily pipeline — run manually to refine config/profile.yaml.

Usage:
    python -m src.profile_parser
"""

import os
import re
from collections import Counter
from pathlib import Path

import yaml
from docx import Document


RESUMES_DIR = Path(__file__).parent.parent / "resumes"
PROFILE_PATH = Path(__file__).parent.parent / "config" / "profile.yaml"

# Common English stopwords to filter out
STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "been", "being", "have", "has", "had", "will", "would", "could", "should",
    "may", "might", "can", "does", "did", "done", "its", "our", "their",
    "your", "his", "her", "all", "each", "every", "both", "few", "more",
    "most", "other", "some", "such", "than", "too", "very", "just", "but",
    "not", "only", "own", "same", "also", "into", "over", "after", "before",
    "between", "through", "during", "about", "against", "above", "below",
    "out", "off", "then", "once", "here", "there", "when", "where", "how",
    "what", "which", "who", "whom", "why", "while", "including", "across",
    "within", "without", "along", "among", "around", "upon", "well", "back",
    "even", "still", "new", "used", "using", "per", "one", "two", "three",
}


def extract_text_from_docx(filepath: Path) -> str:
    """Extract all text content from a .docx file."""
    doc = Document(str(filepath))
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    # Also extract text from tables
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                text = cell.text.strip()
                if text:
                    paragraphs.append(text)
    return "\n".join(paragraphs)


def parse_resumes() -> str:
    """Read all .docx files in resumes/ and return combined text."""
    docx_files = list(RESUMES_DIR.glob("*.docx"))
    if not docx_files:
        print(f"No .docx files found in {RESUMES_DIR}")
        return ""

    all_text = []
    for filepath in docx_files:
        print(f"Parsing: {filepath.name}")
        text = extract_text_from_docx(filepath)
        all_text.append(text)

    combined = "\n\n".join(all_text)
    print(f"\nExtracted {len(combined)} characters from {len(docx_files)} resume(s)")
    return combined


def _get_existing_keywords() -> set[str]:
    """Load all keywords already in profile.yaml (lowercased)."""
    with open(PROFILE_PATH) as f:
        profile = yaml.safe_load(f)

    existing = set()
    keywords = profile.get("keywords", {})
    for weight_group in keywords.values():
        if isinstance(weight_group, list):
            for kw in weight_group:
                existing.add(kw.lower())

    # Also include title words
    for title in profile.get("target_titles", []):
        for word in title.lower().split():
            existing.add(word)

    return existing


def _tokenize(text: str) -> list[str]:
    """Split text into lowercase tokens, removing punctuation."""
    return re.findall(r"[a-z][a-z\-]+", text.lower())


def suggest_keywords(text: str) -> None:
    """Analyze resume text and suggest keywords not already in the profile."""
    if not text:
        print("No text to analyze.")
        return

    existing = _get_existing_keywords()
    tokens = _tokenize(text)

    # Single-word frequencies (min 3 chars, not stopwords)
    singles = [t for t in tokens if len(t) >= 3 and t not in STOPWORDS]
    single_counts = Counter(singles)

    # Bigram frequencies
    bigrams = [f"{tokens[i]} {tokens[i+1]}" for i in range(len(tokens) - 1)]
    bigram_counts = Counter(bigrams)

    # Filter out what's already in profile
    new_singles = {
        word: count for word, count in single_counts.most_common(100)
        if word not in existing and count >= 2
    }
    new_bigrams = {
        bg: count for bg, count in bigram_counts.most_common(100)
        if bg not in existing and count >= 2
        and not all(w in STOPWORDS or len(w) < 3 for w in bg.split())
    }

    print("\n" + "=" * 60)
    print("SUGGESTED SINGLE KEYWORDS (not in profile, freq >= 2)")
    print("=" * 60)
    for word, count in sorted(new_singles.items(), key=lambda x: -x[1])[:30]:
        print(f"  {word:<30} (appears {count}x)")

    print("\n" + "=" * 60)
    print("SUGGESTED BIGRAMS (not in profile, freq >= 2)")
    print("=" * 60)
    for bg, count in sorted(new_bigrams.items(), key=lambda x: -x[1])[:30]:
        print(f"  {bg:<30} (appears {count}x)")

    print("\nReview these and add relevant ones to config/profile.yaml")


if __name__ == "__main__":
    resume_text = parse_resumes()
    suggest_keywords(resume_text)
