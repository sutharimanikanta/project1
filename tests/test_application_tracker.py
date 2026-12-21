import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from application_tracker import ApplicationRecord, ApplicationTracker
from decision_schema import JobDecision
from email_schema import EmailDraft
from schemas import ApplicationType, Job


class ApplicationTrackerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "applications.sqlite3"
        self.tracker = ApplicationTracker(self.database)

    def tearDown(self):
        self.directory.cleanup()

    def test_reusable_insights_are_persistent_and_deduplicated(self):
        first = self.tracker.save_reusable_insight(
            "Built an internal FastAPI application."
        )
        duplicate = self.tracker.save_reusable_insight(
            "Built an internal FastAPI application."
        )

        self.assertEqual(first["insight_id"], duplicate["insight_id"])
        recreated = ApplicationTracker(self.database)
        self.assertEqual(
            recreated.list_reusable_insights(),
            [first],
        )
        self.assertTrue(
            recreated.delete_reusable_insight(first["insight_id"])
        )
        self.assertEqual(recreated.list_reusable_insights(), [])

    def test_theme_preference_is_persistent_and_validated(self):
        self.assertEqual(self.tracker.theme_preference(), "light")

        self.tracker.set_theme_preference("dark")

        recreated = ApplicationTracker(self.database)
        self.assertEqual(recreated.theme_preference(), "dark")
        with self.assertRaisesRegex(ValueError, "light or dark"):
            recreated.set_theme_preference("sepia")

    def test_application_survives_tracker_recreation_and_resume(self):
        job = Job(
            company="Persistent AI",
            role="Backend Engineer",
            job_description=["Build APIs."],
            application_type=ApplicationType.EMAIL,
            application_email=["jobs@persistent.example"],
        )
        record = ApplicationRecord.from_job(job)
        record.decision = JobDecision(
            company="Persistent AI",
            role="Backend Engineer",
            decision="APPLY",
            match_score=90,
            eligibility_status="ELIGIBLE",
        )
        record.route = "EMAIL"
        record.available_workflows = ["EMAIL"]
        record.selected_application_method = "EMAIL"
        record.email_draft = EmailDraft(
            recipient="jobs@persistent.example",
            subject="Application",
            body="Hello",
            reasoning="Relevant",
        )
        record.preparation_status = "PREPARED"
        record.application_status = "PREPARED"
        self.tracker.save(record)

        recovered = ApplicationTracker(self.database).get(record.job_id)

        self.assertIsNotNone(recovered)
        self.assertEqual(recovered.job.company, "Persistent AI")
        self.assertEqual(recovered.email_draft.subject, "Application")
        self.assertEqual(recovered.application_status, "PREPARED")

    def test_duplicate_detection_normalizes_case_whitespace_and_list_order(self):
        first_job = Job(
            company="Example AI",
            role="Backend Engineer",
            required_skills=["Python", "SQL"],
            application_email=["jobs@example.com"],
        )
        second_job = Job(
            company="  example ai  ",
            role="backend engineer",
            required_skills=["SQL", "python"],
            application_email=["JOBS@example.com"],
        )
        self.tracker.save(ApplicationRecord.from_job(first_job))

        duplicate = self.tracker.find_duplicate(second_job)

        self.assertIsNotNone(duplicate)
        self.assertEqual(duplicate.job.company, "Example AI")

    def test_status_and_errors_are_updated_persistently(self):
        record = ApplicationRecord.from_job(Job(company="A", role="Engineer"))
        self.tracker.save(record)

        updated = self.tracker.update_status(
            record.job_id,
            application_status="MANUAL_REVIEW",
            error_details=["Invalid application target"],
        )
        recovered = ApplicationTracker(self.database).get(record.job_id)

        self.assertEqual(updated.application_status, "MANUAL_REVIEW")
        self.assertEqual(
            recovered.error_details, ["Invalid application target"]
        )

    def test_reset_generated_metadata_preserves_submitted_and_unrelated_records(
        self,
    ):
        reset_job = ApplicationRecord.from_job(
            Job(company="Reset AI", role="Engineer")
        )
        reset_job.email_draft = EmailDraft(
            recipient="jobs@reset.example",
            subject="Old profile draft",
            body="Old body",
            reasoning="Old profile",
        )
        submitted_job = ApplicationRecord.from_job(
            Job(company="Submitted AI", role="Engineer")
        )
        submitted_job.application_status = "SUBMITTED"
        unrelated_job = ApplicationRecord.from_job(
            Job(company="Unrelated AI", role="Engineer")
        )
        unrelated_job.email_draft = EmailDraft(
            recipient="jobs@unrelated.example",
            subject="Keep this",
            body="Keep body",
            reasoning="Keep profile",
        )
        for record in (reset_job, submitted_job, unrelated_job):
            self.tracker.save(record)

        reset = self.tracker.reset_generated_metadata([reset_job.job_id])

        self.assertEqual([record.job_id for record in reset], [reset_job.job_id])
        self.assertIsNone(self.tracker.get(reset_job.job_id).email_draft)
        self.assertEqual(
            self.tracker.get(submitted_job.job_id).application_status,
            "SUBMITTED",
        )
        self.assertEqual(
            self.tracker.get(unrelated_job.job_id).email_draft.subject,
            "Keep this",
        )

    def test_delete_unsent_removes_only_target_record(self):
        target = ApplicationRecord.from_job(
            Job(company="Delete AI", role="Engineer")
        )
        submitted = ApplicationRecord.from_job(
            Job(company="Submitted AI", role="Engineer")
        )
        submitted.application_status = "SUBMITTED"
        self.tracker.save(target)
        self.tracker.save(submitted)

        self.assertTrue(self.tracker.delete_unsent(target.job_id))
        self.assertIsNone(self.tracker.get(target.job_id))
        with self.assertRaisesRegex(ValueError, "cannot be deleted"):
            self.tracker.delete_unsent(submitted.job_id)
        self.assertIsNotNone(self.tracker.get(submitted.job_id))

    def test_bulk_delete_and_draft_clear_protect_submitted_by_default(self):
        draft_record = ApplicationRecord.from_job(
            Job(company="Draft AI", role="Engineer")
        )
        draft_record.email_draft = EmailDraft(
            recipient="jobs@draft.example",
            subject="Draft",
            body="Draft body",
            reasoning="Test",
        )
        submitted = ApplicationRecord.from_job(
            Job(company="Submitted AI", role="Engineer")
        )
        submitted.application_status = "SUBMITTED"
        self.tracker.save(draft_record)
        self.tracker.save(submitted)

        cleared = self.tracker.clear_drafts([draft_record.job_id])
        self.assertIsNone(self.tracker.get(draft_record.job_id).email_draft)
        deleted = self.tracker.delete_many(
            [draft_record.job_id, submitted.job_id]
        )

        self.assertEqual(cleared, [draft_record.job_id])
        self.assertEqual(deleted, [draft_record.job_id])
        self.assertIsNone(self.tracker.get(draft_record.job_id))
        self.assertIsNotNone(self.tracker.get(submitted.job_id))

    def test_bulk_delete_can_explicitly_delete_submitted_record(self):
        submitted = ApplicationRecord.from_job(
            Job(company="Submitted AI", role="Engineer")
        )
        submitted.application_status = "SUBMITTED"
        self.tracker.save(submitted)

        deleted = self.tracker.delete_many(
            [submitted.job_id], include_submitted=True
        )

        self.assertEqual(deleted, [submitted.job_id])
        self.assertIsNone(self.tracker.get(submitted.job_id))

    def test_delete_all_preserves_submitted_without_explicit_override(self):
        draft = ApplicationRecord.from_job(
            Job(company="Draft AI", role="Engineer")
        )
        submitted = ApplicationRecord.from_job(
            Job(company="Submitted AI", role="Engineer")
        )
        submitted.application_status = "SUBMITTED"
        self.tracker.save(draft)
        self.tracker.save(submitted)

        deleted = self.tracker.delete_all(include_submitted=False)

        self.assertEqual(deleted, [draft.job_id])
        self.assertIsNone(self.tracker.get(draft.job_id))
        self.assertIsNotNone(self.tracker.get(submitted.job_id))

    def test_foreign_key_checks_are_enabled_and_valid(self):
        self.tracker.initialize()
        with closing(self.tracker._connect()) as connection:
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_remember_retrieve_edit_and_delete_approved_answer(self):
        profile = {"personal": {"email": "candidate@example.com"}, "projects": []}
        remembered = self.tracker.remember_answer(
            question="Describe a technical project you built",
            answer="I built an API with Python and FastAPI.",
            context='{"company":"Example AI","role":"Engineer"}',
            company="Example AI",
            role="Engineer",
            candidate_profile=profile,
        )

        matches = self.tracker.find_remembered_answers(
            "Describe a technical project that you created",
            profile,
        )
        self.assertEqual([item.memory_id for item in matches], [remembered.memory_id])
        self.assertFalse(matches[0].profile_changed)
        changed_profile_matches = self.tracker.find_remembered_answers(
            "Describe a technical project you built",
            {"personal": {"email": "new@example.com"}, "projects": ["New"]},
        )
        self.assertTrue(changed_profile_matches[0].profile_changed)

        updated = self.tracker.update_remembered_answer(
            remembered.memory_id,
            question="Describe a project you built",
            answer="I built and tested a FastAPI service.",
            context="Updated context",
        )
        self.assertEqual(updated.answer, "I built and tested a FastAPI service.")
        self.assertTrue(self.tracker.delete_remembered_answer(remembered.memory_id))
        self.assertEqual(self.tracker.list_remembered_answers(), [])

    def test_answer_memory_can_be_disabled_and_rejects_personal_fields(self):
        profile = {"personal": {"full_name": "Candidate"}}
        remembered = self.tracker.remember_answer(
            question="Why are you interested in this role?",
            answer="The role matches my AI engineering interests.",
            context="Role context",
            company="Example AI",
            role="Engineer",
            candidate_profile=profile,
        )
        self.tracker.set_answer_memory_enabled(False)

        self.assertFalse(self.tracker.answer_memory_enabled())
        self.assertEqual(
            self.tracker.find_remembered_answers(
                "Why are you interested in this role?", profile
            ),
            [],
        )
        with self.assertRaisesRegex(ValueError, "Personal"):
            self.tracker.remember_answer(
                question="What is your email?",
                answer="candidate@example.com",
                context="Contact",
                company=None,
                role=None,
                candidate_profile=profile,
            )
        self.assertIsNotNone(self.tracker.get_remembered_answer(remembered.memory_id))

    def test_assistant_conversations_are_isolated_persistent_and_editable(self):
        first = ApplicationRecord.from_job(Job(company="First", role="Engineer"))
        second = ApplicationRecord.from_job(Job(company="Second", role="Engineer"))
        self.tracker.save(first)
        self.tracker.save(second)
        first_user = self.tracker.append_conversation_message(
            first.job_id,
            role="user",
            question="Why this role?",
            content="Why this role?",
        )
        assistant = self.tracker.append_conversation_message(
            first.job_id,
            role="assistant",
            question="Why this role?",
            content="Initial answer",
        )
        self.tracker.append_conversation_message(
            second.job_id,
            role="assistant",
            question="Describe a project",
            content="Second application answer",
        )

        recovered = ApplicationTracker(self.database)
        self.assertEqual(
            [message.message_id for message in recovered.list_conversation(first.job_id)],
            [first_user.message_id, assistant.message_id],
        )
        self.assertEqual(
            recovered.update_conversation_message(
                assistant.message_id, content="Edited answer"
            ).content,
            "Edited answer",
        )
        self.assertEqual(
            recovered.list_conversation(second.job_id)[0].content,
            "Second application answer",
        )

        self.tracker.delete_unsent(first.job_id)
        self.assertEqual(recovered.list_conversation(first.job_id), [])
        self.assertEqual(len(recovered.list_conversation(second.job_id)), 1)

    def test_reset_and_draft_clear_remove_unsent_assistant_conversations(self):
        reset_record = ApplicationRecord.from_job(
            Job(company="Reset", role="Engineer")
        )
        submitted = ApplicationRecord.from_job(
            Job(company="Submitted", role="Engineer")
        )
        submitted.application_status = "SUBMITTED"
        self.tracker.save(reset_record)
        self.tracker.save(submitted)
        self.tracker.append_conversation_message(
            reset_record.job_id,
            role="assistant",
            question="Why?",
            content="Generated answer",
        )
        self.tracker.append_conversation_message(
            submitted.job_id,
            role="assistant",
            question="Why?",
            content="Submitted answer",
        )

        self.tracker.reset_generated_metadata([reset_record.job_id, submitted.job_id])

        self.assertEqual(self.tracker.list_conversation(reset_record.job_id), [])
        self.assertEqual(len(self.tracker.list_conversation(submitted.job_id)), 1)

        self.tracker.append_conversation_message(
            reset_record.job_id,
            role="assistant",
            question="Another question",
            content="Another answer",
        )
        self.assertEqual(
            self.tracker.clear_drafts([reset_record.job_id]), [reset_record.job_id]
        )
        self.assertEqual(self.tracker.list_conversation(reset_record.job_id), [])


if __name__ == "__main__":
    unittest.main()
