import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from application_router import classify_job_applications
from groq_client import MODEL, get_groq_client
from schemas import Job, JobBatch

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """
You are a job extraction engine.

Extract all individual job postings from the user input.
Separate mandatory skills from preferred skills.

required_skills:
Mandatory, essential, must-have requirements.

preferred_skills:
Preferred, optional, bonus, good-to-have requirements.

Never mix the two categories.

Return a JSON object with this structure:

{
  "jobs": [
    {
      "company": null,
      "role": null,
      "job_type": null,
      "job_description": [],
      "responsibilities": [],
      "required_skills": [],
      "preferred_skills": [],
      "eligibility": [],
      "batch": null,
      "stipend": null,
      "salary": null,
      "location": null,
      "application_type": "UNKNOWN",
      "application_email": [],
      "application_urls": [],
      "special_instructions": []
    }
  ]
}

Rules:
- Extract every job separately.
- Never combine different companies.
- Do not invent information.
- Missing strings must be null.
- Missing lists must be empty arrays.
- application_type must be EMAIL, FORM, BOTH or UNKNOWN.
- Treat only links explicitly labeled as Apply, Apply Link, Application Link, or
  Application URL as application_urls. Never put JD, company, or profile URLs there.
- A docs.google.com/forms or forms.gle application link means application_type FORM.
- Preserve URLs and email addresses exactly.
- Return JSON only. No markdown or explanations.
"""

_APPLICATION_URL_PATTERN = re.compile(
    r"""(?im)^\s*(?:apply(?:lication)?\s*(?:link|url)?|apply\s+here)\s*
    (?:[:\-]\s*)?(https?://[^\s<>"'\])]+)""",
    re.VERBOSE,
)
_JOB_START_PATTERN = re.compile(
    r"""(?im)^\s*
    (?:[\u2022*\-]\s*)?
    (?:\d+\s*[\).:-]\s*)?
    (?:[\U0001F300-\U0001FAFF\u2600-\u26FF]\s*)?
    (?:(?:company|organisation|organization)\s*[:\-]|
       (?:role|position|job\s+title|designation)\s*[:\-]|
       (?:hiring|we'?re\s+hiring)\b)
    """,
    re.VERBOSE,
)

_PARSE_CHUNK_JOB_LIMIT = 4
_MIN_CHUNK_CHARACTERS = 2_000


def _application_links_from_text(raw_text: str) -> list[str]:
    return list(
        dict.fromkeys(
            match.group(1) for match in _APPLICATION_URL_PATTERN.finditer(raw_text)
        )
    )


def _job_anchor_kind(text: str) -> str:
    lowered = text.casefold()
    if re.search(r"\b(?:company|organisation|organization)\s*[:\-]", lowered):
        return "company"
    if re.search(r"\b(?:hiring|we're hiring)\b", lowered):
        return "hiring"
    return "role"


def _identify_job_posts(raw_text: str) -> list[str]:
    """Identify posting boundaries without requiring a fixed Telegram format."""
    anchors = list(_JOB_START_PATTERN.finditer(raw_text))
    company_anchors = [
        match for match in anchors if _job_anchor_kind(match.group(0)) == "company"
    ]
    selected = company_anchors if len(company_anchors) >= 2 else anchors
    starts: list[int] = []
    previous_kind = ""
    for match in selected:
        kind = _job_anchor_kind(match.group(0))
        if starts and kind == "role" and previous_kind == "company":
            continue
        starts.append(match.start())
        previous_kind = kind

    if len(starts) < 2:
        apply_matches = list(_APPLICATION_URL_PATTERN.finditer(raw_text))
        if len(apply_matches) > 1:
            posts: list[str] = []
            start = 0
            for match in apply_matches:
                next_separator = re.search(r"\n\s*\n", raw_text[match.end() :])
                end = (
                    match.end() + next_separator.end()
                    if next_separator
                    else len(raw_text)
                )
                posts.append(raw_text[start:end].strip())
                start = end
            if raw_text[start:].strip():
                posts.append(raw_text[start:].strip())
            return [post for post in posts if post]
        else:
            return [raw_text.strip()]

    boundaries = starts + [len(raw_text)]
    posts = [
        raw_text[boundaries[index] : boundaries[index + 1]].strip()
        for index in range(len(boundaries) - 1)
    ]
    prefix = raw_text[: starts[0]].strip()
    if prefix and posts:
        posts[0] = f"{prefix}\n\n{posts[0]}"
    return [post for post in posts if post]


