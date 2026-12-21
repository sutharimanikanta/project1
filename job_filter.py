
import re

GRADUATION_YEAR = 2026

UNWANTED_KEYWORDS = [
    "video editor",
    "video editing",
    "graphic designer",
    "content writer",
    "social media manager",
    "telecaller",
    "sales executive",
    "digital marketing",
    "human resources intern",
]


def check_job(job):

    rejection_reasons = []

    role = (job.role or "").lower()

    # 1. Reject explicitly unwanted roles
    if any(keyword in role for keyword in UNWANTED_KEYWORDS):
        rejection_reasons.append("Unwanted job role")

    # 2. Reject only clearly ineligible batches
    if job.batch:

        years = [
            int(year)
            for year in re.findall(r"\b20\d{2}\b", job.batch)
        ]

        if years and max(years) < GRADUATION_YEAR:
            rejection_reasons.append(
                "Graduation batch not eligible"
            )

    return {
        "passed": len(rejection_reasons) == 0,
        "reasons": rejection_reasons
    }


def filter_jobs(job_batch):

    passed_jobs = []
    rejected_jobs = []

    for job in job_batch.jobs:

        result = check_job(job)

        if result["passed"]:
            passed_jobs.append(job)
        else:
            rejected_jobs.append({
                "job": job,
                "reasons": result["reasons"]
            })

    return passed_jobs, rejected_jobs
