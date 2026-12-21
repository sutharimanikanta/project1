import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import streamlit as st
from streamlit.testing.v1 import AppTest

from application_tracker import ApplicationRecord, ApplicationTracker
from decision_schema import JobDecision
from email_schema import EmailDraft
from form_schema import DraftAnswer, DraftBatch, FormPage, FormQuestion
from schemas import EffectiveApplicationType, Job
from workflow_orchestrator import WorkflowOrchestrator


class StreamlitDashboardTests(unittest.TestCase):
    def test_rerun_does_not_reprocess_existing_intake(self):
        st.cache_resource.clear()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "applications.sqlite3"
            previous = os.environ.get("JOB_APPLICATION_DB")
            os.environ["JOB_APPLICATION_DB"] = str(database)
            record = ApplicationRecord.from_job(
                Job(company="Rerun AI", role="Engineer")
            )
            try:
                with patch.object(
                    WorkflowOrchestrator,
                    "process_text",
                    return_value=[record],
                ) as process:
                    app_path = Path(__file__).resolve().parents[1] / "main.py"
                    app = AppTest.from_file(str(app_path)).run()
                    app.text_area(key="intake_text").input("Job post").run()
                    parse_button = next(
                        button
                        for button in app.button
                        if button.label == "Parse and evaluate batch"
                    )
                    parse_button.click().run()
                    self.assertEqual(process.call_count, 1)
                    app.run()
                    self.assertEqual(process.call_count, 1)
                    next(
                        button
                        for button in app.button
                        if button.label == "Parse and evaluate batch"
                    ).click().run()
                    self.assertEqual(process.call_count, 1)
                    self.assertEqual(ApplicationTracker(database).list_records(), [])
            finally:
                if previous is None:
                    os.environ.pop("JOB_APPLICATION_DB", None)
                else:
                    os.environ["JOB_APPLICATION_DB"] = previous

    def test_reset_clears_scoped_metadata_but_preserves_submitted_record(self):
        st.cache_resource.clear()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "applications.sqlite3"
            previous = os.environ.get("JOB_APPLICATION_DB")
            os.environ["JOB_APPLICATION_DB"] = str(database)
            tracker = ApplicationTracker(database)
            pending = ApplicationRecord.from_job(
                Job(
                    company="Reset AI",
                    role="Engineer",
                    application_email=["jobs@reset.example"],
                )
            )
            pending.decision = JobDecision(
                company="Reset AI",
                role="Engineer",
                decision="APPLY",
                match_score=80,
                eligibility_status="ELIGIBLE",
            )
            pending.email_draft = EmailDraft(
                recipient="jobs@reset.example",
                subject="Old",
                body="Old draft",
                reasoning="Old profile",
            )
            pending.application_status = "PREPARED"
            pending.preparation_status = "PREPARED"
            submitted = ApplicationRecord.from_job(
                Job(company="Submitted AI", role="Engineer")
            )
            submitted.application_status = "SUBMITTED"
            tracker.save(pending)
            tracker.save(submitted)
            try:
                with patch.object(
                    WorkflowOrchestrator,
                    "process_text",
                    return_value=[pending],
                ):
                    app_path = Path(__file__).resolve().parents[1] / "main.py"
                    app = AppTest.from_file(str(app_path)).run()
                    app.text_area(key="intake_text").input("Job post").run()
                    next(
                        button
                        for button in app.button
                        if button.label == "Parse and evaluate batch"
                    ).click().run()
                    app.button(key="reset_application_metadata").click().run()

                self.assertNotIn("current_batch", app.session_state)
                self.assertIsNone(tracker.get(pending.job_id).email_draft)
                self.assertEqual(
                    tracker.get(submitted.job_id).application_status,
                    "SUBMITTED",
                )
            finally:
                if previous is None:
                    os.environ.pop("JOB_APPLICATION_DB", None)
                else:
                    os.environ["JOB_APPLICATION_DB"] = previous

    def test_current_batch_job_can_be_selected_from_preparation_page(self):
        st.cache_resource.clear()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "applications.sqlite3"
            previous = os.environ.get("JOB_APPLICATION_DB")
            os.environ["JOB_APPLICATION_DB"] = str(database)
            tracker = ApplicationTracker(database)
            batch_record = ApplicationRecord.from_job(
                Job(
                    company="Batch AI",
                    role="Engineer",
                    application_email=["jobs@batch.example"],
                )
            )
            batch_record.decision = JobDecision(
                company="Batch AI",
                role="Engineer",
                decision="APPLY",
                match_score=80,
                eligibility_status="ELIGIBLE",
            )
            try:
                with patch.object(
                    WorkflowOrchestrator,
                    "process_text",
                    return_value=[batch_record],
                ):
                    app_path = Path(__file__).resolve().parents[1] / "main.py"
                    app = AppTest.from_file(str(app_path)).run()
                    app.text_area(key="intake_text").input("Job post").run()
                    next(
                        button
                        for button in app.button
                        if button.label == "Parse and evaluate batch"
                    ).click().run()

                    preparation_selector = app.selectbox(
                        key="selected_preparation_job"
                    )
                    self.assertTrue(
                        any(
                            "Batch AI" in option
                            and "[current batch]" in option
                            for option in preparation_selector.options
                        )
                    )
                    app.button(
                        key=f"select_preparation_{batch_record.job_id}"
                    ).click().run()

                self.assertIsNotNone(tracker.get(batch_record.job_id))
            finally:
                if previous is None:
                    os.environ.pop("JOB_APPLICATION_DB", None)
                else:
                    os.environ["JOB_APPLICATION_DB"] = previous

    def test_reset_current_batch_preserves_historical_records(self):
        st.cache_resource.clear()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "applications.sqlite3"
            previous = os.environ.get("JOB_APPLICATION_DB")
            os.environ["JOB_APPLICATION_DB"] = str(database)
            tracker = ApplicationTracker(database)
            historical = ApplicationRecord.from_job(
                Job(company="History AI", role="Engineer")
            )
            tracker.save(historical)
            batch_record = ApplicationRecord.from_job(
                Job(company="Batch AI", role="Engineer")
            )
            try:
                with patch.object(
                    WorkflowOrchestrator,
                    "process_text",
                    return_value=[batch_record],
                ):
                    app_path = Path(__file__).resolve().parents[1] / "main.py"
                    app = AppTest.from_file(str(app_path)).run()
                    app.text_area(key="intake_text").input("Job post").run()
                    next(
                        button
                        for button in app.button
                        if button.label == "Parse and evaluate batch"
                    ).click().run()
                    app.button(key="reset_current_batch").click().run()

                self.assertNotIn("current_batch", app.session_state)
                self.assertIsNotNone(tracker.get(historical.job_id))
            finally:
                if previous is None:
                    os.environ.pop("JOB_APPLICATION_DB", None)
                else:
                    os.environ["JOB_APPLICATION_DB"] = previous

    def test_preparation_excludes_historical_applications_without_current_batch(
        self,
    ):
        st.cache_resource.clear()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "applications.sqlite3"
            previous = os.environ.get("JOB_APPLICATION_DB")
            os.environ["JOB_APPLICATION_DB"] = str(database)
            tracker = ApplicationTracker(database)
            historical = ApplicationRecord.from_job(
                Job(company="History AI", role="Engineer")
            )
            historical.decision = JobDecision(
                company="History AI",
                role="Engineer",
                decision="APPLY",
                match_score=80,
                eligibility_status="ELIGIBLE",
            )
            historical.batch_id = "old-batch"
            tracker.save(historical)
            try:
                app_path = Path(__file__).resolve().parents[1] / "main.py"
                app = AppTest.from_file(str(app_path)).run()

                self.assertFalse(
                    any(
                        selectbox.key == "selected_preparation_job"
                        for selectbox in app.selectbox
                    )
                )
            finally:
                if previous is None:
                    os.environ.pop("JOB_APPLICATION_DB", None)
                else:
                    os.environ["JOB_APPLICATION_DB"] = previous

    def test_data_management_select_all_and_deselect_all(self):
        st.cache_resource.clear()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "applications.sqlite3"
            previous = os.environ.get("JOB_APPLICATION_DB")
            os.environ["JOB_APPLICATION_DB"] = str(database)
            tracker = ApplicationTracker(database)
            historical = ApplicationRecord.from_job(
                Job(company="History AI", role="Engineer")
            )
            historical.application_status = "PREPARED"
            historical.email_draft = EmailDraft(
                recipient="jobs@history.example",
                subject="Draft",
                body="Draft",
                reasoning="Test",
            )
            tracker.save(historical)
            batch_record = ApplicationRecord.from_job(
                Job(company="Batch AI", role="Engineer")
            )
            try:
                with patch.object(
                    WorkflowOrchestrator,
                    "process_text",
                    return_value=[batch_record],
                ):
                    app_path = Path(__file__).resolve().parents[1] / "main.py"
                    app = AppTest.from_file(str(app_path)).run()
                    app.text_area(key="intake_text").input("Job post").run()
                    next(
                        button
                        for button in app.button
                        if button.label == "Parse and evaluate batch"
                    ).click().run()
                    app.button(key="data_select_all").click().run()
                    self.assertEqual(len(app.session_state.data_historical), 1)
                    self.assertEqual(len(app.session_state.data_current), 1)
                    self.assertNotIn("data_browser", app.session_state)
                    self.assertNotIn("data_profile", app.session_state)
                    app.button(key="data_deselect_all").click().run()

                self.assertEqual(app.session_state.data_historical, [])
            finally:
                if previous is None:
                    os.environ.pop("JOB_APPLICATION_DB", None)
                else:
                    os.environ["JOB_APPLICATION_DB"] = previous

    def test_generated_answer_can_be_edited_saved_and_preserved_on_rerun(self):
        st.cache_resource.clear()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "applications.sqlite3"
            previous = os.environ.get("JOB_APPLICATION_DB")
            os.environ["JOB_APPLICATION_DB"] = str(database)
            tracker = ApplicationTracker(database)
            record = ApplicationRecord.from_job(
                Job(
                    company="Review AI",
                    role="Engineer",
                    application_email=[],
                    application_urls=[
                        "https://docs.google.com/forms/d/e/form-id/viewform"
                    ],
                )
            )
            record.batch_id = "batch-review"
            record.decision = JobDecision(
                company="Review AI",
                role="Engineer",
                decision="APPLY",
                match_score=80,
                eligibility_status="ELIGIBLE",
            )
            record.route = "GOOGLE_FORM"
            record.effective_application_type = (
                EffectiveApplicationType.GOOGLE_FORM
            )
            record.available_workflows = ["GOOGLE_FORM"]
            record.selected_application_method = "GOOGLE_FORM"
            record.form_url = (
                "https://docs.google.com/forms/d/e/form-id/viewform"
            )
            record.form_page = FormPage(
                page_number=1,
                questions=[
                    FormQuestion(
                        question_id="entry.1",
                        entry_id="1",
                        question="Why this role?",
                        field_type="LONG_TEXT",
                        required=True,
                    ),
                    FormQuestion(
                        question_id="entry.2",
                        entry_id="2",
                        question="Preferred start date",
                        field_type="TEXT",
                        required=True,
                    ),
                ],
                form_url=record.form_url,
            )
            record.form_drafts = DraftBatch(
                answers=[
                    DraftAnswer(
                        question_id="entry.1",
                        question="Why this role?",
                        answer="Generated answer",
                        reasoning="Generated for role",
                    ),
                    DraftAnswer(
                        question_id="entry.2",
                        question="Preferred start date",
                        answer="",
                        reasoning="Needs user confirmation",
                        needs_user_input=True,
                    ),
                ]
            )
            record.preparation_status = "PREPARED"
            record.application_status = "PREPARED"
            tracker.save(record)
            try:
                with patch.object(
                    WorkflowOrchestrator,
                    "process_text",
                    return_value=[record],
                ), patch(
                    "answer_generator.generate_answers",
                    return_value=DraftBatch(
                        answers=[
                            DraftAnswer(
                                question_id="entry.1",
                                question="Why this role?",
                                answer="Regenerated answer",
                                reasoning="Regenerated",
                            )
                        ]
                    ),
                ):
                    app_path = Path(__file__).resolve().parents[1] / "main.py"
                    app = AppTest.from_file(str(app_path)).run()
                    app.text_area(key="intake_text").input("Job post").run()
                    next(
                        button
                        for button in app.button
                        if button.label == "Parse and evaluate batch"
                    ).click().run()
                    app.button(
                        key=f"regenerate_{record.job_id}_entry.1"
                    ).click().run()
                    saved_before_accept = tracker.get(record.job_id)
                    self.assertEqual(
                        saved_before_accept.form_drafts.answers[0].answer,
                        "Generated answer",
                    )
                    app.button(
                        key=(
                            f"form_{record.job_id}_entry.1_"
                            "redraft_pending_accept"
                        )
                    ).click().run()
                    self.assertEqual(
                        app.text_area(
                            key=f"form_{record.job_id}_entry.1"
                        ).value,
                        "Regenerated answer",
                    )
                    answer_key = f"form_{record.job_id}_entry.1"
                    app.text_area(key=answer_key).input("My edited answer").run()
                    missing_key = f"form_{record.job_id}_entry.2"
                    app.text_area(key=missing_key).input("2027-01-15").run()
                    app.run()
                    self.assertEqual(
                        app.text_area(key=answer_key).value,
                        "My edited answer",
                    )
                    self.assertEqual(
                        app.text_area(key=missing_key).value,
                        "2027-01-15",
                    )
                    app.checkbox(
                        key=f"remember_{record.job_id}_entry.1"
                    ).check().run()
                    app.button(key=f"form_{record.job_id}_save").click().run()

                saved = tracker.get(record.job_id)
                self.assertEqual(
                    saved.form_drafts.answers[0].answer,
                    "My edited answer",
                )
                self.assertEqual(
                    saved.form_drafts.answers[1].answer,
                    "2027-01-15",
                )
                memories = tracker.list_remembered_answers()
                self.assertEqual(len(memories), 1)
                self.assertEqual(memories[0].answer, "My edited answer")
            finally:
                if previous is None:
                    os.environ.pop("JOB_APPLICATION_DB", None)
                else:
                    os.environ["JOB_APPLICATION_DB"] = previous

    def test_email_insights_require_acceptance_before_redraft_is_saved(self):
        st.cache_resource.clear()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "applications.sqlite3"
            previous = os.environ.get("JOB_APPLICATION_DB")
            os.environ["JOB_APPLICATION_DB"] = str(database)
            tracker = ApplicationTracker(database)
            record = ApplicationRecord.from_job(
                Job(
                    company="Email AI",
                    role="Engineer",
                    application_email=["jobs@email.example"],
                )
            )
            record.batch_id = "batch-email-review"
            record.decision = JobDecision(
                company="Email AI",
                role="Engineer",
                decision="APPLY",
                match_score=80,
                eligibility_status="ELIGIBLE",
            )
            record.route = "EMAIL"
            record.effective_application_type = (
                EffectiveApplicationType.EMAIL
            )
            record.available_workflows = ["EMAIL"]
            record.selected_application_method = "EMAIL"
            record.preparation_status = "PREPARED"
            record.application_status = "PREPARED"
            record.email_draft = EmailDraft(
                recipient="jobs@email.example",
                subject="Original subject",
                body="Original body",
                reasoning="Original reasoning",
            )
            tracker.save(record)
            redrafted = EmailDraft(
                recipient="jobs@email.example",
                subject="Redrafted subject",
                body="Redrafted body with verified project details.",
                reasoning="Incorporated supplied insights.",
            )
            try:
                with patch.object(
                    WorkflowOrchestrator,
                    "process_text",
                    return_value=[record],
                ), patch(
                    "email_generator.generate_email",
                    return_value=redrafted,
                ):
                    app_path = Path(__file__).resolve().parents[1] / "main.py"
                    app = AppTest.from_file(str(app_path)).run()
                    app.text_area(key="intake_text").input("Job post").run()
                    next(
                        button
                        for button in app.button
                        if button.label == "Parse and evaluate batch"
                    ).click().run()
                    app.text_area(
                        key=f"email_{record.job_id}_insights"
                    ).input("I built the matching pipeline with FastAPI.").run()
                    app.button(key=f"email_{record.job_id}_redraft").click().run()

                    saved_before_accept = tracker.get(record.job_id)
                    self.assertEqual(
                        saved_before_accept.email_draft.body, "Original body"
                    )
                    app.button(
                        key=f"email_{record.job_id}_accept_redraft"
                    ).click().run()

                saved = tracker.get(record.job_id)
                self.assertEqual(saved.email_draft.subject, "Redrafted subject")
                self.assertEqual(
                    saved.email_draft.body,
                    "Redrafted body with verified project details.",
                )
                self.assertEqual(
                    saved.email_draft.insights,
                    "I built the matching pipeline with FastAPI.",
                )
            finally:
                if previous is None:
                    os.environ.pop("JOB_APPLICATION_DB", None)
                else:
                    os.environ["JOB_APPLICATION_DB"] = previous

    def test_unknown_link_exposes_persistent_application_assistant(self):
        st.cache_resource.clear()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "applications.sqlite3"
            previous = os.environ.get("JOB_APPLICATION_DB")
            os.environ["JOB_APPLICATION_DB"] = str(database)
            tracker = ApplicationTracker(database)
            record = ApplicationRecord.from_job(
                Job(
                    company="Unsupported AI",
                    role="Engineer",
                    application_urls=["https://careers.unsupported.example/apply"],
                )
            )
            record.batch_id = "batch-unknown"
            record.decision = JobDecision(
                company="Unsupported AI",
                role="Engineer",
                decision="APPLY",
                match_score=80,
                eligibility_status="ELIGIBLE",
            )
            record.route = "MANUAL_REVIEW"
            record.application_status = "MANUAL_REVIEW"
            try:
                with patch.object(
                    WorkflowOrchestrator,
                    "process_text",
                    return_value=[record],
                ), patch(
                    "application_assistant.generate_application_answer",
                    return_value="Use the verified FastAPI project.",
                ):
                    app_path = Path(__file__).resolve().parents[1] / "main.py"
                    app = AppTest.from_file(str(app_path)).run()
                    app.text_area(key="intake_text").input("Job post").run()
                    next(
                        button
                        for button in app.button
                        if button.label == "Parse and evaluate batch"
                    ).click().run()
                    app.button(
                        key=f"select_preparation_{record.job_id}"
                    ).click().run()
                    question_key = f"assistant_question_{record.job_id}"
                    self.assertIsNotNone(app.text_area(key=question_key))
                    app.text_area(key=question_key).input(
                        "Describe a project you built."
                    ).run()
                    app.button(
                        key=f"assistant_generate_{record.job_id}"
                    ).click().run()

                conversation = tracker.list_conversation(record.job_id)
                self.assertEqual(
                    [message.role for message in conversation],
                    ["user", "assistant"],
                )
                self.assertEqual(
                    conversation[1].content,
                    "Use the verified FastAPI project.",
                )
                app.run()
                self.assertEqual(
                    app.text_area(
                        key=(
                            f"assistant_edit_{record.job_id}_"
                            f"{conversation[1].message_id}"
                        )
                    ).value,
                    "Use the verified FastAPI project.",
                )
            finally:
                if previous is None:
                    os.environ.pop("JOB_APPLICATION_DB", None)
                else:
                    os.environ["JOB_APPLICATION_DB"] = previous

    def test_failed_google_extraction_exposes_application_assistant(self):
        st.cache_resource.clear()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "applications.sqlite3"
            previous = os.environ.get("JOB_APPLICATION_DB")
            os.environ["JOB_APPLICATION_DB"] = str(database)
            tracker = ApplicationTracker(database)
            record = ApplicationRecord.from_job(
                Job(
                    company="Extraction AI",
                    role="Engineer",
                    application_urls=[
                        "https://docs.google.com/forms/d/e/extraction-form/viewform"
                    ],
                )
            )
            record.batch_id = "batch-extraction"
            record.decision = JobDecision(
                company="Extraction AI",
                role="Engineer",
                decision="APPLY",
                match_score=80,
                eligibility_status="ELIGIBLE",
            )
            record.route = "GOOGLE_FORM"
            record.effective_application_type = (
                EffectiveApplicationType.GOOGLE_FORM
            )
            record.available_workflows = ["GOOGLE_FORM"]
            record.selected_application_method = "GOOGLE_FORM"
            record.form_url = record.job.application_urls[0]
            record.preparation_status = "FAILED"
            record.application_status = "MANUAL_REVIEW"
            record.error_details = ["GOOGLE_FORM workflow failed: extraction"]
            tracker.save(record)
            try:
                with patch.object(
                    WorkflowOrchestrator,
                    "process_text",
                    return_value=[record],
                ):
                    app_path = Path(__file__).resolve().parents[1] / "main.py"
                    app = AppTest.from_file(str(app_path)).run()
                    app.text_area(key="intake_text").input("Job post").run()
                    next(
                        button
                        for button in app.button
                        if button.label == "Parse and evaluate batch"
                    ).click().run()
                    self.assertIsNotNone(
                        app.text_area(
                            key=f"assistant_question_{record.job_id}"
                        )
                    )
            finally:
                if previous is None:
                    os.environ.pop("JOB_APPLICATION_DB", None)
                else:
                    os.environ["JOB_APPLICATION_DB"] = previous


if __name__ == "__main__":
    unittest.main()
