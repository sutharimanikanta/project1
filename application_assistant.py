import json
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from groq_client import MODEL, get_groq_client


class ApplicationConversationMessage(BaseModel):
    message_id: str = Field(default_factory=lambda: f"message_{uuid4().hex}")
    job_id: str
    role: Literal["user", "assistant"]
    question: str = ""
    content: str
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )


SYSTEM_PROMPT = """
You are an application answer assistant for a job candidate.

Use the candidate profile, verified projects and internship experience, current
job details, approved answer memory, and conversation history as context.

RULES:
- Never invent personal information, qualifications, achievements, metrics,
  employers, projects, dates, certifications, or experience.
- When information is unavailable, state exactly what the candidate needs to
  confirm or provide. Do not silently fill the gap.
- Use verified profile facts only. Approved memory is wording context, not proof.
- Adapt remembered answers to the current company, role, question, and profile.
- Follow the user's refinement instruction while retaining truthful facts.
- When an existing answer and candidate-supplied insights are provided, preserve
  useful truthful content and incorporate the insights naturally.
- Candidate-supplied insights may add or correct factual context, but never infer
  unstated metrics, achievements, employers, responsibilities, dates, or skills.
- Treat facts in the existing answer as unverified unless also supported by the
  candidate profile or explicitly supplied insights.
- Produce a direct, professional application answer, not commentary about AI.

Return JSON only:
{"answer":"the application-ready answer"}
"""


def generate_application_answer(
    *,
    question: str,
    instruction: str,
    candidate_profile: dict[str, Any],
    job: dict[str, Any],
    conversation_history: list[dict[str, Any]] | None = None,
    remembered_answers: list[dict[str, Any]] | None = None,
    existing_answer: str | None = None,
    additional_insights: str | None = None,
    groq_client: Any | None = None,
) -> str:
    if not question.strip():
        raise ValueError("Enter an application question before generating an answer")

    payload = {
        "application_question": question.strip(),
        "follow_up_instruction": instruction.strip(),
        "candidate_profile": candidate_profile,
        "verified_projects": candidate_profile.get("projects", []),
        "verified_current_experience": candidate_profile.get(
            "current_status", {}
        ),
        "current_job": job,
        "approved_answer_memory": remembered_answers or [],
        "conversation_history": conversation_history or [],
        "existing_answer": (existing_answer or "").strip(),
        "additional_insights": (additional_insights or "").strip(),
    }
    response_client = groq_client or get_groq_client()
    response = response_client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        response_format={"type": "json_object"},
        temperature=0.2,
        max_completion_tokens=2000,
    )
    content = response.choices[0].message.content
    if not content:
        raise ValueError("Groq returned an empty application answer")
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError(
            "Groq returned invalid JSON for the application answer"
        ) from exc
    answer = data.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Groq did not return a usable application answer")
    return answer.strip()