def _pack_text_chunks(segments: list[str]) -> list[list[str]]:
    return [
        segments[index : index + _PARSE_CHUNK_JOB_LIMIT]
        for index in range(0, len(segments), _PARSE_CHUNK_JOB_LIMIT)
    ]


def _split_retry_chunk(raw_text: str) -> list[str]:
    if len(raw_text) < (_MIN_CHUNK_CHARACTERS * 2):
        return [raw_text]

    midpoint = len(raw_text) // 2
    paragraph_breaks = list(re.finditer(r"\n\s*\n", raw_text))
    if paragraph_breaks:
        positions = [match.end() for match in paragraph_breaks]
        split_at = min(positions, key=lambda position: abs(position - midpoint))
    else:
        line_breaks = [match.end() for match in re.finditer(r"\n", raw_text)]
        split_at = (
            min(line_breaks, key=lambda position: abs(position - midpoint))
            if line_breaks
            else midpoint
        )
    if (
        split_at < _MIN_CHUNK_CHARACTERS
        or len(raw_text) - split_at < _MIN_CHUNK_CHARACTERS
    ):
        return [raw_text]
    return [raw_text[:split_at], raw_text[split_at:]]


def _is_structured_output_failure(exc: Exception) -> bool:
    text = str(exc).casefold()
    return (
        getattr(exc, "status_code", None) == 400
        and (
            "json_validate_failed" in text
            or "failed_generation" in text
            or "failed to validate json" in text
        )
    ) or "json_validate_failed" in text


@dataclass
class _ChunkResult:
    jobs: list[Job]
    failures: list[str]


def _decode_jobs(content: str) -> tuple[list[Job], list[str]]:
    failures: list[str] = []
    try:
        payload = json.loads(content)
        raw_jobs = payload.get("jobs") if isinstance(payload, dict) else None
        if not isinstance(raw_jobs, list):
            raise ValueError("Groq response does not contain a jobs array")
    except (json.JSONDecodeError, ValueError) as exc:
        raw_jobs = []
        decoder = json.JSONDecoder()
        for index, character in enumerate(content):
            if character != "{":
                continue
            try:
                item, _ = decoder.raw_decode(content[index:])
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and any(
                key in item
                for key in (
                    "company",
                    "role",
                    "job_description",
                    "application_urls",
                    "application_email",
                )
            ):
                raw_jobs.append(item)
        failures.append(f"Malformed JSON response salvaged partially: {exc}")

    jobs: list[Job] = []
    for index, raw_job in enumerate(raw_jobs):
        try:
            jobs.append(Job.model_validate(raw_job))
        except (TypeError, ValueError) as exc:
            failures.append(f"Job {index + 1} validation failed: {exc}")
    return jobs, failures


def _parse_single_chunk(
    raw_text: str, response_client: Any, expected_count: int
) -> _ChunkResult:
    response = response_client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "Extract exactly "
                    f"{expected_count} identifiable job posting(s) from this text. "
                    "Return one jobs-array object per posting and do not omit "
                    "incomplete postings; use null/empty arrays for missing fields."
                    "\n\n" + raw_text
                ),
            },
        ],
        response_format={"type": "json_object"},
        temperature=0,
        max_completion_tokens=6000,
    )

    content = response.choices[0].message.content

    if not content:
        raise ValueError("Groq returned an empty response")

    try:
        jobs, failures = _decode_jobs(content)
        batch = JobBatch(jobs=jobs)
        application_links = _application_links_from_text(raw_text)
        if application_links:
            explicit_links = set(application_links)
            if len(batch.jobs) == 1:
                batch.jobs[0].application_urls = application_links
            else:
                for job in batch.jobs:
                    job.application_urls = [
                        url
                        for url in job.application_urls
                        if url in explicit_links
                    ]
        for index, job in enumerate(batch.jobs):
            classified_job, _, _ = classify_job_applications(job)
            batch.jobs[index] = classified_job
        return _ChunkResult(jobs=batch.jobs, failures=failures)

    except (ValueError, TypeError) as exc:
        raise ValueError(f"JSON parsing/validation failed: {exc}") from exc


def _parse_with_adaptive_splitting(
    raw_text: str,
    response_client: Any,
    *,
    depth: int = 0,
    expected_count: int = 1,
) -> _ChunkResult:
    try:
        return _parse_single_chunk(
            raw_text, response_client, expected_count=expected_count
        )
    except Exception as exc:
        if not _is_structured_output_failure(exc):
            raise
        chunks = _split_retry_chunk(raw_text)
        if len(chunks) == 1 or depth >= 3:
            raise ValueError(
                "Groq could not return valid JSON for this job posting. "
                "Try splitting the intake into smaller batches."
            ) from exc
        jobs: list[Job] = []
        failures = [str(exc)]
        for chunk in chunks:
            parsed = _parse_with_adaptive_splitting(
                chunk,
                response_client,
                depth=depth + 1,
                expected_count=1,
            )
            jobs.extend(parsed.jobs)
            failures.extend(parsed.failures)
        return _ChunkResult(jobs=jobs, failures=failures)


