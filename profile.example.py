"""
Local candidate-profile template.

Copy this file to profile.py and replace only the dummy values with your own
verified information. The application reads CANDIDATE_PROFILE from profile.py.
Keep profile.py private and do not commit it.
"""

CANDIDATE_PROFILE = {
    "personal": {
        "full_name": "Your Full Name",
        "email": "you@example.com",
        "phone": "+1 555 123 4567",
        "github": "https://github.com/your-username",
        "linkedin": "https://www.linkedin.com/in/your-profile",
        "resume_url": None,
    },
    "education": {
        "degree": "Your Degree",
        "branch": "Your Branch or Field",
        "graduation_year": 2027,
        "cgpa": 0.0,
    },
    "current_status": {
        "employment_status": "Your current employment status",
        "company": "Current or Most Recent Company",
        "role": "Current or Most Recent Role",
    },
    "skills": [
        "Python",
        "SQL",
        "Add your other verified skills",
    ],
    "interests": [
        "Your target domain",
        "Another target domain",
    ],
    "projects": [
        {
            "name": "Example Project",
            "description": (
                "Replace this with a factual description of a project you "
                "actually completed, including your work, technologies, and "
                "verified outcomes."
            ),
            "technologies": [
                "Python",
                "Technology 2",
            ],
        }
    ],
    "preferences": {
        "preferred_job_types": ["INTERNSHIP", "FULL_TIME"],
        "preferred_interview_dates": [],
    },
}
