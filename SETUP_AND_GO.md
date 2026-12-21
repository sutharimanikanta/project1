# Setup and Go

## What this application does

This is a local Streamlit application for preparing human-reviewed job
applications. It can:

- Parse and evaluate pasted job descriptions
- Prepare application emails and Google Forms answers
- Generate role-specific drafts with Groq
- Let you add reusable personal insights and redraft answers
- Track applications and resume work using a local SQLite database
- Use light and dark themes

The app never sends email or clicks a Google Forms final Submit button. You
review and submit applications yourself.

## 1. Prerequisites

Install:

1. **Python 3.10 or newer**
2. **Google Chrome or Microsoft Edge** for Google Forms that require sign-in
3. A **Groq API key** from <https://console.groq.com/keys>

Check Python:

```powershell
python --version
```

## 2. Download and open the project

Download or clone the project, then open a terminal in the project directory
(the directory containing `main.py`).

## 3. Create a virtual environment

### Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks activation, run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\.venv\Scripts\Activate.ps1
```

### macOS/Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
```

## 4. Install dependencies

```powershell
pip install -r requirements.txt
playwright install chromium
```

If Playwright reports an operating-system dependency error on Linux, follow the
message it prints or run `playwright install-deps chromium`.

## 5. Create your private configuration

### API and browser settings

Copy `.env.example` to `.env`.

Windows:

```powershell
Copy-Item .env.example .env
```

macOS/Linux:

```bash
cp .env.example .env
```

Open `.env` and replace `gsk_your_groq_api_key_here` with your own Groq key.
Keep the browser settings at their defaults unless your setup needs another
browser.

### Candidate profile

Copy `profile.example.py` to `profile.py` if it does not already exist.

Windows:

```powershell
Copy-Item profile.example.py profile.py
```

macOS/Linux:

```bash
cp profile.example.py profile.py
```

Open `profile.py` and replace the dummy values with your own verified:

- Contact details
- Education
- Current role
- Skills and interests
- Projects and outcomes
- Preferred job types and interview dates

Do not invent experience or achievements. Remove fields you do not want the
application to use, and keep `profile.py` private.

If your download already contains a configured `profile.py`, do not copy the
example over it unless you intend to replace your local candidate profile.

## 6. Start the application

```powershell
streamlit run main.py
```

Streamlit prints a local URL, usually `http://localhost:8501`. Open it in your
browser.

## 7. Basic use

1. Paste one or more job descriptions into **Job intake**.
2. Click **Parse and evaluate batch**.
3. Review decisions in **Job evaluation**.
4. Select a job in **Application preparation**.
5. Choose the email or Google Forms route when prompted.
6. Review every generated draft.
7. Optionally add or select **My Insights**, then click **Redraft Answer**.
8. Accept or discard the proposed redraft.
9. Save reviewed answers before using autofill or copying an email.

For Google Forms, explicitly authorize autofill. Complete sign-in, MFA, final
review, and submission manually.

## 8. Local data

The app creates `job_applications.sqlite3` in the project directory by
default. It stores application records, drafts, reusable insights, remembered
answers, and the selected theme. Change `JOB_APPLICATION_DB` in `.env` to use
another local path.

Your `.env`, `profile.py`, SQLite database, and browser profile are intended to
remain private and are excluded by `.gitignore`.

## Troubleshooting

- **Groq key error:** confirm `.env` exists and `GROQ_API_KEY` contains your
  own valid key.
- **Profile import error:** confirm `profile.py` exists and was copied from
  `profile.example.py`.
- **Google sign-in problem:** set `JOB_BROWSER_CHANNEL=chrome` or
  `JOB_BROWSER_CHANNEL=msedge`, restart Streamlit, and install that browser.
- **Browser executable not found:** set `JOB_BROWSER_EXECUTABLE` in `.env` to
  the full browser executable path.
- **Dependency problem:** activate `.venv` before running `pip` and Streamlit.

## Run tests (optional)

```powershell
python -m unittest discover -s tests -v
```

Tests use temporary databases and mocked external services.
