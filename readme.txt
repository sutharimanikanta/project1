job-parser/
│
├── main.py
├── schemas.py
├── parser.py
├── requirements.txt
└── .env
Q)does this support greenhouse links
he parser did not classify the Greenhouse link as a supported form, so it produced application_type = UNKNOWN.

ApplicationRouter._classify_route() immediately routes UNKNOWN applications to MANUAL_REVIEW.
Q) does it support microsoft links
currently not yet