from pydantic import BaseModel, Field


class FormQuestion(BaseModel):
    question_id: str
    question: str
    field_type: str
    required: bool = False
    options: list[str] = Field(default_factory=list)
    max_length: int | None = None
    entry_id: str | None = None
    page_number: int = 1
    page_id: int | None = None
    next_page_by_option: dict[str, int] = Field(default_factory=dict)
    fillable: bool = True
    multiple_selection: bool = False
    row_label: str | None = None


class FormPage(BaseModel):
    page_number: int
    questions: list[FormQuestion]
    page_count: int = 1
    default_next_pages: dict[int, int] = Field(default_factory=dict)
    form_url: str | None = None


class DraftAnswer(BaseModel):
    question_id: str
    question: str
    answer: str
    reasoning: str
    needs_user_input: bool = False
    insights: str = ""


class DraftBatch(BaseModel):
    answers: list[DraftAnswer]
