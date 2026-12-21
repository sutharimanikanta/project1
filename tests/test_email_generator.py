import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from email_generator import generate_email
from schemas import Job


def _groq_response(payload: dict) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=json.dumps(payload)),
            )
        ]
    )


def _mock_client(payload: dict) -> Mock:
    client = Mock()
    client.chat.completions.create.return_value = _groq_response(payload)
    return client


def _mock_text_client(content: str) -> Mock:
    client = Mock()
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content),
            )
        ]
    )
    return client


BASE_DRAFT = {
    "recipient": "",
    "subject": "Application for AI Engineer",
    "body": (
        "Dear Hiring Team,\n\nI would like to apply for the AI Engineer role.\n\n"
        "Best regards,\n[Your Name]"
    ),
    "suggested_attachments": [],
    "missing_information": ["Candidate name"],
    "reasoning": "Uses the candidate's relevant AI and Python skills.",
}


class EmailGeneratorTests(unittest.TestCase):
    def test_clear_application_email_is_preserved(self):
        client = _mock_client({**BASE_DRAFT, "recipient": "jobs@example.com"})
        job = Job(
            company="Example AI",
            role="AI Engineer",
            application_email=["jobs@example.com"],
            required_skills=["Python", "Machine Learning"],
        )

        draft = generate_email(job, groq_client=client)

        self.assertEqual(draft.recipient, "jobs@example.com")
        self.assertNotIn(
            "response_format",
            client.chat.completions.create.call_args.kwargs,
        )
        self.assertIn("Example AI", json.loads(
            client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
        )["job_details"].values())

    def test_subject_line_instruction_is_sent_to_groq(self):
        client = _mock_client(
            {
                **BASE_DRAFT,
                "subject": "AI Engineer Application - Ref 42",
                "recipient": "careers@example.com",
            }
        )
        job = Job(
            company="Example AI",
            role="AI Engineer",
            application_email=["careers@example.com"],
            special_instructions=["Subject must be: AI Engineer Application - Ref 42"],
        )

        draft = generate_email(job, groq_client=client)

        user_message = json.loads(
            client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
        )
        self.assertEqual(draft.subject, "AI Engineer Application - Ref 42")
        self.assertIn(
            "Subject must be: AI Engineer Application - Ref 42",
            user_message["special_application_instructions"],
        )

    def test_missing_application_information_is_reported(self):
        client = _mock_client(BASE_DRAFT)
        job = Job(company="Example AI", role="Backend Intern")

        draft = generate_email(job, groq_client=client)

        self.assertEqual(draft.recipient, "")
        self.assertIn("Application email address", draft.missing_information)

    def test_resume_and_portfolio_are_preserved_as_suggested_attachments(self):
        client = _mock_client(
            {
                **BASE_DRAFT,
                "recipient": "talent@example.com",
                "suggested_attachments": ["Resume", "Portfolio"],
            }
        )
        job = Job(
            company="Example AI",
            role="Generative AI Intern",
            application_email=["talent@example.com"],
            special_instructions=["Attach your resume and portfolio."],
        )

        draft = generate_email(job, groq_client=client)

        self.assertEqual(draft.suggested_attachments, ["Resume", "Portfolio"])

    def test_markdown_fenced_json_is_accepted(self):
        client = _mock_text_client(f"```json\n{json.dumps(BASE_DRAFT)}\n```")
        job = Job(company="Example AI", role="AI Engineer")

        draft = generate_email(job, groq_client=client)

        self.assertEqual(draft.subject, BASE_DRAFT["subject"])

    def test_redraft_context_includes_existing_draft_and_insights(self):
        client = _mock_client(
            {
                **BASE_DRAFT,
                "body": (
                    BASE_DRAFT["body"]
                    + "\n\nI also built a FastAPI matching pipeline."
                ),
            }
        )
        job = Job(
            company="Example AI",
            role="AI Engineer",
            application_email=["jobs@example.com"],
        )
        existing_draft = {
            "subject": BASE_DRAFT["subject"],
            "body": BASE_DRAFT["body"],
        }
        insights = "I also built the candidate matching pipeline with FastAPI."

        generate_email(
            job,
            existing_draft=existing_draft,
            additional_insights=insights,
            groq_client=client,
        )

        payload = json.loads(
            client.chat.completions.create.call_args.kwargs["messages"][1][
                "content"
            ]
        )
        self.assertEqual(payload["redraft_context"]["existing_draft"], existing_draft)
        self.assertEqual(payload["existing_email_draft"], existing_draft)
        self.assertEqual(payload["candidate_supplied_insights"], insights)
        self.assertEqual(
            payload["redraft_context"]["additional_insights"], insights
        )

    def test_redraft_rejects_response_that_ignores_insights(self):
        client = _mock_client(BASE_DRAFT)
        job = Job(company="Example AI", role="AI Engineer")

        with self.assertRaisesRegex(ValueError, "did not apply"):
            generate_email(
                job,
                existing_draft={
                    "subject": BASE_DRAFT["subject"],
                    "body": BASE_DRAFT["body"],
                },
                additional_insights="I built a FastAPI matching pipeline.",
                groq_client=client,
            )


if __name__ == "__main__":
    unittest.main()
