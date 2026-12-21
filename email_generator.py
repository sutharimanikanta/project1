import json
from typing import Any

from pydantic import ValidationError

from email_schema import EmailDraft
from groq_client import MODEL, get_groq_client
from profile import CANDIDATE_PROFILE
from schemas import Job


SYSTEM_PROMPT = """
You are an expert job application email writer.

Generate a professional, concise, personalized application email using only
the verified candidate profile and job details provided in the user message.

STRICT RULES:
- Never invent achievements, projects, contact details, qualifications,
  certifications, skills, work history, or years of experience.
- Highlight only candidate skills and experience relevant to this role.
- Mention the candidate's Software Engineer internship at 247.ai only when
  its role or skills are relevant to the job requirements.
- Tailor the message to the specific company, role, and responsibilities.
- Follow every subject-line instruction exactly, including required wording,
  format, role name, candidate details, or identifiers.
- If an application email is provided, set recipient to that exact address.
- If essential candidate, role, or application information is unavailable,
  use a clear placeholder in the draft only where necessary and list the
  missing item in missing_information. Do not guess it.
- Do not claim that requested attachments are included. List only attachments
  that the posting explicitly requests or that are clearly relevant.
- Keep the email concise and ready for human review.
- When redraft_context is provided, this is a mandatory revision request.
  Preserve useful truthful content from the existing subject and body, and
  naturally incorporate every relevant item in candidate_supplied_insights.
  The redrafted body must visibly reflect the supplied insights when they are
  applicable to the application; do not merely acknowledge them in reasoning.
- Treat candidate_supplied_insights as candidate-verified additions or
  corrections. They override unsupported claims in the existing draft, but not
  job requirements or directly contradictory verified profile information.
- A redraft that does not change the subject or body when insights are non-empty
  is invalid.
- Additional insights may add or correct factual context, but never infer
  unstated experience, achievements, metrics, skills, certifications, contact
  details, or qualifications.
- Return valid JSON only, with no markdown or explanation outside the JSON.

Return exactly this object:
{
  "recipient": "",
  "subject": "",
  "body": "",
  "suggested_attachments": [],
  "missing_information": [],
  "reasoning": ""
}
"""


def _as_job(job_details: Job | dict[str, Any]) -> Job:
    if isinstance(job_details, Job):
        return job_details
    return Job.model_validate(job_details)


def _merge_instructions(
    job_instructions: list[str],
    special_application_instructions: str | list[str] | None,
) -> list[str]:
    if special_application_instructions is None:
        return job_instructions
    if isinstance(special_application_instructions, str):
        explicit = [special_application_instructions.strip()]
    else:
        explicit = [item.strip() for item in special_application_instructions]
    return list(dict.fromkeys(job_instructions + [item for item in explicit if item]))


def _ensure_missing_information(
    draft: EmailDraft, application_email: str, job: Job
) -> EmailDraft:
    recipient = application_email.strip()
    data = draft.model_dump()
    data["recipient"] = recipient

    required_information = []
    if not recipient:
        required_information.append("Application email address")
    if not (job.company or "").strip():
        required_information.append("Company name")
    if not (job.role or "").strip():
        required_information.append("Job role")
    if not (
        CANDIDATE_PROFILE.get("name")
        or CANDIDATE_PROFILE.get("full_name")
    ):
        required_information.append("Candidate name")

    missing = data["missing_information"]
    for item in required_information:
        if not any(item.lower() == existing.strip().lower() for existing in missing):
            missing.append(item)

    return EmailDraft.model_validate(data)


def _parse_json_response(content: str) -> Any:
    stripped = content.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        stripped = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

    object_start = stripped.find("{")
    if object_start < 0:
        raise ValueError("Groq returned no JSON object for the email draft")

    try:
        data, _ = json.JSONDecoder().raw_decode(stripped[object_start:])
    except json.JSONDecodeError as exc:
        raise ValueError("Groq returned invalid JSON for the email draft") from exc

    if not isinstance(data, dict):
        raise ValueError("Groq email draft must be a JSON object")
    return data


def generate_email(
    job_details: Job | dict[str, Any],
    application_email: str | None = None,
    special_application_instructions: str | list[str] | None = None,
    *,
    existing_draft: EmailDraft | dict[str, Any] | None = None,
    additional_insights: str = "",
    groq_client: Any | None = None,
) -> EmailDraft:
    job = _as_job(job_details)
    recipient = (application_email or next(iter(job.application_email), "")).strip()
    instructions = _merge_instructions(
        job.special_instructions, special_application_instructions
    )

    payload = {
        "candidate_profile": CANDIDATE_PROFILE,
        "job_details": job.model_dump(mode="json"),
        "application_email": recipient,
        "special_application_instructions": instructions,
        "existing_email_draft": (
            existing_draft.model_dump(mode="json")
            if isinstance(existing_draft, EmailDraft)
            else existing_draft
        ),
        "candidate_supplied_insights": additional_insights.strip(),
        "redraft_instruction": (
            "Revise the existing email using the candidate_supplied_insights. "
            "Naturally include every relevant supplied correction or detail in "
            "the actual email subject/body. Preserve only verified facts."
            if existing_draft is not None
            else ""
        ),
        "redraft_context": (
            {
                "existing_draft": (
                    existing_draft.model_dump(mode="json")
                    if isinstance(existing_draft, EmailDraft)
                    else existing_draft
                ),
                "additional_insights": additional_insights.strip(),
            }
            if existing_draft is not None
            else None
        ),
    }

    response_client = groq_client or get_groq_client()
    response = response_client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        temperature=0.2,
        max_completion_tokens=2500,
    )

    content = response.choices[0].message.content
    if not content:
        raise ValueError("Groq returned an empty email draft")

    data = _parse_json_response(content)

    try:
        draft = EmailDraft.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"Email draft validation failed: {exc}") from exc

    if existing_draft is not None and additional_insights.strip():
        previous_subject = (
            existing_draft.subject
            if isinstance(existing_draft, EmailDraft)
            else str(existing_draft.get("subject", ""))
        )
        previous_body = (
            existing_draft.body
            if isinstance(existing_draft, EmailDraft)
            else str(existing_draft.get("body", ""))
        )
        if (
            draft.subject.strip() == previous_subject.strip()
            and draft.body.strip() == previous_body.strip()
        ):
            raise ValueError(
                "Groq did not apply the supplied insights; no email changes were "
                "returned. Please try redrafting again."
            )

    return _ensure_missing_information(draft, recipient, job)
