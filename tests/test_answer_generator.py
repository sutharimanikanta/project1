import json
import unittest
from types import SimpleNamespace

from answer_generator import generate_answers
from form_schema import FormPage, FormQuestion


class AnswerGeneratorTests(unittest.TestCase):
    @staticmethod
    def _client(payload):
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=json.dumps(payload))
                )
            ]
        )
        return SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kwargs: response
                )
            )
        )

    def test_approved_memory_is_supplied_as_adaptation_context(self):
        page = FormPage(
            page_number=1,
            questions=[
                FormQuestion(
                    question_id="entry.1",
                    question="Describe a project you built",
                    field_type="LONG_TEXT",
                )
            ],
        )
        payload = {
            "answers": [
                {
                    "question_id": "entry.1",
                    "question": "Describe a project you built",
                    "answer": "I built a FastAPI service.",
                    "reasoning": "Relevant approved experience.",
                    "needs_user_input": False,
                }
            ]
        }
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=json.dumps(payload))
                )
            ]
        )
        captured = {}

        def create(**kwargs):
            captured.update(kwargs)
            return response

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )
        memory = [
            {
                "question": "Describe a technical project",
                "answer": "Built an API.",
                "profile_changed": False,
                "similarity": 0.8,
            }
        ]
        redraft_contexts = {
            "entry.1": {
                "existing_answer": "I worked on an API.",
                "additional_insights": (
                    "Add that I used FastAPI and reduced response time by 20%."
                ),
            }
        }

        result = generate_answers(
            page,
            {"company": "Example AI", "role": "Engineer"},
            groq_client=client,
            remembered_answers=memory,
            redraft_contexts=redraft_contexts,
        )

        request = json.loads(captured["messages"][1]["content"])
        self.assertEqual(request["approved_answer_memory"], memory)
        self.assertEqual(request["redraft_contexts"], redraft_contexts)
        self.assertIn(
            "Never invent achievements", captured["messages"][0]["content"]
        )
        self.assertEqual(result.answers[0].answer, "I built a FastAPI service.")

    def test_incorrect_ids_are_recovered_from_question_text(self):
        page = FormPage(
            page_number=1,
            questions=[
                FormQuestion(
                    question_id="entry.10",
                    question="Why this role?",
                    field_type="LONG_TEXT",
                ),
                FormQuestion(
                    question_id="entry.20",
                    question="Describe a project",
                    field_type="LONG_TEXT",
                ),
            ],
        )
        payload = {
            "answers": [
                {
                    "question_id": "q_2",
                    "question": "Describe a project",
                    "answer": "Project answer",
                    "reasoning": "Relevant project",
                    "needs_user_input": False,
                },
                {
                    "question_id": "q_1",
                    "question": "Why this role?",
                    "answer": "Role answer",
                    "reasoning": "Relevant role",
                    "needs_user_input": False,
                },
            ]
        }

        result = generate_answers(
            page, {}, groq_client=self._client(payload)
        )

        self.assertEqual(
            [answer.question_id for answer in result.answers],
            ["entry.10", "entry.20"],
        )
        self.assertEqual(
            [answer.answer for answer in result.answers],
            ["Role answer", "Project answer"],
        )

    def test_answer_count_mismatch_is_still_rejected(self):
        page = FormPage(
            page_number=1,
            questions=[
                FormQuestion(
                    question_id="entry.1",
                    question="Why this role?",
                    field_type="LONG_TEXT",
                )
            ],
        )

        with self.assertRaisesRegex(ValueError, "Answer count"):
            generate_answers(
                page, {}, groq_client=self._client({"answers": []})
            )


if __name__ == "__main__":
    unittest.main()
