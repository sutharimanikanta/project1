import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from decision_schema import JobDecision
from email_schema import EmailDraft
from form_schema import DraftBatch, FormPage
from schemas import EffectiveApplicationType, Job
from answer_memory import (
    RememberedAnswer,
    is_personal_question,
    memory_id_for,
    profile_fingerprint,
    question_similarity,
    utc_now,
)
from application_assistant import ApplicationConversationMessage

RouteName = Literal["EMAIL", "GOOGLE_FORM", "BOTH", "MANUAL_REVIEW"]
PreparationStatus = Literal[
    "NOT_STARTED", "AWAITING_APPROVAL", "AWAITING_METHOD", "PREPARED", "FAILED"
]
ApplicationStatus = Literal[
    "PARSED",
    "FILTERED",
    "EVALUATION_FAILED",
    "EVALUATED",
    "AWAITING_APPROVAL",
    "AWAITING_METHOD",
    "PREPARED",
    "FILLED_NOT_SUBMITTED",
    "MANUAL_REVIEW",
    "REJECTED",
    "SUBMITTED",
]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _canonicalize(value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(value.split()).casefold()
    if isinstance(value, dict):
        return {key: _canonicalize(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        normalized = [_canonicalize(item) for item in value]
        return sorted(
            normalized,
            key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False),
        )
    return value


def job_fingerprint(job: Job) -> str:
    data = job.model_dump(mode="json")
    data.pop("effective_application_type", None)
    canonical = _canonicalize(data)
    payload = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def job_id_from_job(job: Job) -> str:
    return f"job_{job_fingerprint(job)[:24]}"


class ApplicationRecord(BaseModel):
    job_id: str
    fingerprint: str
    job: Job
    batch_id: str | None = None
    decision: JobDecision | None = None
    filter_reasons: list[str] = Field(default_factory=list)
    route: RouteName = "MANUAL_REVIEW"
    effective_application_type: EffectiveApplicationType = (
        EffectiveApplicationType.MANUAL_REVIEW
    )
    available_workflows: list[Literal["EMAIL", "GOOGLE_FORM"]] = Field(
        default_factory=list
    )
    selected_application_method: Literal["EMAIL", "GOOGLE_FORM"] | None = None
    application_email: str | None = None
    form_url: str | None = None
    preparation_status: PreparationStatus = "NOT_STARTED"
    application_status: ApplicationStatus = "PARSED"
    email_draft: EmailDraft | None = None
    form_page: FormPage | None = None
    form_drafts: DraftBatch | None = None
    messages: list[str] = Field(default_factory=list)
    error_details: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)
    is_duplicate: bool = False

    @property
    def match_score(self) -> int | None:
        return self.decision.match_score if self.decision else None

    @classmethod
    def from_job(cls, job: Job) -> "ApplicationRecord":
        return cls(
            job_id=job_id_from_job(job),
            fingerprint=job_fingerprint(job),
            job=job,
        )


class ApplicationTracker:
    def __init__(self, db_path: str | Path = "job_applications.sqlite3"):
        self.db_path = Path(db_path)

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS applications (
                    job_id TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL UNIQUE,
                    company TEXT,
                    role TEXT,
                    job_description TEXT NOT NULL,
                    match_score INTEGER,
                    decision TEXT,
                    application_type TEXT NOT NULL,
                    selected_application_method TEXT,
                    preparation_status TEXT NOT NULL,
                    application_status TEXT NOT NULL,
                    email_draft TEXT,
                    form_preparation_status TEXT,
                    error_details TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    record_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_applications_status "
                "ON applications(application_status)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_applications_updated "
                "ON applications(updated_at)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS remembered_answers (
                    memory_id TEXT PRIMARY KEY,
                    question TEXT NOT NULL,
                    normalized_question TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    context TEXT NOT NULL,
                    company TEXT,
                    role TEXT,
                    profile_fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS application_conversations (
                    message_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                    question TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(job_id) REFERENCES applications(job_id)
                        ON DELETE CASCADE
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_conversations_job "
                "ON application_conversations(job_id, created_at)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS reusable_insights (
                    insight_id TEXT PRIMARY KEY,
                    content TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.commit()

    def list_reusable_insights(self) -> list[dict[str, str]]:
        self.initialize()
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT insight_id, content FROM reusable_insights "
                "ORDER BY updated_at DESC, created_at DESC"
            ).fetchall()
        return [
            {"insight_id": row[0], "content": row[1]}
            for row in rows
        ]

    def save_reusable_insight(self, content: str) -> dict[str, str]:
        normalized = " ".join(content.split())
        if not normalized:
            raise ValueError("Enter an insight before storing it.")
        self.initialize()
        with closing(self._connect()) as connection:
            existing = connection.execute(
                "SELECT insight_id, content FROM reusable_insights WHERE content = ?",
                (normalized,),
            ).fetchone()
            if existing:
                return {"insight_id": existing[0], "content": existing[1]}
            insight_id = f"insight_{uuid4().hex}"
            now = utc_now().isoformat()
            connection.execute(
                "INSERT INTO reusable_insights("
                "insight_id, content, created_at, updated_at"
                ") VALUES (?, ?, ?, ?)",
                (insight_id, normalized, now, now),
            )
            connection.commit()
        return {"insight_id": insight_id, "content": normalized}

    def delete_reusable_insight(self, insight_id: str) -> bool:
        self.initialize()
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "DELETE FROM reusable_insights WHERE insight_id = ?",
                (insight_id,),
            )
            connection.commit()
        return cursor.rowcount > 0

    def save(self, record: ApplicationRecord) -> ApplicationRecord:
        self.initialize()
        existing = self.get(record.job_id)
        if existing:
            record.created_at = existing.created_at
        record.updated_at = _utc_now()
        persisted = record.model_copy(update={"is_duplicate": False})
        job_description = "\n".join(record.job.job_description)
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO applications (
                    job_id, fingerprint, company, role, job_description, match_score,
                    decision, application_type, selected_application_method,
                    preparation_status, application_status, email_draft,
                    form_preparation_status, error_details, created_at, updated_at,
                    record_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    fingerprint = excluded.fingerprint,
                    company = excluded.company,
                    role = excluded.role,
                    job_description = excluded.job_description,
                    match_score = excluded.match_score,
                    decision = excluded.decision,
                    application_type = excluded.application_type,
                    selected_application_method = excluded.selected_application_method,
                    preparation_status = excluded.preparation_status,
                    application_status = excluded.application_status,
                    email_draft = excluded.email_draft,
                    form_preparation_status = excluded.form_preparation_status,
                    error_details = excluded.error_details,
                    updated_at = excluded.updated_at,
                    record_json = excluded.record_json
                """,
                (
                    persisted.job_id,
                    persisted.fingerprint,
                    persisted.job.company,
                    persisted.job.role,
                    job_description,
                    persisted.match_score,
                    persisted.decision.decision if persisted.decision else None,
                    persisted.job.application_type.value,
                    persisted.selected_application_method,
                    persisted.preparation_status,
                    persisted.application_status,
                    (
                        persisted.email_draft.model_dump_json()
                        if persisted.email_draft
                        else None
                    ),
                    persisted.preparation_status if persisted.form_page else None,
                    json.dumps(persisted.error_details),
                    persisted.created_at.isoformat(),
                    persisted.updated_at.isoformat(),
                    persisted.model_dump_json(),
                ),
            )
            connection.commit()
        return persisted

    def get(self, job_id: str) -> ApplicationRecord | None:
        self.initialize()
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT record_json FROM applications WHERE job_id = ?", (job_id,)
            ).fetchone()
        return self._decode(row[0]) if row else None

    def find_duplicate(self, job: Job) -> ApplicationRecord | None:
        self.initialize()
        fingerprint = job_fingerprint(job)
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT record_json FROM applications WHERE fingerprint = ?",
                (fingerprint,),
            ).fetchone()
        return self._decode(row[0]) if row else None

    def list_records(self) -> list[ApplicationRecord]:
        self.initialize()
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT record_json FROM applications ORDER BY updated_at DESC"
            ).fetchall()
        return [self._decode(row[0]) for row in rows]

    def list_incomplete(self) -> list[ApplicationRecord]:
        return [
            record
            for record in self.list_records()
            if record.application_status
            not in {"FILTERED", "REJECTED", "SUBMITTED"}
        ]

    def reset_generated_metadata(
        self, job_ids: set[str] | list[str] | tuple[str, ...]
    ) -> list[ApplicationRecord]:
        reset_records: list[ApplicationRecord] = []
        for job_id in dict.fromkeys(job_ids):
            record = self.get(job_id)
            if record is None or record.application_status == "SUBMITTED":
                continue
            record.email_draft = None
            record.form_page = None
            record.form_drafts = None
            record.selected_application_method = None
            record.preparation_status = "AWAITING_APPROVAL"
            record.application_status = "AWAITING_APPROVAL"
            record.error_details = []
            reset_records.append(self.save(record))
            self.clear_conversation(job_id)
        return reset_records

    def delete_unsent(self, job_id: str) -> bool:
        record = self.get(job_id)
        if record is None:
            raise KeyError(f"Unknown job ID: {job_id}")
        if record.application_status == "SUBMITTED":
            raise ValueError("Submitted application records cannot be deleted")

        self.initialize()
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "DELETE FROM applications WHERE job_id = ? AND "
                "application_status != ?",
                (job_id, "SUBMITTED"),
            )
            connection.commit()
        return cursor.rowcount > 0

    def clear_drafts(
        self, job_ids: list[str] | tuple[str, ...] | set[str]
    ) -> list[str]:
        cleared: list[str] = []
        unique_ids = list(dict.fromkeys(job_ids))
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            try:
                for job_id in unique_ids:
                    row = connection.execute(
                        "SELECT record_json FROM applications WHERE job_id = ?",
                        (job_id,),
                    ).fetchone()
                    if row is None:
                        continue
                    record = self._decode(row[0])
                    record.email_draft = None
                    record.form_page = None
                    record.form_drafts = None
                    record.selected_application_method = None
                    record.application_status = (
                        "SUBMITTED"
                        if record.application_status == "SUBMITTED"
                        else "AWAITING_APPROVAL"
                    )
                    record.preparation_status = "AWAITING_APPROVAL"
                    record.updated_at = _utc_now()
                    self._write_record(connection, record)
                    connection.execute(
                        "DELETE FROM application_conversations WHERE job_id = ?",
                        (job_id,),
                    )
                    cleared.append(job_id)
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return cleared

    def delete_many(
        self,
        job_ids: list[str] | tuple[str, ...] | set[str],
        *,
        include_submitted: bool = False,
    ) -> list[str]:
        unique_ids = list(dict.fromkeys(job_ids))
        if not unique_ids:
            return []
        deleted: list[str] = []
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            try:
                for job_id in unique_ids:
                    row = connection.execute(
                        "SELECT application_status FROM applications WHERE job_id = ?",
                        (job_id,),
                    ).fetchone()
                    if row is None:
                        continue
                    if row[0] == "SUBMITTED" and not include_submitted:
                        continue
                    cursor = connection.execute(
                        "DELETE FROM applications WHERE job_id = ?", (job_id,)
                    )
                    if cursor.rowcount:
                        deleted.append(job_id)
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return deleted

    def delete_all(
        self, *, include_submitted: bool = False
    ) -> list[str]:
        return self.delete_many(
            [record.job_id for record in self.list_records()],
            include_submitted=include_submitted,
        )

    def answer_memory_enabled(self) -> bool:
        self.initialize()
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE key = 'answer_memory_enabled'"
            ).fetchone()
        return row is None or row[0] == "1"

    def set_answer_memory_enabled(self, enabled: bool) -> None:
        self.initialize()
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO app_settings(key, value) VALUES('answer_memory_enabled', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                ("1" if enabled else "0",),
            )
            connection.commit()

    def theme_preference(self) -> Literal["light", "dark"]:
        self.initialize()
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE key = 'ui_theme'"
            ).fetchone()
        return "dark" if row and row[0] == "dark" else "light"

    def set_theme_preference(self, theme: str) -> None:
        if theme not in {"light", "dark"}:
            raise ValueError("Theme must be either light or dark")
        self.initialize()
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO app_settings(key, value) VALUES('ui_theme', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (theme,),
            )
            connection.commit()

    def remember_answer(
        self,
        *,
        question: str,
        answer: str,
        context: str,
        company: str | None,
        role: str | None,
        candidate_profile: dict,
    ) -> RememberedAnswer:
        if is_personal_question(question):
            raise ValueError(
                "Personal/contact information must remain in the candidate profile."
            )
        if not answer.strip():
            raise ValueError("Only a non-empty approved answer can be remembered")
        self.initialize()
        normalized = " ".join(question.casefold().split())
        now = utc_now()
        memory_id = memory_id_for(question, context)
        fingerprint = profile_fingerprint(candidate_profile)
        with closing(self._connect()) as connection:
            existing = connection.execute(
                "SELECT created_at FROM remembered_answers WHERE memory_id = ?",
                (memory_id,),
            ).fetchone()
            created_at = existing[0] if existing else now.isoformat()
            connection.execute(
                """
                INSERT INTO remembered_answers(
                    memory_id, question, normalized_question, answer, context,
                    company, role, profile_fingerprint, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(memory_id) DO UPDATE SET
                    question = excluded.question,
                    normalized_question = excluded.normalized_question,
                    answer = excluded.answer,
                    company = excluded.company,
                    role = excluded.role,
                    profile_fingerprint = excluded.profile_fingerprint,
                    updated_at = excluded.updated_at
                """,
                (
                    memory_id,
                    question.strip(),
                    normalized,
                    answer.strip(),
                    context.strip(),
                    company,
                    role,
                    fingerprint,
                    created_at,
                    now.isoformat(),
                ),
            )
            connection.commit()
        return self.get_remembered_answer(memory_id)

    def list_remembered_answers(self) -> list[RememberedAnswer]:
        self.initialize()
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT memory_id, question, normalized_question, answer, context,
                       company, role, profile_fingerprint, created_at, updated_at
                FROM remembered_answers
                ORDER BY updated_at DESC
                """
            ).fetchall()
        return [self._decode_remembered(row) for row in rows]

    def get_remembered_answer(self, memory_id: str) -> RememberedAnswer:
        self.initialize()
        with closing(self._connect()) as connection:
            row = connection.execute(
                """
                SELECT memory_id, question, normalized_question, answer, context,
                       company, role, profile_fingerprint, created_at, updated_at
                FROM remembered_answers WHERE memory_id = ?
                """,
                (memory_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown remembered answer: {memory_id}")
        return self._decode_remembered(row)

    def find_remembered_answers(
        self,
        question: str,
        candidate_profile: dict,
        *,
        limit: int = 3,
        minimum_similarity: float = 0.45,
    ) -> list[RememberedAnswer]:
        if not self.answer_memory_enabled() or is_personal_question(question):
            return []
        current_fingerprint = profile_fingerprint(candidate_profile)
        ranked = []
        for remembered in self.list_remembered_answers():
            similarity = question_similarity(question, remembered.question)
            if similarity < minimum_similarity:
                continue
            remembered.profile_changed = (
                remembered.profile_fingerprint != current_fingerprint
            )
            remembered.similarity = similarity
            ranked.append(remembered)
        ranked.sort(
            key=lambda item: (not item.profile_changed, item.similarity),
            reverse=True,
        )
        return ranked[:limit]

    def update_remembered_answer(
        self, memory_id: str, *, question: str, answer: str, context: str
    ) -> RememberedAnswer:
        if not answer.strip():
            raise ValueError("A remembered answer cannot be empty")
        self.get_remembered_answer(memory_id)
        if is_personal_question(question):
            raise ValueError("Personal information cannot be stored in answer memory.")
        with closing(self._connect()) as connection:
            connection.execute(
                """
                UPDATE remembered_answers
                SET question = ?, normalized_question = ?, answer = ?, context = ?,
                    updated_at = ?
                WHERE memory_id = ?
                """,
                (
                    question.strip(),
                    " ".join(question.casefold().split()),
                    answer.strip(),
                    context.strip(),
                    utc_now().isoformat(),
                    memory_id,
                ),
            )
            connection.commit()
        return self.get_remembered_answer(memory_id)

    def delete_remembered_answer(self, memory_id: str) -> bool:
        self.initialize()
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "DELETE FROM remembered_answers WHERE memory_id = ?", (memory_id,)
            )
            connection.commit()
        return cursor.rowcount > 0

    def append_conversation_message(
        self,
        job_id: str,
        *,
        role: Literal["user", "assistant"],
        question: str,
        content: str,
    ) -> ApplicationConversationMessage:
        if self.get(job_id) is None:
            raise KeyError(f"Unknown job ID: {job_id}")
        if not content.strip():
            raise ValueError("Conversation messages cannot be empty")
        now = utc_now()
        message = ApplicationConversationMessage(
            message_id=f"message_{uuid4().hex}",
            job_id=job_id,
            role=role,
            question=question.strip(),
            content=content.strip(),
            created_at=now,
            updated_at=now,
        )
        with closing(self._connect()) as connection:
            connection.execute(
                """
                INSERT INTO application_conversations(
                    message_id, job_id, role, question, content,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message.message_id,
                    message.job_id,
                    message.role,
                    message.question,
                    message.content,
                    message.created_at.isoformat(),
                    message.updated_at.isoformat(),
                ),
            )
            connection.commit()
        return message

    def list_conversation(
        self, job_id: str
    ) -> list[ApplicationConversationMessage]:
        self.initialize()
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT message_id, job_id, role, question, content,
                       created_at, updated_at
                FROM application_conversations
                WHERE job_id = ?
                ORDER BY created_at, message_id
                """,
                (job_id,),
            ).fetchall()
        return [
            ApplicationConversationMessage(
                message_id=row[0],
                job_id=row[1],
                role=row[2],
                question=row[3],
                content=row[4],
                created_at=datetime.fromisoformat(row[5]),
                updated_at=datetime.fromisoformat(row[6]),
            )
            for row in rows
        ]

    def update_conversation_message(
        self, message_id: str, *, content: str
    ) -> ApplicationConversationMessage:
        if not content.strip():
            raise ValueError("Conversation messages cannot be empty")
        self.initialize()
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                """
                UPDATE application_conversations
                SET content = ?, updated_at = ?
                WHERE message_id = ? AND role = 'assistant'
                """,
                (content.strip(), utc_now().isoformat(), message_id),
            )
            if not cursor.rowcount:
                raise KeyError(f"Unknown assistant message: {message_id}")
            row = connection.execute(
                """
                SELECT message_id, job_id, role, question, content,
                       created_at, updated_at
                FROM application_conversations WHERE message_id = ?
                """,
                (message_id,),
            ).fetchone()
            connection.commit()
        return ApplicationConversationMessage(
            message_id=row[0],
            job_id=row[1],
            role=row[2],
            question=row[3],
            content=row[4],
            created_at=datetime.fromisoformat(row[5]),
            updated_at=datetime.fromisoformat(row[6]),
        )

    def delete_conversation_message(self, message_id: str) -> bool:
        self.initialize()
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "DELETE FROM application_conversations WHERE message_id = ?",
                (message_id,),
            )
            connection.commit()
        return cursor.rowcount > 0

    def clear_conversation(self, job_id: str) -> int:
        self.initialize()
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "DELETE FROM application_conversations WHERE job_id = ?",
                (job_id,),
            )
            connection.commit()
        return cursor.rowcount

    def _write_record(
        self, connection: sqlite3.Connection, record: ApplicationRecord
    ) -> None:
        persisted = record.model_copy(update={"is_duplicate": False})
        connection.execute(
            """
            UPDATE applications SET
                match_score = ?,
                selected_application_method = ?,
                preparation_status = ?,
                application_status = ?,
                email_draft = ?,
                form_preparation_status = ?,
                error_details = ?,
                updated_at = ?,
                record_json = ?
            WHERE job_id = ?
            """,
            (
                persisted.match_score,
                persisted.selected_application_method,
                persisted.preparation_status,
                persisted.application_status,
                (
                    persisted.email_draft.model_dump_json()
                    if persisted.email_draft
                    else None
                ),
                persisted.preparation_status if persisted.form_page else None,
                json.dumps(persisted.error_details),
                persisted.updated_at.isoformat(),
                persisted.model_dump_json(),
                persisted.job_id,
            ),
        )

    def update_status(
        self,
        job_id: str,
        *,
        application_status: ApplicationStatus,
        error_details: list[str] | None = None,
    ) -> ApplicationRecord:
        record = self.get(job_id)
        if record is None:
            raise KeyError(f"Unknown job ID: {job_id}")
        record.application_status = application_status
        if error_details is not None:
            record.error_details = error_details
        return self.save(record)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _decode(payload: str) -> ApplicationRecord:
        return ApplicationRecord.model_validate_json(payload)

    @staticmethod
    def _decode_remembered(row) -> RememberedAnswer:
        return RememberedAnswer(
            memory_id=row[0],
            question=row[1],
            normalized_question=row[2],
            answer=row[3],
            context=row[4],
            company=row[5],
            role=row[6],
            profile_fingerprint=row[7],
            created_at=datetime.fromisoformat(row[8]),
            updated_at=datetime.fromisoformat(row[9]),
        )
