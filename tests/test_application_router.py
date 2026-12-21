import unittest
from unittest.mock import Mock

from application_router import ApplicationRouter, validate_google_form_url
from decision_schema import JobDecision
from email_schema import EmailDraft
from form_schema import DraftAnswer, DraftBatch, FormPage, FormQuestion
from schemas import ApplicationType, Job


def _job(**overrides):
    values = {
        "company": "Example AI",
        "role": "Engineer",
        "application_type": ApplicationType.EMAIL,
        "application_email": ["jobs@example.com"],
    }
    values.update(overrides)
    return Job(**values)


def _decision(decision="APPLY"):
    return JobDecision(
        company="Example AI",
        role="Engineer",
        decision=decision,
        match_score=85,
        eligibility_status="ELIGIBLE",
    )


class ApplicationRouterTests(unittest.TestCase):
    def test_email_route_reuses_email_workflow(self):
        draft = EmailDraft(
            recipient="jobs@example.com",
            subject="Application",
            body="Hello",
            reasoning="Relevant",
        )
        email_workflow = Mock(return_value=draft)
        router = ApplicationRouter(email_workflow=email_workflow)
        job = _job()
        decision = _decision()

        routed = router.route(job, decision)

        self.assertEqual(routed.route, "EMAIL")
        self.assertIs(routed.job, job)
        self.assertIs(routed.decision, decision)
        self.assertIs(routed.email_draft, draft)
        email_workflow.assert_called_once_with(
            job, application_email="jobs@example.com"
        )

    def test_invalid_email_is_sent_to_manual_review(self):
        email_workflow = Mock()
        routed = ApplicationRouter(email_workflow=email_workflow).route(
            _job(application_email=["not-an-email"]), _decision()
        )

        self.assertEqual(routed.route, "MANUAL_REVIEW")
        email_workflow.assert_not_called()

    def test_form_route_rejects_arbitrary_application_url(self):
        form_extractor = Mock()
        routed = ApplicationRouter(
            form_extraction_workflow=form_extractor
        ).route(
            _job(
                application_type=ApplicationType.FORM,
                application_email=[],
                application_urls=["https://example.com/apply"],
            ),
            _decision(),
        )

        self.assertEqual(routed.route, "MANUAL_REVIEW")
        form_extractor.assert_not_called()

    def test_form_route_extracts_and_generates_answers(self):
        question = FormQuestion(
            question_id="entry.1",
            question="Why this role?",
            field_type="LONG_TEXT",
        )
        page = FormPage(
            page_number=1,
            questions=[question],
            form_url="https://docs.google.com/forms/d/e/form-id/viewform",
        )
        answers = DraftBatch(
            answers=[
                DraftAnswer(
                    question_id="entry.1",
                    question="Why this role?",
                    answer="Relevant experience",
                    reasoning="Matches the role",
                )
            ]
        )
        extractor = Mock(return_value=page)
        generator = Mock(return_value=answers)
        job = _job(
            application_type=ApplicationType.FORM,
            application_email=[],
            application_urls=[page.form_url],
        )

        routed = ApplicationRouter(
            form_extraction_workflow=extractor,
            answer_generation_workflow=generator,
        ).route(job, _decision())

        self.assertEqual(routed.route, "GOOGLE_FORM")
        self.assertIs(routed.form_page, page)
        self.assertIs(routed.form_drafts, answers)
        generator.assert_called_once_with(page, job.model_dump(mode="json"))

    def test_both_route_waits_for_user_selection(self):
        email_workflow = Mock()
        form_extractor = Mock()
        routed = ApplicationRouter(
            email_workflow=email_workflow,
            form_extraction_workflow=form_extractor,
        ).route(
            _job(
                application_type=ApplicationType.BOTH,
                application_urls=[
                    "https://docs.google.com/forms/d/e/form-id/viewform"
                ],
            ),
            _decision(),
        )

        self.assertEqual(routed.route, "BOTH")
        self.assertEqual(routed.available_workflows, ("EMAIL", "GOOGLE_FORM"))
        email_workflow.assert_not_called()
        form_extractor.assert_not_called()

    def test_unknown_parser_type_routes_from_valid_google_form(self):
        routed = ApplicationRouter().categorize(
            _job(
                application_type=ApplicationType.UNKNOWN,
                application_email=[],
                application_urls=[
                    "https://www.google.com/about/careers/applications/jobs/"
                    "results/111448128854336198-data-engineer",
                    "https://docs.google.com/forms/d/e/form-id/viewform",
                ],
            ),
            _decision(),
        )

        self.assertEqual(routed.job.application_type, ApplicationType.UNKNOWN)
        self.assertEqual(routed.effective_application_type, "GOOGLE_FORM")
        self.assertEqual(routed.route, "GOOGLE_FORM")
        self.assertNotIn("Application type is unknown.", routed.messages)

    def test_unknown_parser_type_routes_from_valid_email(self):
        routed = ApplicationRouter().categorize(
            _job(
                application_type=ApplicationType.UNKNOWN,
                application_email=["jobs@example.com"],
                application_urls=[],
            ),
            _decision(),
        )

        self.assertEqual(routed.effective_application_type, "EMAIL")
        self.assertEqual(routed.route, "EMAIL")

    def test_valid_email_and_form_route_as_both_when_parser_is_unknown(self):
        routed = ApplicationRouter().categorize(
            _job(
                application_type=ApplicationType.UNKNOWN,
                application_email=["jobs@example.com"],
                application_urls=[
                    "https://docs.google.com/forms/d/e/form-id/viewform"
                ],
            ),
            _decision(),
        )

        self.assertEqual(routed.effective_application_type, "BOTH")
        self.assertEqual(routed.route, "BOTH")

    def test_no_valid_method_routes_to_manual_review(self):
        routed = ApplicationRouter().categorize(
            _job(
                application_type=ApplicationType.FORM,
                application_email=["invalid"],
                application_urls=["https://example.com/apply"],
            ),
            _decision(),
        )

        self.assertEqual(routed.effective_application_type, "MANUAL_REVIEW")
        self.assertEqual(routed.route, "MANUAL_REVIEW")

    def test_workflow_error_does_not_escape_router(self):
        routed = ApplicationRouter(
            email_workflow=Mock(side_effect=RuntimeError("provider unavailable"))
        ).route(_job(), _decision())

        self.assertEqual(routed.route, "MANUAL_REVIEW")
        self.assertTrue(any("provider unavailable" in error for error in routed.errors))

    def test_non_apply_decision_is_not_routed(self):
        workflow = Mock()
        routed = ApplicationRouter(email_workflow=workflow).route(
            _job(), _decision("REVIEW")
        )

        self.assertEqual(routed.route, "MANUAL_REVIEW")
        workflow.assert_not_called()

    def test_google_form_url_validation_is_host_specific(self):
        self.assertIsNotNone(
            validate_google_form_url(
                "https://docs.google.com/forms/d/e/form-id/viewform"
            )
        )
        self.assertIsNotNone(
            validate_google_form_url("https://forms.gle/shortCode")
        )
        self.assertIsNone(
            validate_google_form_url("https://evil.example/forms/d/form-id")
        )


if __name__ == "__main__":
    unittest.main()
