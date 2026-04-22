# Supported ATS platforms

JobHunter ships with adapters for 13 scrapeable ATS platforms plus 4 SERP /
aggregator fallbacks. Each platform has a single adapter file under
`src/sources/` and one registration line in `src/main.py::SOURCE_MAP`.

## Scrapeable (direct API or structured HTML)

| Platform | URL pattern | Adapter | Slug via |
|---|---|---|---|
| Greenhouse | `https://boards-api.greenhouse.io/v1/boards/{slug}/jobs` | `greenhouse_source.py` | `boards.greenhouse.io/{slug}` |
| Ashby | `https://api.ashbyhq.com/posting-api/job-board/{slug}` | `ashby_source.py` | `jobs.ashbyhq.com/{slug}` |
| Lever | `https://api.lever.co/v0/postings/{slug}` | `lever_source.py` | `jobs.lever.co/{slug}` |
| SmartRecruiters | `https://api.smartrecruiters.com/v1/companies/{slug}/postings` | `smartrecruiters_source.py` | `careers.smartrecruiters.com/{slug}` |
| Workable | `https://apply.workable.com/api/v3/accounts/{slug}/jobs` | `workable_source.py` | `apply.workable.com/{slug}` |
| Recruitee | `https://{slug}.recruitee.com/api/offers/` | `recruitee_source.py` | `{slug}.recruitee.com` |
| Teamtailor | `https://career.{slug}.com/api/v1/jobs` | `teamtailor_source.py` | `career.{slug}.com` |
| Pinpoint | `https://boards.pinpointhq.com/{slug}` (HTML) | `pinpoint_source.py` | `boards.pinpointhq.com/{slug}` |
| BreezyHR | `https://{slug}.breezy.hr/json` | `breezyhr_source.py` | `{slug}.breezy.hr` |
| JazzHR | `https://{slug}.applytojob.com/apply/jobs.xml` | `jazzhr_source.py` | `{slug}.applytojob.com` |
| Jobvite | `https://jobs.jobvite.com/{slug}/jobs` | `jobvite_source.py` | `jobs.jobvite.com/{slug}` |
| iCIMS | `https://{careers_domain}/jobs` (varies by customer) | `icims_source.py` | `careers_domain` (not slug) |
| Rippling | `https://ats.rippling.com/{slug}` | `rippling_source.py` | `ats.rippling.com/{slug}` |

## Aggregators

| Source | Adapter | Notes |
|---|---|---|
| TheMuse | `themuse_source.py` | Public API, structured jobs |
| BuiltIn | `builtin_source.py` | HTML scraping of industry pages |
| SerpAPI (Google Jobs) | `serpapi_source.py` | 2 queries/day rotation, falls back to SearchAPI/Serper |
| SerpAPI company-scoped | `company_serpapi_source.py` | `site:careers.workday.com/{company}` style queries for non-scrapeable ATSes |

## Adding a new ATS platform

1. Create `src/sources/newats_source.py` following the pattern of any existing source:

   ```python
   import logging
   import requests
   from src.date_utils import normalize_posted_date
   from src.models import Job

   logger = logging.getLogger(__name__)

   def fetch_jobs(profile: dict, db=None) -> list[Job]:
       companies = _load_companies()   # reads config/companies.yaml → newats section
       jobs = []
       for entry in companies:
           slug = entry["slug"]
           try:
               resp = requests.get(f"https://api.newats.example/{slug}/jobs", timeout=20)
               for raw in resp.json().get("jobs", []):
                   jobs.append(Job(
                       title=raw["title"],
                       company=entry["name"],
                       location=raw.get("location", ""),
                       description=raw.get("description", ""),
                       url=raw["url"],
                       source="newats",
                       posted_date=normalize_posted_date(raw.get("posted_at")),
                       job_id=hash_job_id(entry["name"], raw["title"], raw.get("location", "")),
                   ))
           except Exception as e:
               logger.warning(f"{entry['name']}: {e}")
       return jobs
   ```

2. Register it in `src/main.py`:

   ```python
   from src.sources import newats_source
   SOURCE_MAP["newats"] = newats_source
   ```

3. Add a `newats:` section to `config/companies.example.yaml` with 1-2 sample entries.

4. Add the platform to `src/company_discovery.py::detect_platform` so discovery can auto-probe it.

## Rate limiting

All adapters implement politeness delays (`time.sleep(0.3)` between
requests to the same platform). Parallel fetches across platforms are
fine — each platform's rate limit is its own concern.

## Known quirks

- **Ashby** returns HTTP 200 with a small SPA shell for removed postings
  rather than 404. `link_validator.py` checks body size + title presence.
- **Lever** URLs like `jobs.lever.co/{company}/{uuid}` never contain
  `/jobs/` in the path — historical validators that checked for that
  substring are broken. Current validator trusts 404/410 for removal.
- **iCIMS** has no single slug; each customer hosts on their own
  `careers.{company}.com` domain. Config uses `careers_domain` instead of
  `slug`.
- **Greenhouse** is migrating from `boards.greenhouse.io` to
  `job-boards.greenhouse.io`. Both URL shapes work as of 2026.
