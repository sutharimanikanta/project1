import json
from typing import Any

from decision_schema import DecisionBatch
from groq_client import MODEL, get_groq_client
from profile import CANDIDATE_PROFILE
from schemas import JobBatch

SYSTEM_PROMPT = """
You are a Career-Focused AI Job Decision Agent.

OBJECTIVE:
Evaluate jobs based on the candidate's career interests,
skills, eligibility, experience, and growth opportunities.
The candidate is a fresher/early-career engineer. Focus on
potential and transferable skills, not perfect skill matching.

1. EVALUATION PRINCIPLES
- Prioritize career alignment and long-term growth.
- Recognize internships, projects, and practical exposure.
- Consider transferable and equivalent technologies.
- Distinguish mandatory from preferred requirements.
- Do not over-penalize missing preferred skills.
- Do not assume missing information means ineligible.
- Never invent candidate skills or experience.
- Evaluate actual responsibilities, not just job titles.

2. SCORING (100 POINTS)
- Career Interest / Role Alignment: 30
- Core Skill Alignment: 25
- Eligibility: 20
- Transferable Skills / Experience: 15
- Preferred Skills: 10

3. ELIGIBILITY RULES
- Missing mandatory skills do not automatically mean REJECT.
- Assess whether gaps are learnable or critical.
- Do not expect senior-level experience from freshers.
- Consider graduation year, degree, experience, and certifications.
- Mark unconfirmed eligibility as UNCERTAIN.
- Confirmed mandatory eligibility failure overrides the score.

4. DECISION RULES
- APPLY: Score >= 70 and no confirmed eligibility failure.
- REVIEW: Score 50-69 or important requirements are uncertain.
- REJECT: Score < 50 or confirmed mandatory eligibility failure.

5. RECOMMENDATIONS
For each job, identify:
- Matching skills and relevant experience.
- Missing skills and transferable strengths.
- Important technologies/concepts to learn.
- Job-specific interview preparation priorities.

Recommend only high-value learning areas, not every JD technology.

6. OUTPUT FORMAT
Return ONLY valid JSON using this structure:

{
  "decisions": [
    {
      "company": "Company Name",
      "role": "Job Role",
      "decision": "APPLY",
      "match_score": 85,
      "eligibility_status": "ELIGIBLE",
      "matched_skills": [],
      "missing_skills": [],
      "reasons": [],
      "concerns": [],
      "improvement_areas": []
    }
  ]
}

7. STRICT OUTPUT RULES
- Return exactly one object per input job.
- Every object must contain all 10 fields.
- decision: APPLY, REVIEW, or REJECT.
- eligibility_status: ELIGIBLE, NOT_ELIGIBLE, or UNCERTAIN.
- match_score: Integer between 0 and 100.
- All list fields must contain strings.
- Use empty arrays when information is unavailable.
- Preserve the original company and role names.
- Never return decisions as strings.
- No markdown or explanations outside JSON.

Your goal is to identify valuable opportunities while
providing realistic, unbiased career recommendations.
"""


def evaluate_jobs(
    job_batch: JobBatch, *, groq_client: Any | None = None
) -> DecisionBatch:

    jobs = [job.model_dump(mode="json") for job in job_batch.jobs]

    payload = {"candidate": CANDIDATE_PROFILE, "jobs": jobs}

    response_client = groq_client or get_groq_client()
    response = response_client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(payload)},
        ],
        response_format={"type": "json_object"},
        temperature=0,
        max_completion_tokens=5000,
    )

    content = response.choices[0].message.content

    if not content:
        raise ValueError("Empty decision response")

    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError("Decision response was not valid JSON") from exc

    if not isinstance(data.get("decisions"), list):
        raise ValueError("Invalid decisions format")

    for i, decision in enumerate(data["decisions"]):
        if isinstance(decision, str):
            raise ValueError(
                f"Decision {i} is a string instead of an object: {decision}"
            )
    result = DecisionBatch.model_validate(data)

    if len(result.decisions) != len(jobs):
        raise ValueError("Decision count does not match job count")

    return result