def _normalized_identity_value(value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(value.split()).casefold()
    if isinstance(value, list):
        return sorted(
            (_normalized_identity_value(item) for item in value),
            key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False),
        )
    if isinstance(value, dict):
        return {
            key: _normalized_identity_value(item)
            for key, item in sorted(value.items())
        }
    return value


def _job_identity(job: Job) -> str:
    data = job.model_dump(mode="json")
    identity_fields = {
        "company": data.get("company"),
        "role": data.get("role"),
        "batch": data.get("batch"),
        "location": data.get("location"),
        "application_email": data.get("application_email", []),
        "application_urls": data.get("application_urls", []),
    }
    if not any(
        identity_fields.get(field)
        for field in ("company", "role", "application_email", "application_urls")
    ):
        identity_fields = data
    return json.dumps(
        _normalized_identity_value(identity_fields),
        sort_keys=True,
        ensure_ascii=False,
    )


def _deduplicate_jobs(jobs: list[Job]) -> tuple[list[Job], int]:
    unique: list[Job] = []
    seen: set[str] = set()
    duplicates = 0
    for job in jobs:
        identity = _job_identity(job)
        if identity in seen:
            duplicates += 1
            continue
        seen.add(identity)
        unique.append(job)
    return unique, duplicates


def parse_jobs(raw_text: str, *, groq_client: Any | None = None) -> JobBatch:
    if not raw_text.strip():
        raise ValueError("Input cannot be empty")

    response_client = groq_client or get_groq_client()
    identified_posts = _identify_job_posts(raw_text)
    jobs: list[Job] = []
    failures: list[str] = []
    failed_post_count = 0
    for chunk_posts in _pack_text_chunks(identified_posts):
        chunk_text = "\n\n".join(chunk_posts)
        try:
            parsed = _parse_with_adaptive_splitting(
                chunk_text,
                response_client,
                expected_count=len(chunk_posts),
            )
        except Exception as exc:
            failed_post_count += len(chunk_posts)
            failures.append(
                f"Chunk containing {len(chunk_posts)} identified post(s) "
                f"failed: {exc}"
            )
            logger.exception("Job extraction chunk failed")
            continue
        if len(parsed.jobs) != len(chunk_posts):
            logger.warning(
                "Parser count mismatch: identified=%d extracted=%d; "
                "retrying each posting independently",
                len(chunk_posts),
                len(parsed.jobs),
            )
            parsed_jobs: list[Job] = []
            retry_failures = list(parsed.failures)
            for index, post in enumerate(chunk_posts, start=1):
                try:
                    retry = _parse_with_adaptive_splitting(
                        post, response_client, expected_count=1
                    )
                    parsed_jobs.extend(retry.jobs)
                    retry_failures.extend(retry.failures)
                    if not retry.jobs:
                        failed_post_count += 1
                except Exception as exc:
                    failed_post_count += 1
                    retry_failures.append(f"Identified post {index} failed: {exc}")
                    logger.exception("Identified job post %d failed extraction", index)
            parsed = _ChunkResult(parsed_jobs, retry_failures)
        jobs.extend(parsed.jobs)
        failures.extend(parsed.failures)

    unique_jobs, duplicate_count = _deduplicate_jobs(jobs)
    extracted_count = len(unique_jobs)
    identified_count = len(identified_posts)
    failed_count = max(
        failed_post_count,
        max(0, identified_count - extracted_count - duplicate_count),
    )
    if failed_count:
        failures.append(
            f"{failed_count} identified job post(s) were not represented by "
            "validated unique jobs"
        )
    logger.info(
        "Job extraction complete: identified=%d extracted=%d failed=%d duplicates=%d",
        identified_count,
        extracted_count,
        failed_count,
        duplicate_count,
    )
    for failure in failures:
        logger.warning("Job extraction failure: %s", failure)
    return JobBatch(
        jobs=unique_jobs,
        identified_job_count=identified_count,
        extracted_job_count=extracted_count,
        failed_job_count=failed_count,
        duplicate_job_count=duplicate_count,
        extraction_failures=failures,
    )
