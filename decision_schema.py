from typing import Literal

from pydantic import BaseModel, Field


class JobDecision(BaseModel):
    company: str
    role: str

    decision: Literal["APPLY", "REVIEW", "REJECT"]
    match_score: int = Field(ge=0, le=100)

    eligibility_status: Literal["ELIGIBLE", "NOT_ELIGIBLE", "UNCERTAIN"]

    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    improvement_areas: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)


class DecisionBatch(BaseModel):
    decisions: list[JobDecision]
