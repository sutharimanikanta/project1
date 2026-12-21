from pydantic import BaseModel, ConfigDict, Field


class EmailDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipient: str = ""
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)
    suggested_attachments: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    reasoning: str = Field(min_length=1)
    insights: str = ""
