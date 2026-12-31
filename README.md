# AI Job Application Assistant

Python, Streamlit, Groq, Playwright, Pydantic, and SQLite application for
evaluating job posts and preparing human-reviewed job application materials.

## Safety behavior

- The application never sends an email.
- The application never clicks a final Google Forms Submit button.
- Autofill runs only after the user reviews the answers and explicitly authorizes
  filling.
- An application is recorded as submitted only after the user confirms it was
  submitted manually outside the automation.
- API keys remain in `.env`; database records do not contain credentials.

## Architecture

```text
Streamlit dashboard (main.py)
        |
WorkflowOrchestrator
        |
Parser -> Prefilter -> Decision Agent -> Application Router -> User Approval
                                                     |
                                     Email or Google Form preparation
                                                     |
                                              SQLite tracker
```

Core files:

- `workflow_orchestrator.py`: batch coordination, idempotency, per-job failure
  isolation, approval, preparation, and resume operations.
- `application_tracker.py`: Pydantic workflow state, deterministic duplicate
  identity, SQLite persistence, status updates, and recovery.
- `application_router.py`: application target validation and EMAIL /
  GOOGLE_FORM / BOTH / MANUAL_REVIEW categorization.
- `main.py`: consolidated intake, evaluation, preparation, and tracking
  dashboard.
- `groq_client.py`: lazy Groq client creation and shared model configuration.
- `form_extractor.py`: existing Google Forms extraction and human-controlled
  autofill implementation.
- `email_generator.py` and `answer_generator.py`: structured Groq-generated
  drafts.

`email_app.py` and `form_app.py` remain as legacy standalone interfaces. The
supported end-to-end entry point is `main.py`.

## Setup

1. Create and activate a virtual environment:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. Install dependencies and the Playwright browser:

   ```powershell
   pip install -r requirements.txt
   playwright install chromium
   ```

   For forms requiring Google sign-in, install normal Google Chrome or Microsoft
   Edge. The app uses a separate Playwright profile and does not open or modify
   your everyday browser profile. `JOB_BROWSER_CHANNEL` defaults to `chromium`,
   matching the original form assistant behavior and reusing its existing
   Playwright profile. Set it to `chrome` or `msedge` only when a form requires
   the branded browser. `JOB_BROWSER_EXECUTABLE` can specify a non-standard
   browser installation. A kept-open browser is owned by one dedicated
   Playwright thread so Streamlit reruns can safely finish sign-in or close it.
   Manual sign-in and MFA are allowed for up to five minutes.

3. Create `.env` from `.env.example` and set `GROQ_API_KEY`.

4. Run the dashboard:

   ```powershell
   streamlit run main.py
   ```

The SQLite database is created automatically. Set `JOB_APPLICATION_DB` to use a
different database location.

## Workflow

1. Paste one or more job posts in **Job intake**.
2. Review scores, decisions, reasons, and filter outcomes in **Job evaluation**.
3. Select a job in **Application preparation**.
4. For BOTH applications, choose EMAIL or GOOGLE_FORM.
5. Review and edit generated material. For each generated application answer, add
   optional question-specific insights and use **Redraft Answer** to request a
   revised version. The original and redrafted answers remain side by side until
   you explicitly accept or discard the revision.
6. For forms, explicitly authorize autofill; the browser remains open at the
   final manual review point.
7. Confirm outside submission only after the action has actually been
   completed.
8. Use **Tracking** to inspect, update, or resume persisted applications.

## Tests

Tests use temporary SQLite databases and mocked Groq/Playwright dependencies.
They do not send email or submit real forms.

```powershell
python -m unittest discover -s tests -v
```

## State and recovery

The database stores the job, decision, route, preparation artifacts, status,
errors, and timestamps. Stable job fingerprints detect duplicate posts.
`st.session_state` contains only dashboard selections and widget state;
restarting Streamlit therefore does not repeat completed expensive generation
and previously processed applications remain available under **Tracking**.

## Technical Project Knowledge

### Q1. Architecture & Workflow

The canonical Job Parser is a Streamlit application centered on `main.py`,
`WorkflowOrchestrator`, `ApplicationTracker`, `ApplicationRouter` and Pydantic
state models. It accepts pasted job posts, extracts structured jobs, filters
and evaluates them, assigns an application route, and prepares email or Google
Form workflows for human review.

The flow is: `main.py` creates the tracker/orchestrator; `parser.py` separates
postings and calls Groq; `job_filter.py` filters posts; `decision_agent.py`
evaluates against the candidate profile; `application_router.py` categorizes
EMAIL, GOOGLE_FORM, BOTH or MANUAL_REVIEW; `application_tracker.py` persists
state in SQLite; form/email modules produce reviewable artifacts.

### Q2. Technical Decisions

Streamlit provides the consolidated dashboard. Pydantic validates extracted
jobs, decisions, form drafts, email drafts and application state. SQLite
supports persistent tracking and recovery without a separate database service.

Groq handles extraction, decision and answer generation, while tests mock
external dependencies. Playwright is guarded local automation, not unattended
submission. Separate browser profiles and explicit sign-in/MFA handling avoid
copying personal browser data.

Compared with the original demo copy, this canonical version has stronger
Playwright/browser handling, candidate positioning, answer redrafting and
tracking/recovery behavior.

### Q3. Core Implementation & Engineering

`ApplicationTracker.initialize()` creates applications, remembered answers,
settings and conversation tables with foreign-key and WAL behavior.
Deterministic fingerprints detect duplicate posts.

`WorkflowOrchestrator.process_text()` parses and processes a batch,
`process_batch()` isolates per-job failures, `_process_job()` applies filtering,
AI decisions and routing, and `approve_and_prepare()` prepares approved workflows.
`select_for_preparation()` prevents rejected or filtered jobs from progressing.

`parser.py` identifies posting boundaries, chunks large text and validates
LLM JSON. `decision_agent.py` uses a zero-temperature structured request.
`form_extractor.py` extracts Google Form questions and validates required
answers.

### Q4. Challenges & Debugging

The code handles extraction failures, structured-output failures, duplicate
jobs, routing ambiguity and per-job evaluation errors. Form processing validates
missing answers and browser authentication state.

Limitations include:

- Live Groq output, browser compatibility and Google sign-in flows are not
  verified by test execution.
- Browser automation depends on installed browser executables.
- CAPTCHA and account/MFA conditions require manual intervention.
- No benchmark exists for parsing or candidate-decision accuracy.

### Q5. Evaluation & Improvements

Tests cover parsing, form extraction, routing/tracking, answer and workflow
behavior using temporary databases and mocked dependencies. They do not send
email or submit real forms. Pass/fail results were not executed in this update.

Potential improvements include:

- Add labeled parsing and decision benchmarks.
- Add Playwright tests against mock forms.
- Add provider latency and JSON-failure metrics.
- Expand recovery and concurrent-session tests.
- Add answer-quality evaluation against accepted/redrafted choices.
