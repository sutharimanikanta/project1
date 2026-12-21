from enum import Enum

from pydantic import BaseModel, Field


class ApplicationType(str, Enum):
    EMAIL = "EMAIL"
    FORM = "FORM"
    BOTH = "BOTH"
    UNKNOWN = "UNKNOWN"


class EffectiveApplicationType(str, Enum):
    EMAIL = "EMAIL"
    GOOGLE_FORM = "GOOGLE_FORM"
    BOTH = "BOTH"
    MANUAL_REVIEW = "MANUAL_REVIEW"


class Job(BaseModel):
    company: str | None = None
    role: str | None = None
    job_type: str | None = None

    job_description: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    required_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    eligibility: list[str] = Field(default_factory=list)

    batch: str | None = None
    stipend: str | None = None
    salary: str | None = None
    location: str | None = None

    application_type: ApplicationType = ApplicationType.UNKNOWN
    effective_application_type: EffectiveApplicationType = (
        EffectiveApplicationType.MANUAL_REVIEW
    )
    application_email: list[str] = Field(default_factory=list)
    application_urls: list[str] = Field(default_factory=list)

    special_instructions: list[str] = Field(default_factory=list)


class JobBatch(BaseModel):
    jobs: list[Job]
    identified_job_count: int = 0
    extracted_job_count: int = 0
    failed_job_count: int = 0
    duplicate_job_count: int = 0
    extraction_failures: list[str] = Field(default_factory=list)
