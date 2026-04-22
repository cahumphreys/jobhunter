from dataclasses import dataclass
from typing import Optional


@dataclass
class Job:
    title: str
    company: str
    location: str
    description: str
    url: str
    source: str  # "google_jobs", "greenhouse", "lever"
    posted_date: Optional[str] = None
    job_id: str = ""  # unique identifier for dedup

    def __post_init__(self):
        if not self.job_id:
            import hashlib
            raw = f"{self.company}|{self.title}|{self.location}".lower()
            self.job_id = hashlib.md5(raw.encode()).hexdigest()
