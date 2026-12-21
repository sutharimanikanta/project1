import json
import unittest
from collections import Counter
from types import SimpleNamespace

from parser import parse_jobs
from schemas import ApplicationType, EffectiveApplicationType


class ParserApplicationClassificationTests(unittest.TestCase):
    def test_google_careers_jd_is_excluded_from_application_urls(self):
        careers_url = (
            "https://www.google.com/about/careers/applications/jobs/"
            "results/111448128854336198-data-engineer"
        )
        form_url = (
            "https://docs.google.com/forms/d/e/"
            "1FAIpQLSfHDlxSB3-mB3oOyFNAqP2UlPSQFLU2uPtK4_yhLzs-Tm0wpg/"
            "viewform"
        )
        raw_text = f"""company - Google
Role - AI/ML & Data Engineer
JD:
{careers_url}

Apply Link -
{form_url}
"""
        payload = {
            "jobs": [
                {
                    "company": "Google",
                    "role": "AI/ML & Data Engineer",
                    "application_type": "UNKNOWN",
                    "application_urls": [careers_url, form_url],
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
        groq_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_: response,
                )
            )
        )

        job = parse_jobs(raw_text, groq_client=groq_client).jobs[0]

        self.assertEqual(job.application_type, ApplicationType.UNKNOWN)
        self.assertEqual(
            job.effective_application_type,
            EffectiveApplicationType.GOOGLE_FORM,
        )
        self.assertEqual(job.application_urls, [form_url])

    def test_large_multi_post_intake_is_parsed_in_chunks_and_merged(self):
        posts = []
        expected_companies = []
        for index in range(4):
            company = f"Chunk Company {index}"
            expected_companies.append(company)
            posts.append(
                f"Company - {company}\n"
                f"Role - Engineer {index}\n"
                f"{('Verified job details. ' * 230)}\n"
                f"Apply Link - https://example.com/apply/{index}\n"
            )
        calls = []

        def create(**kwargs):
            calls.append(kwargs)
            text = kwargs["messages"][1]["content"]
            companies = [
                company
                for company in expected_companies
                if f"Company - {company}" in text
            ]
            payload = {
                "jobs": [
                    {
                        "company": company,
                        "role": "Engineer",
                        "application_type": "FORM",
                        "application_urls": [
                            (
                                "https://example.com/apply/"
                                + expected_companies.index(company).__str__()
                            )
                        ],
                    }
                    for company in companies
                ]
            }
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=json.dumps(payload))
                    )
                ]
            )

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )

        jobs = parse_jobs("\n\n".join(posts), groq_client=client).jobs

        self.assertEqual(len(calls), 1)
        self.assertEqual(
            [job.company for job in jobs],
            expected_companies,
        )

    def test_structured_output_failure_retries_smaller_chunks(self):
        calls = 0
        text = ("Detailed posting text.\n\n" * 300) + "Apply: https://example.com"

        class StructuredOutputError(Exception):
            status_code = 400

        def create(**_):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise StructuredOutputError(
                    "json_validate_failed: failed to validate JSON failed_generation"
                )
            payload = {
                "jobs": [
                    {
                        "company": "Adaptive",
                        "role": "Engineer",
                        "application_type": "UNKNOWN",
                    }
                ]
            }
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=json.dumps(payload))
                    )
                ]
            )

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )

        jobs = parse_jobs(text, groq_client=client).jobs

        self.assertEqual(len(jobs), 1)
        self.assertEqual(calls, 4)

    def test_extracts_batches_of_five_ten_fifteen_and_twenty_posts(self):
        for total in (5, 10, 15, 20):
            with self.subTest(total=total):
                posts = [
                    (
                        f"Company - Company {index}\n"
                        f"Role - Engineer {index}\n"
                        f"Apply Link - https://example.com/{index}"
                    )
                    for index in range(total)
                ]
                calls = []

                def create(**kwargs):
                    text = kwargs["messages"][1]["content"]
                    calls.append(text)
                    jobs = []
                    for index in range(total):
                        if f"Company - Company {index}\n" in text:
                            jobs.append(
                                {
                                    "company": f"Company {index}",
                                    "role": f"Engineer {index}",
                                    "application_type": "FORM",
                                    "application_urls": [
                                        f"https://example.com/{index}"
                                    ],
                                }
                            )
                    return SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                message=SimpleNamespace(
                                    content=json.dumps({"jobs": jobs})
                                )
                            )
                        ]
                    )

                client = SimpleNamespace(
                    chat=SimpleNamespace(
                        completions=SimpleNamespace(create=create)
                    )
                )

                batch = parse_jobs("\n\n".join(posts), groq_client=client)

                self.assertEqual(len(batch.jobs), total)
                self.assertEqual(batch.identified_job_count, total)
                self.assertEqual(batch.extracted_job_count, total)
                self.assertEqual(batch.failed_job_count, 0)
                self.assertEqual(
                    len(calls), (total + 3) // 4
                )

    def test_role_led_posts_are_identified_independently(self):
        raw = "\n\n".join(
            [
                (
                    f"Role - Gen AI Intern {index}\n"
                    f"Batch - 2026\n"
                    f"Location - Bengaluru\n"
                    f"Apply Here: https://example.com/role-{index}"
                )
                for index in range(6)
            ]
        )

        def create(**kwargs):
            text = kwargs["messages"][1]["content"]
            jobs = [
                {
                    "role": f"Gen AI Intern {index}",
                    "application_type": "FORM",
                    "application_urls": [
                        f"https://example.com/role-{index}"
                    ],
                }
                for index in range(6)
                if f"Role - Gen AI Intern {index}\n" in text
            ]
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=json.dumps({"jobs": jobs}))
                    )
                ]
            )

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )

        batch = parse_jobs(raw, groq_client=client)

        self.assertEqual(len(batch.jobs), 6)
        self.assertEqual(batch.identified_job_count, 6)

    def test_apply_link_boundaries_support_posts_without_standard_labels(self):
        raw = "\n\n".join(
            [
                (
                    f"{index}) Alpha Company {index} - Gen AI Intern\n"
                    f"2026 batch candidates\n"
                    f"Apply Link: https://example.com/numbered-{index}"
                )
                for index in range(5)
            ]
        )

        def create(**kwargs):
            text = kwargs["messages"][1]["content"]
            jobs = []
            for index in range(5):
                if f"https://example.com/numbered-{index}" in text:
                    jobs.append(
                        {
                            "company": f"Alpha Company {index}",
                            "role": "Gen AI Intern",
                            "application_urls": [
                                f"https://example.com/numbered-{index}"
                            ],
                        }
                    )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=json.dumps({"jobs": jobs}))
                    )
                ]
            )

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )

        batch = parse_jobs(raw, groq_client=client)

        self.assertEqual(batch.identified_job_count, 5)
        self.assertEqual(len(batch.jobs), 5)

    def test_incomplete_output_retries_posts_and_reports_unrecoverable_failure(self):
        raw = "\n\n".join(
            [
                f"Company - Recovery {index}\nRole - Engineer\nApply: https://x/{index}"
                for index in range(5)
            ]
        )
        payload_attempts: Counter[int] = Counter()

        def create(**kwargs):
            text = kwargs["messages"][1]["content"]
            present = [
                index
                for index in range(5)
                if f"Company - Recovery {index}" in text
            ]
            attempt_key = len(present)
            payload_attempts[attempt_key] += 1
            if attempt_key > 1:
                present = present[:1]
            if present == [3]:
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content='{"jobs":[{"company": 123}]} trailing'
                            )
                        )
                    ]
                )
            jobs = [
                {
                    "company": f"Recovery {index}",
                    "role": "Engineer",
                    "application_urls": [f"https://x/{index}"],
                }
                for index in present
            ]
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=json.dumps({"jobs": jobs}))
                    )
                ]
            )

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )

        batch = parse_jobs(raw, groq_client=client)

        self.assertEqual(batch.identified_job_count, 5)
        self.assertEqual(batch.extracted_job_count, 4)
        self.assertEqual(batch.failed_job_count, 1)
        self.assertTrue(batch.extraction_failures)
        self.assertTrue(payload_attempts[1] >= 4)

    def test_merges_malformed_json_and_validates_jobs_individually(self):
        raw = "\n\n".join(
            [
                "Company - Valid One\nRole - Engineer",
                "Company - Invalid\nRole - Analyst",
                "Company - Valid Two\nRole - Developer",
            ]
        )
        malformed = (
            '{"jobs":['
            '{"company":"Valid One","role":"Engineer"},'
            '{"company":123,"role":"Analyst"},'
            '{"company":"Valid Two","role":"Developer"}'
            "]"
        )
        def create(**kwargs):
            text = kwargs["messages"][1]["content"]
            if text.count("Company - ") > 1:
                content = malformed
            elif "Company - Valid One" in text:
                content = json.dumps(
                    {"jobs": [{"company": "Valid One", "role": "Engineer"}]}
                )
            elif "Company - Valid Two" in text:
                content = json.dumps(
                    {"jobs": [{"company": "Valid Two", "role": "Developer"}]}
                )
            else:
                content = '{"jobs":[{"company":123,"role":"Analyst"}]}'
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(message=SimpleNamespace(content=content))
                ]
            )

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=create
                )
            )
        )

        batch = parse_jobs(raw, groq_client=client)

        self.assertEqual(
            [job.company for job in batch.jobs],
            ["Valid One", "Valid Two"],
        )
        self.assertEqual(batch.failed_job_count, 1)
        self.assertTrue(any("Malformed JSON" in item for item in batch.extraction_failures))

    def test_duplicate_jobs_are_merged_and_counted(self):
        raw = "\n\n".join(
            [
                "Company - Duplicate AI\nRole - Engineer\nApply: https://x/apply",
                "Company - duplicate ai\nRole - engineer\nApply: https://x/apply",
                "Company - Other AI\nRole - Developer\nApply: https://x/other",
            ]
        )
        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kwargs: SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                message=SimpleNamespace(
                                    content=json.dumps(
                                        {
                                            "jobs": [
                                                {
                                                    "company": "Duplicate AI",
                                                    "role": "Engineer",
                                                    "application_urls": [
                                                        "https://x/apply"
                                                    ],
                                                },
                                                {
                                                    "company": "duplicate ai",
                                                    "role": "engineer",
                                                    "application_urls": [
                                                        "https://x/apply"
                                                    ],
                                                },
                                                {
                                                    "company": "Other AI",
                                                    "role": "Developer",
                                                    "application_urls": [
                                                        "https://x/other"
                                                    ],
                                                },
                                            ]
                                        }
                                    )
                                )
                            )
                        ]
                    )
                )
            )
        )

        batch = parse_jobs(raw, groq_client=client)

        self.assertEqual(len(batch.jobs), 2)
        self.assertEqual(batch.duplicate_job_count, 1)
        self.assertEqual(batch.failed_job_count, 0)


if __name__ == "__main__":
    unittest.main()
