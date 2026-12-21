import json
from typing import Any

from form_schema import DraftBatch, FormPage
from groq_client import MODEL, get_groq_client
from profile import CANDIDATE_PROFILE


SYSTEM_PROMPT = """
You are an expert job application answer generator.

Your task is to generate personalized answers to
job application form questions.

You will receive:
1. Candidate profile
2. Job description
3. Extracted form questions

RULES:

- Use only verified information from the candidate profile.
- Tailor answers to the specific job.
- Highlight relevant skills and projects.
- Use natural, professional language.
- Avoid generic AI-generated sounding answers.
- Never invent achievements, experience or certifications.
- Respect available dropdown and checkbox options.
- For unanswered personal information, mark needs_user_input=true.
- Never guess sensitive or unknown personal details.
- Keep answers within the specified character limit.
- For file uploads, explain which document is needed.
- Do not select options that do not match the candidate.
- approved_answer_memory contains explicitly approved prior wording, not verified
  facts. Use similar entries only as writing context, adapt them to the current
  job, and verify every personal/factual detail against the candidate profile.
- If the candidate profile changed, do not preserve claims from remembered answers
  that are inconsistent with the current profile.
- redraft_contexts contains one existing answer and candidate-supplied insights
  for each question being redrafted. Incorporate those insights naturally.
- Candidate-supplied insights may add or correct factual context, but do not infer
  unstated metrics, achievements, employers, responsibilities, dates, or skills.
- Preserve useful truthful content from the existing answer, correct it using the
  candidate's insights, and remove any claim not supported by the profile or
  explicitly supplied insights.
- Return only the redrafted answer for a redrafted question; do not mention the
  redrafting process.

Return JSON in this exact structure:

{
  "answers": [
    {
      "question_id": "q_1",
      "question": "Question text",
      "answer": "Generated answer",
      "reasoning": "Why this answer fits",
      "needs_user_input": false
    }
  ]
}

Return exactly one answer per question.
Copy each form_questions.question_id exactly into the matching answer. Do not
shorten, translate, renumber, or replace an ID.
Return valid JSON only.
"""


def _normalize_question(value: str) -> str:
    return " ".join(value.casefold().split())


def _align_answers(result: DraftBatch, form_page: FormPage) -> DraftBatch:
    questions = form_page.questions
    if len(result.answers) != len(questions):
        raise ValueError("Answer count does not match question count")

    expected_by_id = {question.question_id: question for question in questions}
    expected_by_text: dict[str, list] = {}
    for question in questions:
        expected_by_text.setdefault(
            _normalize_question(question.question), []
        ).append(question)

    assigned = {}
    unresolved = []
    for answer in result.answers:
        question = expected_by_id.get(answer.question_id)
        if question is not None and question.question_id not in assigned:
            assigned[question.question_id] = answer
            continue

        matches = [
            candidate
            for candidate in expected_by_text.get(
                _normalize_question(answer.question), []
            )
            if candidate.question_id not in assigned
        ]
        if len(matches) == 1:
            assigned[matches[0].question_id] = answer
        else:
            unresolved.append(answer)

    remaining_questions = [
        question
        for question in questions
        if question.question_id not in assigned
    ]
    if len(unresolved) != len(remaining_questions):
        raise ValueError(
            "Generated answers could not be matched to the form questions"
        )

    for question, answer in zip(remaining_questions, unresolved):
        assigned[question.question_id] = answer

    ordered = []
    for question in questions:
        answer = assigned[question.question_id]
        ordered.append(
            answer.model_copy(
                update={
                    "question_id": question.question_id,
                    "question": question.question,
                }
            )
        )
    return result.model_copy(update={"answers": ordered})


def generate_answers(
    form_page: FormPage,
    job: dict,
    *,
    groq_client: Any | None = None,
    remembered_answers: list[dict[str, Any]] | None = None,
    redraft_contexts: dict[str, dict[str, str]] | None = None,
) -> DraftBatch:
    payload = {
        "candidate_profile": CANDIDATE_PROFILE,
        "job_description": job,
        "form_questions": form_page.model_dump(),
        "approved_answer_memory": remembered_answers or [],
        "redraft_contexts": redraft_contexts or {},
    }

    response_client = groq_client or get_groq_client()
    response = response_client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(payload)},
        ],
        response_format={"type": "json_object"},
        temperature=0,
        max_completion_tokens=4000,
    )

    content = response.choices[0].message.content

    if not content:
        raise ValueError("Groq returned empty answer")

    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError("Groq returned invalid JSON for form answers") from exc

    result = DraftBatch.model_validate(data)
    return _align_answers(result, form_page)
