import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from application_router import ApplicationRouter
from application_tracker import ApplicationTracker
from decision_schema import DecisionBatch, JobDecision
from email_schema import EmailDraft
from form_schema import DraftAnswer, DraftBatch, FormPage, FormQuestion
from schemas import ApplicationType, Job, JobBatch
from workflow_orchestrator import WorkflowOrchestrator


def _job(index: int = 1, **overrides) -> Job:
    values = {
        "company": f"Company {index}",
        "role": f"Engineer {index}",
        "job_description": ["Build reliable backend services."],
        "required_skills": ["Python"],
        "application_type": ApplicationType.EMAIL,
        "application_email": [f"jobs{index}@example.com"],
    }
    values.update(overrides)
    return Job(**values)


def _decision(job: Job, decision: str = "APPLY") -> DecisionBatch:
    return DecisionBatch(
        decisions=[
            JobDecision(
                company=job.company or "Unknown company",
                role=job.role or "Unknown role",
                decision=decision,
                match_score=82,
                eligibility_status="ELIGIBLE",
                reasons=["Relevant backend skills."],
            )
        ]
    )


class WorkflowOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.tracker = ApplicationTracker(
            Path(self.directory.name) / "applications.sqlite3"
        )
        self.email_draft = EmailDraft(
            recipient="jobs1@example.com",
            subject="Application",
            body="Hello",
            reasoning="Relevant",
        )
        self.email_workflow = Mock(return_value=self.email_draft)
        self.form_extractor = Mock()
        self.answer_generator = Mock()
        self.router = ApplicationRouter(
            email_workflow=self.email_workflow,
            form_extraction_workflow=self.form_extractor,
            answer_generation_workflow=self.answer_generator,
        )
        self.evaluator = Mock(
            side_effect=lambda batch: _decision(batch.jobs[0])
        )
        self.orchestrator = WorkflowOrchestrator(
            tracker=self.tracker,
            router=self.router,
            parser=Mock(),
            decision_evaluator=self.evaluator,
        )

    def tearDown(self):
        self.directory.cleanup()

    def test_multiple_jobs_are_processed_in_one_batch(self):
        records = self.orchestrator.process_batch(
            JobBatch(jobs=[_job(1), _job(2)]), batch_id="batch-1"
        )

        self.assertEqual(len(records), 2)
        self.assertEqual(self.evaluator.call_count, 2)
        self.assertEqual(
            [record.application_status for record in records],
            ["AWAITING_APPROVAL", "AWAITING_APPROVAL"],
        )
        self.assertEqual(records[0].route, "EMAIL")
        self.assertEqual(records[1].route, "EMAIL")
        self.assertEqual(
            {record.batch_id for record in records}, {"batch-1"}
        )
        self.assertEqual(self.tracker.list_records(), [])

    def test_incomplete_job_is_tracked_instead_of_dropped(self):
        incomplete = _job(
            company=None,
            role=None,
            job_description=[],
            required_skills=[],
            application_type=ApplicationType.UNKNOWN,
            application_email=[],
        )

        record = self.orchestrator.process_batch(JobBatch(jobs=[incomplete]))[0]

        self.assertEqual(record.route, "MANUAL_REVIEW")
        self.assertEqual(record.application_status, "MANUAL_REVIEW")
        self.assertIsNone(self.tracker.get(record.job_id))

    def test_duplicate_job_reuses_persisted_evaluation(self):
        job = _job()
        first = self.orchestrator.process_batch(JobBatch(jobs=[job]))[0]
        first = self.orchestrator.select_for_preparation(first)
        duplicate = self.orchestrator.process_batch(
            JobBatch(jobs=[job.model_copy(deep=True)])
        )[0]
        duplicate = self.orchestrator.select_for_preparation(duplicate)

        self.assertTrue(duplicate.is_duplicate)
        self.assertEqual(first.job_id, duplicate.job_id)
        self.assertEqual(self.tracker.list_records(), [first])
        self.assertEqual(self.evaluator.call_count, 2)

    def test_evaluation_failure_is_isolated_to_one_job(self):
        def evaluate(batch):
            job = batch.jobs[0]
            if job.company == "Company 1":
                raise RuntimeError("Groq provider unavailable")
            return _decision(job)

        self.orchestrator.decision_evaluator = Mock(side_effect=evaluate)

        records = self.orchestrator.process_batch(
            JobBatch(jobs=[_job(1), _job(2)])
        )

        self.assertEqual(records[0].application_status, "EVALUATION_FAILED")
        self.assertIn("provider unavailable", records[0].error_details[0])
        self.assertEqual(records[1].application_status, "AWAITING_APPROVAL")

    def test_email_route_is_prepared_once_for_reruns(self):
        record = self.orchestrator.process_batch(JobBatch(jobs=[_job()]))[0]
        self.orchestrator.select_for_preparation(record)

        prepared = self.orchestrator.approve_and_prepare(record.job_id)
        repeated = self.orchestrator.approve_and_prepare(record.job_id)

        self.assertEqual(prepared.application_status, "PREPARED")
        self.assertEqual(repeated.preparation_status, "PREPARED")
        self.email_workflow.assert_called_once()

    def test_google_form_route_prepares_extracted_answers(self):
        page = FormPage(
            page_number=1,
            questions=[
                FormQuestion(
                    question_id="entry.1",
                    question="Why this role?",
                    field_type="LONG_TEXT",
                )
            ],
            form_url="https://docs.google.com/forms/d/e/form-id/viewform",
        )
        drafts = DraftBatch(
            answers=[
                DraftAnswer(
                    question_id="entry.1",
                    question="Why this role?",
                    answer="Backend experience",
                    reasoning="Relevant",
                )
            ]
        )
        self.form_extractor.return_value = page
        self.answer_generator.return_value = drafts
        job = _job(
            application_type=ApplicationType.FORM,
            application_email=[],
            application_urls=[page.form_url],
        )
        record = self.orchestrator.process_batch(JobBatch(jobs=[job]))[0]
        self.orchestrator.select_for_preparation(record)

        prepared = self.orchestrator.approve_and_prepare(record.job_id)

        self.assertEqual(prepared.route, "GOOGLE_FORM")
        self.assertEqual(prepared.selected_application_method, "GOOGLE_FORM")
        self.assertEqual(prepared.form_drafts, drafts)

    def test_both_route_requires_and_honors_user_selection(self):
        job = _job(
            application_type=ApplicationType.BOTH,
            application_urls=[
                "https://docs.google.com/forms/d/e/form-id/viewform"
            ],
        )
        record = self.orchestrator.process_batch(JobBatch(jobs=[job]))[0]
        self.orchestrator.select_for_preparation(record)

        waiting = self.orchestrator.approve_and_prepare(record.job_id)
        prepared = self.orchestrator.approve_and_prepare(
            record.job_id, selected_method="EMAIL"
        )

        self.assertEqual(waiting.application_status, "AWAITING_METHOD")
        self.assertEqual(prepared.selected_application_method, "EMAIL")
        self.assertEqual(prepared.application_status, "PREPARED")

    def test_invalid_url_and_unknown_route_require_manual_review(self):
        invalid = _job(
            application_type=ApplicationType.FORM,
            application_email=[],
            application_urls=["https://example.com/apply"],
        )
        unknown = _job(
            2,
            application_type=ApplicationType.UNKNOWN,
            application_email=[],
        )

        records = self.orchestrator.process_batch(
            JobBatch(jobs=[invalid, unknown])
        )

        self.assertTrue(all(record.route == "MANUAL_REVIEW" for record in records))
        self.form_extractor.assert_not_called()

    def test_preparation_failure_preserves_route_for_retry(self):
        self.email_workflow.side_effect = RuntimeError("provider unavailable")
        record = self.orchestrator.process_batch(JobBatch(jobs=[_job()]))[0]
        self.orchestrator.select_for_preparation(record)

        failed = self.orchestrator.approve_and_prepare(record.job_id)
        self.assertEqual(failed.route, "EMAIL")
        self.assertEqual(failed.preparation_status, "FAILED")
        self.assertEqual(failed.application_status, "MANUAL_REVIEW")

        self.email_workflow.side_effect = None
        self.email_workflow.return_value = self.email_draft
        recovered = self.orchestrator.approve_and_prepare(failed.job_id)

        self.assertEqual(recovered.route, "EMAIL")
        self.assertEqual(recovered.preparation_status, "PREPARED")

    def test_rejected_job_cannot_be_selected_for_preparation(self):
        job = _job()
        self.evaluator.side_effect = lambda batch: _decision(
            batch.jobs[0], "REJECT"
        )
        record = self.orchestrator.process_batch(JobBatch(jobs=[job]))[0]

        with self.assertRaisesRegex(ValueError, "Rejected jobs"):
            self.orchestrator.select_for_preparation(record)
        self.assertEqual(self.tracker.list_records(), [])

    def test_review_job_is_persistent_only_after_explicit_selection(self):
        self.evaluator.side_effect = lambda batch: _decision(
            batch.jobs[0], "REVIEW"
        )
        record = self.orchestrator.process_batch(JobBatch(jobs=[_job()]))[0]
        self.assertEqual(self.tracker.list_records(), [])

        selected = self.orchestrator.select_for_preparation(record)

        self.assertEqual(selected.decision.decision, "REVIEW")
        self.assertIsNotNone(self.tracker.get(record.job_id))


if __name__ == "__main__":
    unittest.main()
