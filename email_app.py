import base64

import streamlit as st
import streamlit.components.v1 as components
from groq import GroqError

from email_generator import generate_email
from parser import parse_jobs
from schemas import Job


def _clipboard_button(text: str, theme: str) -> None:
    encoded_text = base64.b64encode(text.encode("utf-8")).decode("ascii")
    button_color = "#2563eb" if theme == "light" else "#60a5fa"
    text_color = "#ffffff" if theme == "light" else "#07111f"
    components.html(
        f"""
        <button id="copy-email" style="
            background-color: {button_color};
            color: {text_color};
            border: 0;
            border-radius: 0.5rem;
            padding: 0.55rem 1rem;
            font-size: 0.95rem;
            cursor: pointer;
        ">Copy email to clipboard</button>
        <span id="copy-status" style="margin-left: 0.75rem; font-family: sans-serif;"></span>
        <script>
            const text = new TextDecoder().decode(
                Uint8Array.from(atob("{encoded_text}"), char => char.charCodeAt(0))
            );
            document.getElementById("copy-email").addEventListener("click", async () => {{
                const status = document.getElementById("copy-status");
                try {{
                    await navigator.clipboard.writeText(text);
                    status.textContent = "Copied";
                }} catch (error) {{
                    const textarea = document.createElement("textarea");
                    textarea.value = text;
                    document.body.appendChild(textarea);
                    textarea.select();
                    document.execCommand("copy");
                    textarea.remove();
                    status.textContent = "Copied";
                }}
            }});
        </script>
        """,
        height=55,
    )


def _job_from_manual_fields() -> Job:
    description = [
        line.strip()
        for line in st.session_state.get("manual_description", "").splitlines()
        if line.strip()
    ]
    required_skills = [
        skill.strip()
        for skill in st.session_state.get("manual_required_skills", "").split(",")
        if skill.strip()
    ]
    instructions = [
        line.strip()
        for line in st.session_state.get("manual_instructions", "").splitlines()
        if line.strip()
    ]
    return Job(
        company=st.session_state.get("manual_company") or None,
        role=st.session_state.get("manual_role") or None,
        location=st.session_state.get("manual_location") or None,
        job_description=description,
        required_skills=required_skills,
        special_instructions=instructions,
        application_email=(
            [st.session_state["manual_recipient"]]
            if st.session_state.get("manual_recipient", "").strip()
            else []
        ),
    )


st.set_page_config(page_title="AI Email Application Generator", page_icon="📧")
from application_tracker import ApplicationTracker
from theme_ui import apply_theme

selected_theme = apply_theme(ApplicationTracker())

st.title("📧 AI Email Application Generator")
st.info("Drafts only: this application does not send email or connect to Gmail.")

source = st.radio(
    "Job details source",
    ("Paste a job posting", "Enter details manually"),
    horizontal=True,
)

job: Job | None = None

if source == "Paste a job posting":
    raw_job_text = st.text_area(
        "Paste one or more job postings",
        height=180,
        placeholder="Paste the full job description and application instructions...",
    )

    if st.button("Parse job posting"):
        if not raw_job_text.strip():
            st.warning("Please paste a job posting first.")
        else:
            try:
                with st.spinner("Extracting job details..."):
                    parsed_batch = parse_jobs(raw_job_text)
                st.session_state["email_parsed_jobs"] = parsed_batch.model_dump(
                    mode="json"
                )["jobs"]
                st.success(f"Parsed {len(parsed_batch.jobs)} job(s).")
            except (ValueError, RuntimeError) as exc:
                st.error(f"Could not parse the job posting: {exc}")

    parsed_jobs = st.session_state.get("email_parsed_jobs", [])
    if parsed_jobs:
        selected_index = st.selectbox(
            "Choose job",
            range(len(parsed_jobs)),
            format_func=lambda index: (
                f"{parsed_jobs[index].get('company') or 'Unknown company'} — "
                f"{parsed_jobs[index].get('role') or 'Unknown role'}"
            ),
        )
        job = Job.model_validate(parsed_jobs[selected_index])
        with st.expander("Parsed job details"):
            st.json(job.model_dump(mode="json"))
else:
    col_company, col_role = st.columns(2)
    with col_company:
        st.text_input("Company name", key="manual_company")
    with col_role:
        st.text_input("Job role", key="manual_role")

    st.text_input("Application email", key="manual_recipient")
    st.text_input("Location (optional)", key="manual_location")
    st.text_area("Job description / responsibilities", height=150, key="manual_description")
    st.text_input(
        "Required skills (comma-separated)",
        key="manual_required_skills",
    )
    st.text_area(
        "Special application or subject-line instructions",
        height=100,
        key="manual_instructions",
    )
    job = _job_from_manual_fields()

parsed_recipient = (
    next(iter(job.application_email), "") if job and job.application_email else ""
)
recipient_override = st.text_input(
    "Application email override",
    value=parsed_recipient,
    help="Leave unchanged to use the email extracted from the posting.",
)

extra_instructions = st.text_area(
    "Additional instructions for this draft (optional)",
    height=90,
    placeholder="For example: Use the subject line 'Application - AI Engineer - Name'.",
)

if st.button("Generate email draft", type="primary"):
    if job is None:
        st.warning("Parse a job posting first.")
    else:
        try:
            with st.spinner("Writing a personalized email..."):
                draft = generate_email(
                    job,
                    application_email=recipient_override or None,
                    special_application_instructions=extra_instructions or None,
                )
            st.session_state["email_draft"] = draft.model_dump()
            st.session_state["draft_recipient"] = draft.recipient
            st.session_state["draft_subject"] = draft.subject
            st.session_state["draft_body"] = draft.body
            st.success("Email draft generated. Review and edit it below.")
        except (ValueError, RuntimeError, GroqError) as exc:
            st.error(f"Email generation failed: {exc}")

if "email_draft" in st.session_state:
    draft_data = st.session_state["email_draft"]

    st.subheader("Review and edit")
    recipient = st.text_input("Recipient", key="draft_recipient")
    subject = st.text_input("Subject", key="draft_subject")
    body = st.text_area("Body", height=320, key="draft_body")

    if draft_data["suggested_attachments"]:
        st.subheader("Suggested attachments")
        for attachment in draft_data["suggested_attachments"]:
            st.write(f"- {attachment}")
    else:
        st.info("No specific attachments were suggested.")

    if draft_data["missing_information"]:
        st.subheader("Missing information")
        st.warning(
            "\n".join(f"- {item}" for item in draft_data["missing_information"])
        )
    else:
        st.success("No essential information is reported missing.")

    with st.expander("Generation reasoning"):
        st.write(draft_data["reasoning"])

    copy_text = f"To: {recipient}\nSubject: {subject}\n\n{body}"
    _clipboard_button(copy_text, selected_theme)
    st.download_button(
        "Download draft as text",
        data=copy_text,
        file_name="job-application-email.txt",
        mime="text/plain",
    )
