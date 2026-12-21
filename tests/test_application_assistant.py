import json
import unittest
from types import SimpleNamespace

from application_assistant import generate_application_answer


class ApplicationAssistantTests(unittest.TestCase):
    def test_generation_receives_profile_job_memory_and_conversation_context(self):
        captured = {}
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps({"answer": "A tailored verified answer."})
                    )
                )
            ]
        )

        def create(**kwargs):
            captured.update(kwargs)
            return response

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )
        profile = {
            "projects": [{"name": "Verified Project"}],
            "current_status": {"company": "Current Company"},
        }
        memory = [
            {
                "question": "Why this role?",
                "answer": "Approved wording.",
                "profile_changed": False,
            }
        ]
        history = [
            {"role": "assistant", "content": "Previous application answer."}
        ]

        result = generate_application_answer(
            question="Why this role?",
            instruction="Shorten the answer.",
            candidate_profile=profile,
            job={"company": "Target Company", "role": "Engineer"},
            conversation_history=history,
            remembered_answers=memory,
            existing_answer="I built an API.",
            additional_insights="I used FastAPI for it.",
            groq_client=client,
        )

        payload = json.loads(captured["messages"][1]["content"])
        self.assertEqual(result, "A tailored verified answer.")
        self.assertEqual(payload["candidate_profile"], profile)
        self.assertEqual(payload["verified_projects"], profile["projects"])
        self.assertEqual(
            payload["current_job"],
            {"company": "Target Company", "role": "Engineer"},
        )
        self.assertEqual(payload["approved_answer_memory"], memory)
        self.assertEqual(payload["conversation_history"], history)
        self.assertEqual(payload["existing_answer"], "I built an API.")
        self.assertEqual(
            payload["additional_insights"], "I used FastAPI for it."
        )
        self.assertIn("Never invent", captured["messages"][0]["content"])

    def test_empty_question_is_rejected_before_llm_call(self):
        with self.assertRaisesRegex(ValueError, "Enter an application question"):
            generate_application_answer(
                question=" ",
                instruction="",
                candidate_profile={},
                job={},
                groq_client=SimpleNamespace(),
            )


if __name__ == "__main__":
    unittest.main()
