import hashlib
import importlib
import json
import os
import uuid
from typing import Any

import streamlit as st

from application_router import ApplicationRouter
from application_assistant import generate_application_answer
from application_tracker import (
    ApplicationRecord,
    ApplicationStatus,
    ApplicationTracker,
)
from email_schema import EmailDraft
from email_generator import generate_email
from answer_generator import generate_answers
from answer_memory import is_personal_question
from form_schema import FormPage
from form_extractor import (
    GoogleAuthenticationState,
    GoogleBrowserError,
    GoogleBrowserRejectedError,
    GoogleNetworkError,
    GooglePermissionDeniedError,
    close_active_form_browser,
    fill_google_form,
    finish_google_sign_in,
    open_google_sign_in_browser,
    verify_google_authentication,
)
from workflow_orchestrator import WorkflowOrchestrator
from theme_ui import apply_theme


DATABASE_PATH = os.getenv("JOB_APPLICATION_DB", "job_applications.sqlite3")


def _candidate_profile() -> dict[str, Any]:
    import profile

    return profile.CANDIDATE_PROFILE


def _orchestrator() -> WorkflowOrchestrator:
    tracker = ApplicationTracker(DATABASE_PATH)
    tracker.initialize()

    def remembered_answers(question: str, job: dict[str, Any]) -> list[dict]:
        return [
            item.model_dump(mode="json")
            for item in tracker.find_remembered_answers(
                question,
                _candidate_profile(),
            )
        ]

    return WorkflowOrchestrator(
        tracker=tracker,
        router=ApplicationRouter(
            remembered_answer_provider=remembered_answers,
        ),
    )


def _record_label(record: ApplicationRecord) -> str:
    company = record.job.company or "Unknown company"
    role = record.job.role or "Unknown role"
    duplicate = " [duplicate]" if record.is_duplicate else ""
    return f"{company} — {role}{duplicate}"


def _current_records(
    orchestrator: WorkflowOrchestrator,
) -> list[ApplicationRecord]:
    records = [
        ApplicationRecord.model_validate(record)
        for record in st.session_state.get("current_batch", [])
    ]
    by_id = {record.job_id: record for record in records}
    return [
        by_id[job_id]
        for job_id in st.session_state.get("current_job_ids", [])
        if job_id in by_id
    ]


def _store_current_batch(records: list[ApplicationRecord]) -> None:
    st.session_state.current_batch = [
        record.model_dump(mode="json") for record in records
    ]
    st.session_state.current_job_ids = [record.job_id for record in records]
    if records:
        st.session_state.current_batch_id = records[0].batch_id or str(uuid.uuid4())
    else:
        st.session_state.pop("current_batch_id", None)


def _reset_current_batch() -> None:
    current_ids = set(st.session_state.get("current_job_ids", []))
    for key in (
        "current_batch",
        "current_job_ids",
        "current_batch_id",
        "current_batch_fingerprint",
        "pending_preparation_job",
        "selected_preparation_job",
    ):
        st.session_state.pop(key, None)
    for key in list(st.session_state.keys()):
        if any(job_id in key for job_id in current_ids):
            del st.session_state[key]


def _reload_candidate_profile() -> None:
    import answer_generator
    import email_generator
    import profile

    refreshed_profile = importlib.reload(profile)
    answer_generator.CANDIDATE_PROFILE = refreshed_profile.CANDIDATE_PROFILE
    email_generator.CANDIDATE_PROFILE = refreshed_profile.CANDIDATE_PROFILE


def _reset_application_metadata(orchestrator: WorkflowOrchestrator) -> int:
    scoped_ids = set(st.session_state.get("current_job_ids", []))
    for key in ("selected_preparation_job", "tracked_job"):
        selected_id = st.session_state.get(key)
        if selected_id:
            scoped_ids.add(selected_id)

    tracker = orchestrator.tracker
    if not hasattr(tracker, "reset_generated_metadata"):
        import application_tracker

        refreshed_module = importlib.reload(application_tracker)
        tracker = refreshed_module.ApplicationTracker(tracker.db_path)
        orchestrator.tracker = tracker

    reset_records = tracker.reset_generated_metadata(scoped_ids)
    close_active_form_browser()
    st.cache_data.clear()
    _reload_candidate_profile()

    for key in list(st.session_state.keys()):
        if key in {
            "current_batch",
            "current_job_ids",
            "current_batch_id",
            "current_batch_fingerprint",
            "intake_text",
            "pending_preparation_job",
            "selected_preparation_job",
            "tracked_job",
        } or key.startswith(("email_", "form_", "method_", "prepare_")):
            del st.session_state[key]
    return len(reset_records)


def _show_record_summary(record: ApplicationRecord) -> None:
    decision = record.decision
    st.markdown(f"**{_record_label(record)}**")
    columns = st.columns(4)
    columns[0].metric("Decision", decision.decision if decision else "N/A")
    columns[1].metric("Match score", decision.match_score if decision else "N/A")
    columns[2].metric(
        "Eligibility", decision.eligibility_status if decision else "N/A"
    )
    columns[3].metric("Status", record.application_status)
    if decision and decision.reasons:
        st.write("**Reasons**")
        st.write(decision.reasons)
    if decision and decision.concerns:
        st.warning("Concerns: " + "; ".join(decision.concerns))
    if record.filter_reasons:
        st.warning("Filtered: " + "; ".join(record.filter_reasons))
    if record.messages:
        st.info(" ".join(dict.fromkeys(record.messages)))
    for error in dict.fromkeys(record.error_details):
        st.error(error)


def _save_email_draft(
    orchestrator: WorkflowOrchestrator, record: ApplicationRecord
) -> None:
    prefix = f"email_{record.job_id}"
    for field in ("recipient", "subject", "body"):
        key = f"{prefix}_{field}"
        if key not in st.session_state and record.email_draft is not None:
            st.session_state[key] = getattr(record.email_draft, field)

    recipient = st.text_input("Recipient", key=f"{prefix}_recipient")
    subject = st.text_input("Subject", key=f"{prefix}_subject")
    body = st.text_area("Body", key=f"{prefix}_body", height=300)
    insights_key = f"{prefix}_insights"
    pending_key = f"{prefix}_redraft_pending"
    custom_insights, insights = _render_insights_input(
        orchestrator,
        key=insights_key,
        current=record.email_draft.insights if record.email_draft else "",
        placeholder=(
            "Add experience, missing context, achievements, technical details, "
            "or corrections for this email."
        ),
    )
    if st.button(
        "Redraft Answer",
        key=f"{prefix}_redraft",
        disabled=record.email_draft is None,
    ):
        current = record.email_draft
        try:
            with st.spinner("Redrafting this email..."):
                redrafted = generate_email(
                    record.job,
                    application_email=recipient,
                    existing_draft=EmailDraft.model_validate(
                        {
                            **current.model_dump(),
                            "recipient": recipient,
                            "subject": subject,
                            "body": body,
                            "insights": insights,
                        }
                    ),
                    additional_insights=insights,
                )
            st.session_state[pending_key] = {
                "original_subject": subject,
                "original_body": body,
                "redrafted": redrafted.model_dump(mode="json"),
                "insights": custom_insights,
            }
            st.rerun()
        except (RuntimeError, ValueError) as exc:
            st.error(f"Could not redraft email: {exc}")

    pending = st.session_state.get(pending_key)
    if pending:
        st.markdown("##### Review redraft")
        original_col, redraft_col = st.columns(2)
        with original_col:
            st.markdown("**Original email**")
            st.markdown(f"**Subject:** {pending['original_subject']}")
            st.write(pending["original_body"])
        with redraft_col:
            st.markdown("**Redrafted email**")
            st.markdown(f"**Subject:** {pending['redrafted']['subject']}")
            st.write(pending["redrafted"]["body"])
        accept_col, discard_col = st.columns(2)
        if accept_col.button("Accept redraft", key=f"{prefix}_accept_redraft"):
            accepted = EmailDraft.model_validate(pending["redrafted"])
            accepted.insights = pending["insights"]
            record.email_draft = accepted
            orchestrator.tracker.save(record)
            st.session_state.pop(f"{prefix}_subject", None)
            st.session_state.pop(f"{prefix}_body", None)
            st.session_state.pop(insights_key, None)
            st.session_state.pop(pending_key, None)
            st.rerun()
        if discard_col.button("Discard redraft", key=f"{prefix}_discard_redraft"):
            st.session_state.pop(pending_key, None)
            st.rerun()

    st.caption("Draft only. This dashboard never sends email.")

    if record.email_draft and record.email_draft.suggested_attachments:
        st.write(
            "Suggested attachments: "
            + ", ".join(record.email_draft.suggested_attachments)
        )
    if record.email_draft and record.email_draft.missing_information:
        st.warning(
            "Missing information: "
            + "; ".join(record.email_draft.missing_information)
        )

    if st.button("Save reviewed email draft", key=f"{prefix}_save"):
        current = record.email_draft
        if current is None:
            st.error("No email draft is available to save.")
        else:
            try:
                record.email_draft = EmailDraft.model_validate(
                    {
                        **current.model_dump(),
                        "recipient": recipient,
                        "subject": subject,
                        "body": body,
                        "insights": custom_insights,
                    }
                )
                orchestrator.tracker.save(record)
                st.success("Reviewed email draft saved.")
            except ValueError as exc:
                st.error(f"Could not save draft: {exc}")

    if subject.strip() and body.strip():
        st.download_button(
            "Download reviewed draft",
            data=f"To: {recipient}\nSubject: {subject}\n\n{body}",
            file_name=f"{record.job_id}-email.txt",
            mime="text/plain",
            key=f"{prefix}_download",
        )

    confirmed = st.checkbox(
        "I confirm this application was sent outside this app.",
        key=f"{prefix}_submitted_confirmation",
    )
    if st.button(
        "Mark application submitted",
        key=f"{prefix}_submitted",
        disabled=not confirmed,
    ):
        orchestrator.tracker.update_status(
            record.job_id, application_status="SUBMITTED"
        )
        st.rerun()


def _initial_form_value(answer: str, options: list[str]) -> list[str]:
    try:
        decoded = json.loads(answer)
        if isinstance(decoded, list):
            return [str(item) for item in decoded if str(item) in options]
    except json.JSONDecodeError:
        pass
    return [option for option in options if option in answer]


def _answer_is_valid(question, value: Any) -> bool:
    if question.field_type == "FILE_UPLOAD":
        return True
    if isinstance(value, (list, tuple, set)):
        return bool([item for item in value if str(item).strip()])
    return bool(str(value or "").strip())


def _serialize_answer_value(value: Any) -> str:
    return (
        json.dumps(value, ensure_ascii=False)
        if isinstance(value, list)
        else str(value or "")
    )


def _render_insights_input(
    orchestrator: WorkflowOrchestrator,
    *,
    key: str,
    current: str = "",
    placeholder: str,
) -> tuple[str, str]:
    if key not in st.session_state:
        st.session_state[key] = current
    reusable = orchestrator.tracker.list_reusable_insights()
    options = [item["content"] for item in reusable]
    selected = st.multiselect(
        "Use saved insights",
        options,
        key=f"{key}_saved",
        placeholder="Select one or more stored insights",
    )
    custom = st.text_area(
        "Add My Insights (optional)",
        key=key,
        placeholder=placeholder,
        help="Your selections and custom text apply only to this answer.",
    )
    if st.button(
        "Store this insight for later",
        key=f"{key}_store",
        disabled=not custom.strip(),
    ):
        try:
            orchestrator.tracker.save_reusable_insight(custom)
            st.success("Insight stored. It will be available for future drafts.")
            st.rerun()
        except ValueError as exc:
            st.warning(str(exc))
    combined = "\n\n".join(
        dict.fromkeys(item.strip() for item in [*selected, custom] if item.strip())
    )
    return custom, combined


def _form_answer_widget(
    orchestrator: WorkflowOrchestrator, record: ApplicationRecord
) -> dict[str, Any]:
    if record.form_page is None or record.form_drafts is None:
        return {}
    questions = {
        question.question_id: question for question in record.form_page.questions
    }
    reviewed: dict[str, Any] = {}
    for draft in record.form_drafts.answers:
        question = questions.get(draft.question_id)
        if question is None:
            st.error(f"Answer references missing question: {draft.question}")
            continue
        key = f"form_{record.job_id}_{question.question_id}"
        insights_key = f"{key}_insights"
        pending_key = f"{key}_redraft_pending"
        label = question.question + (" *" if question.required else "")
        with st.expander(label):
            if question.field_type in {"RADIO", "DROPDOWN", "LINEAR_SCALE"} or (
                question.field_type == "GRID" and not question.multiple_selection
            ):
                values = [""] + question.options
                current = draft.answer if draft.answer in values else ""
                if key not in st.session_state:
                    st.session_state[key] = current
                reviewed[question.question_id] = st.selectbox(
                    "Reviewed response", values, key=key
                )
            elif question.field_type == "CHECKBOX" or (
                question.field_type == "GRID" and question.multiple_selection
            ):
                if key not in st.session_state:
                    st.session_state[key] = _initial_form_value(
                        draft.answer, question.options
                    )
                reviewed[question.question_id] = st.multiselect(
                    "Reviewed responses", question.options, key=key
                )
            elif question.field_type == "FILE_UPLOAD":
                st.warning("Upload this document manually in the browser.")
                if key not in st.session_state:
                    st.session_state[key] = draft.answer
                reviewed[question.question_id] = st.text_input(
                    "Manual note", key=key
                )
            else:
                if key not in st.session_state:
                    st.session_state[key] = draft.answer
                reviewed[question.question_id] = st.text_area(
                    "Reviewed response",
                    max_chars=question.max_length,
                    key=key,
                )
            st.caption(draft.reasoning)
            if draft.needs_user_input:
                st.warning("Confirm or replace this answer.")
            if question.required and question.fillable and not _answer_is_valid(
                question, reviewed[question.question_id]
            ):
                st.error("Required answer is missing.")
            if (
                question.required
                and question.field_type == "FILE_UPLOAD"
            ):
                st.warning("Required file upload must be completed manually in the browser.")
            remember_key = f"remember_{record.job_id}_{question.question_id}"
            can_remember = not is_personal_question(question.question)
            if can_remember:
                st.checkbox("Remember This Answer", key=remember_key)
            else:
                st.caption(
                    "Personal details are not stored in answer memory; update "
                    "the candidate profile instead."
                )
            if question.options:
                st.caption("Available options: " + " | ".join(question.options))

            custom_insights, insights = _render_insights_input(
                orchestrator,
                key=insights_key,
                current=draft.insights,
                placeholder=(
                    "Add personal experience, missing context, achievements, "
                    "technical details, or corrections for this question."
                ),
            )
            if st.button(
                "Redraft Answer",
                key=f"regenerate_{record.job_id}_{question.question_id}",
            ):
                single_page = FormPage(
                    page_number=question.page_number,
                    questions=[question],
                    page_count=1,
                    form_url=record.form_page.form_url,
                )
                memory = [
                    item.model_dump(mode="json")
                    for item in orchestrator.tracker.find_remembered_answers(
                        question.question, _candidate_profile()
                    )
                ]
                try:
                    with st.spinner("Redrafting this answer..."):
                        result = generate_answers(
                            single_page,
                            record.job.model_dump(mode="json"),
                            remembered_answers=memory,
                            redraft_contexts={
                                question.question_id: {
                                    "existing_answer": draft.answer,
                                    "additional_insights": insights,
                                }
                            },
                        )
                    redrafted = result.answers[0]
                    st.session_state[pending_key] = {
                        "original": draft.answer,
                        "answer": redrafted.answer,
                        "reasoning": redrafted.reasoning,
                        "needs_user_input": redrafted.needs_user_input,
                    }
                    draft.insights = custom_insights
                    orchestrator.tracker.save(record)
                    st.rerun()
                except (RuntimeError, ValueError) as exc:
                    st.error(f"Could not redraft answer: {exc}")

            pending = st.session_state.get(pending_key)
            if pending:
                st.markdown("##### Review redraft")
                original_col, redraft_col = st.columns(2)
                with original_col:
                    st.markdown("**Original answer**")
                    st.write(pending["original"])
                with redraft_col:
                    st.markdown("**Redrafted answer**")
                    st.write(pending["answer"])
                accept_col, discard_col = st.columns(2)
                if accept_col.button(
                    "Accept redraft",
                    key=f"{pending_key}_accept",
                ):
                    draft.answer = pending["answer"]
                    draft.reasoning = pending["reasoning"]
                    draft.needs_user_input = pending["needs_user_input"]
                    draft.insights = custom_insights
                    orchestrator.tracker.save(record)
                    st.session_state.pop(key, None)
                    st.session_state.pop(pending_key, None)
                    st.success("Redrafted answer accepted.")
                    st.rerun()
                if discard_col.button(
                    "Discard redraft",
                    key=f"{pending_key}_discard",
                ):
                    st.session_state.pop(pending_key, None)
                    st.rerun()
    return reviewed


def _save_form_answers(
    orchestrator: WorkflowOrchestrator,
    record: ApplicationRecord,
    reviewed: dict[str, Any],
) -> None:
    if record.form_drafts is None:
        return
    save_key = f"form_{record.job_id}_save"
    if st.button("Save reviewed answers", key=save_key):
        question_map = {
            question.question_id: question
            for question in record.form_page.questions
        }
        for answer in record.form_drafts.answers:
            value = reviewed.get(answer.question_id, answer.answer)
            answer.answer = _serialize_answer_value(value)
            answer.needs_user_input = False
            insights_key = (
                f"form_{record.job_id}_{answer.question_id}_insights"
            )
            answer.insights = st.session_state.get(
                insights_key, answer.insights
            )
            remember_key = f"remember_{record.job_id}_{answer.question_id}"
            if st.session_state.get(remember_key) and answer.answer.strip():
                question = question_map[answer.question_id]
                try:
                    orchestrator.tracker.remember_answer(
                        question=question.question,
                        answer=answer.answer,
                        context=json.dumps(
                            {
                                "company": record.job.company,
                                "role": record.job.role,
                                "job_description": record.job.job_description,
                                "required_skills": record.job.required_skills,
                            },
                            ensure_ascii=False,
                            sort_keys=True,
                        ),
                        company=record.job.company,
                        role=record.job.role,
                        candidate_profile=_candidate_profile(),
                    )
                except ValueError as exc:
                    st.warning(str(exc))
        orchestrator.tracker.save(record)
        st.success("Reviewed form answers saved.")


def _render_form_preparation(
    orchestrator: WorkflowOrchestrator, record: ApplicationRecord
) -> None:
    if record.form_page is None or record.form_drafts is None:
        return
    st.info(
        "Review all generated answers. Autofill stops before the final Submit "
        "control and browser submission is never automated."
    )
    reviewed = _form_answer_widget(orchestrator, record)
    _save_form_answers(orchestrator, record, reviewed)
    missing_required = [
        question.question
        for question in record.form_page.questions
        if question.required
        and question.fillable
        and not _answer_is_valid(
            question, reviewed.get(question.question_id)
        )
    ]
    if missing_required:
        st.warning(
            "Complete required answers before autofill: "
            + "; ".join(missing_required)
        )

    authorized = st.checkbox(
        "I reviewed these answers and authorize browser autofill only.",
        key=f"form_{record.job_id}_autofill_authorized",
    )
    fill_col, close_col = st.columns(2)
    if fill_col.button(
        "Fill reviewed answers",
        type="primary",
        disabled=not authorized or bool(missing_required),
        key=f"form_{record.job_id}_autofill",
    ):
        try:
            with st.spinner("Opening the form and filling reviewed answers..."):
                filled, manual = fill_google_form(record.form_page, reviewed)
            record.application_status = "FILLED_NOT_SUBMITTED"
            record.error_details = (
                ["Manual completion required: " + "; ".join(manual)]
                if manual
                else []
            )
            orchestrator.tracker.save(record)
            st.success(
                f"Filled {len(filled)} question(s). The form was not submitted."
            )
            if manual:
                st.warning("Manual completion required: " + "; ".join(manual))
        except Exception as exc:
            record.application_status = "MANUAL_REVIEW"
            record.error_details = [f"Form autofill failed: {exc}"]
            orchestrator.tracker.save(record)
            st.error(f"Form autofill failed: {exc}")

    if close_col.button(
        "Close autofill browser", key=f"form_{record.job_id}_close_browser"
    ):
        close_active_form_browser()
        st.success("Autofill browser closed.")

    confirmed = st.checkbox(
        "I confirm I submitted this form manually after reviewing it.",
        key=f"form_{record.job_id}_submitted_confirmation",
    )
    if st.button(
        "Mark form application submitted",
        disabled=not confirmed,
        key=f"form_{record.job_id}_submitted",
    ):
        orchestrator.tracker.update_status(
            record.job_id, application_status="SUBMITTED"
        )
        st.rerun()


def _render_google_sign_in(form_url: str | None = None) -> None:
    st.markdown("### Google sign-in setup")
    st.caption(
        "This opens normal installed Chrome/Edge, without automation. Complete "
        "sign-in and MFA, close that entire Chrome/Edge window, then click Finish."
    )
    sign_in_col, finish_col = st.columns(2)
    if sign_in_col.button(
        "Open persistent Google sign-in browser",
        key="open_google_sign_in",
    ):
        try:
            url = open_google_sign_in_browser()
            st.info(
                f"Google sign-in browser opened at {url}. Complete sign-in, "
                "then click Finish."
            )
        except Exception as exc:
            st.error(f"Could not open Google sign-in browser: {exc}")
    if finish_col.button(
        "Finish and save Google sign-in",
        key="finish_google_sign_in",
    ):
        try:
            if finish_google_sign_in():
                st.success(
                    "Sign-in browser closed and profile saved. Now verify Google "
                    "access before preparing."
                )
            else:
                st.warning(
                    "Close the entire normal Chrome/Edge sign-in window before "
                    "finishing. Do not close only the tab."
                )
        except Exception as exc:
            st.error(f"Could not save Google sign-in: {exc}")
    if form_url and st.button(
        "Verify Google access and retry preparation",
        key=f"verify_google_{hash(form_url)}",
    ):
        try:
            result = verify_google_authentication(form_url)
            if result.state == GoogleAuthenticationState.AUTHENTICATED:
                close_active_form_browser()
                st.success(f"{result.message} Click Approve and prepare to continue.")
            elif result.state == GoogleAuthenticationState.SIGN_IN_REQUIRED:
                st.warning(
                    f"{result.message} Use the browser above to sign in or "
                    "complete MFA, then verify again."
                )
            elif result.state == GoogleAuthenticationState.PERMISSION_DENIED:
                st.error(result.message)
            elif result.state == GoogleAuthenticationState.BROWSER_REJECTED:
                st.error(
                    f"{result.message} Close all browser/profile users, then "
                    "retry. Do not disable Google security."
                )
            else:
                st.warning(result.message)
        except (
            GooglePermissionDeniedError,
            GoogleNetworkError,
            GoogleBrowserError,
            GoogleBrowserRejectedError,
            RuntimeError,
            ValueError,
        ) as exc:
            st.error(str(exc))


def _assistant_context(record: ApplicationRecord) -> str:
    return json.dumps(
        {
            "company": record.job.company,
            "role": record.job.role,
            "job_description": record.job.job_description,
            "responsibilities": record.job.responsibilities,
            "required_skills": record.job.required_skills,
            "application_urls": record.job.application_urls,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _render_application_assistant(
    orchestrator: WorkflowOrchestrator, record: ApplicationRecord
) -> None:
    st.markdown("### AI application assistant")
    st.caption(
        "Fallback only: enter questions from unsupported application pages. "
        "Answers are never submitted automatically."
    )
    messages = orchestrator.tracker.list_conversation(record.job_id)
    history = [
        message.model_dump(mode="json", exclude={"created_at", "updated_at"})
        for message in messages
    ]
    question_key = f"assistant_question_{record.job_id}"
    instruction_key = f"assistant_instruction_{record.job_id}"
    question = st.text_area(
        "Application question",
        key=question_key,
        placeholder="Paste a question from the application page",
    )
    instruction = st.text_area(
        "Optional refinement instruction",
        key=instruction_key,
        placeholder="For example: shorten this, expand it, or make it more technical",
    )
    if st.button(
        "Generate answer",
        type="primary",
        key=f"assistant_generate_{record.job_id}",
    ):
        try:
            memory = [
                item.model_dump(mode="json")
                for item in orchestrator.tracker.find_remembered_answers(
                    question, _candidate_profile()
                )
            ]
            with st.spinner("Generating an answer from verified context..."):
                answer = generate_application_answer(
                    question=question,
                    instruction=instruction,
                    candidate_profile=_candidate_profile(),
                    job=record.job.model_dump(mode="json"),
                    conversation_history=history,
                    remembered_answers=memory,
                )
            user_content = question.strip()
            if instruction.strip():
                user_content += f"\nInstruction: {instruction.strip()}"
            orchestrator.tracker.append_conversation_message(
                record.job_id,
                role="user",
                question=question.strip(),
                content=user_content,
            )
            orchestrator.tracker.append_conversation_message(
                record.job_id,
                role="assistant",
                question=question.strip(),
                content=answer,
            )
            st.session_state.pop(question_key, None)
            st.session_state.pop(instruction_key, None)
            st.rerun()
        except (KeyError, RuntimeError, ValueError) as exc:
            st.error(f"Could not generate answer: {exc}")

    assistant_messages = [
        message for message in messages if message.role == "assistant"
    ]
    if not assistant_messages:
        st.info("No assistant answers have been saved for this application yet.")
        return

    st.markdown("#### Conversation")
    for message in assistant_messages:
        with st.expander(message.question or "Application answer"):
            edit_key = f"assistant_edit_{record.job_id}_{message.message_id}"
            insights_key = (
                f"assistant_insights_{record.job_id}_{message.message_id}"
            )
            pending_key = (
                f"assistant_redraft_pending_{record.job_id}_{message.message_id}"
            )
            if edit_key not in st.session_state:
                st.session_state[edit_key] = message.content
            edited = st.text_area("Editable answer", key=edit_key, height=180)
            st.caption("Copy this answer with the copy icon on the block below.")
            st.code(edited, language=None)
            custom_insights, insights = _render_insights_input(
                orchestrator,
                key=insights_key,
                placeholder=(
                    "Add personal experience, missing context, achievements, "
                    "technical details, or corrections for this question."
                ),
            )
            save_col, redraft_col, remember_col = st.columns(3)
            if save_col.button(
                "Save edit",
                key=f"assistant_save_{record.job_id}_{message.message_id}",
            ):
                try:
                    orchestrator.tracker.update_conversation_message(
                        message.message_id, content=edited
                    )
                    st.success("Edited answer saved.")
                except (KeyError, ValueError) as exc:
                    st.error(str(exc))
            if redraft_col.button(
                "Redraft Answer",
                key=f"assistant_regenerate_{record.job_id}_{message.message_id}",
            ):
                try:
                    memory = [
                        item.model_dump(mode="json")
                        for item in orchestrator.tracker.find_remembered_answers(
                            message.question, _candidate_profile()
                        )
                    ]
                    with st.spinner("Redrafting this answer..."):
                        regenerated = generate_application_answer(
                            question=message.question,
                            instruction=(
                                "Redraft the existing answer and naturally "
                                "incorporate the candidate's additional insights."
                            ),
                            candidate_profile=_candidate_profile(),
                            job=record.job.model_dump(mode="json"),
                            conversation_history=history,
                            remembered_answers=memory,
                            existing_answer=edited,
                            additional_insights=insights,
                        )
                    st.session_state[pending_key] = {
                        "original": edited,
                        "answer": regenerated,
                    }
                    st.rerun()
                except (KeyError, RuntimeError, ValueError) as exc:
                    st.error(f"Could not redraft answer: {exc}")
            if remember_col.button(
                "Remember This Answer",
                key=f"assistant_remember_{record.job_id}_{message.message_id}",
            ):
                try:
                    orchestrator.tracker.remember_answer(
                        question=message.question,
                        answer=edited,
                        context=_assistant_context(record),
                        company=record.job.company,
                        role=record.job.role,
                        candidate_profile=_candidate_profile(),
                    )
                    st.success("Explicitly approved answer remembered.")
                except ValueError as exc:
                    st.warning(str(exc))
            pending = st.session_state.get(pending_key)
            if pending:
                st.markdown("##### Review redraft")
                original_col, redraft_col = st.columns(2)
                with original_col:
                    st.markdown("**Original answer**")
                    st.write(pending["original"])
                with redraft_col:
                    st.markdown("**Redrafted answer**")
                    st.write(pending["answer"])
                accept_col, discard_col = st.columns(2)
                if accept_col.button(
                    "Accept redraft",
                    key=f"{pending_key}_accept",
                ):
                    try:
                        orchestrator.tracker.update_conversation_message(
                            message.message_id, content=pending["answer"]
                        )
                        st.session_state.pop(edit_key, None)
                        st.session_state.pop(pending_key, None)
                        st.rerun()
                    except (KeyError, ValueError) as exc:
                        st.error(str(exc))
                if discard_col.button(
                    "Discard redraft",
                    key=f"{pending_key}_discard",
                ):
                    st.session_state.pop(pending_key, None)
                    st.rerun()


def _prepare_job(
    orchestrator: WorkflowOrchestrator, record: ApplicationRecord
) -> None:
    if record.decision is None or record.decision.decision == "REJECT":
        st.info("This job is not available for application preparation.")
        return
    if record.application_status == "FILTERED":
        st.info("This job was excluded by the prefilter.")
        return

    selected_method: str | None = None
    recoverable_route = record.route
    if record.preparation_status == "FAILED" and record.route == "MANUAL_REVIEW":
        workflows = record.available_workflows
        if set(workflows) == {"EMAIL", "GOOGLE_FORM"}:
            recoverable_route = "BOTH"
        elif workflows:
            recoverable_route = workflows[0]

    if recoverable_route == "BOTH":
        selected_method = st.radio(
            "Choose application method",
            record.available_workflows,
            horizontal=True,
            key=f"method_{record.job_id}",
        )
    elif recoverable_route in {"EMAIL", "GOOGLE_FORM"}:
        selected_method = (
            "EMAIL" if recoverable_route == "EMAIL" else "GOOGLE_FORM"
        )
        st.info(f"Application method: {selected_method}")
        if record.preparation_status == "FAILED":
            st.warning(
                "The previous preparation failed. You can retry after correcting "
                "the underlying issue."
            )
    else:
        st.warning("Manual review is required; no supported route is available.")
        _render_application_assistant(orchestrator, record)
        return

    if selected_method == "GOOGLE_FORM":
        _render_google_sign_in(record.form_url)

    can_prepare = (
        record.preparation_status != "PREPARED"
        or selected_method != record.selected_application_method
    )
    if can_prepare and st.button(
        "Approve and prepare application",
        type="primary",
        key=f"prepare_{record.job_id}",
    ):
        try:
            with st.spinner("Preparing application materials..."):
                orchestrator.approve_and_prepare(
                    record.job_id, selected_method=selected_method
                )
            st.rerun()
        except (KeyError, ValueError, RuntimeError) as exc:
            st.error(f"Preparation failed: {exc}")

    refreshed = orchestrator.resume(record.job_id)
    if refreshed.selected_application_method == "EMAIL" and refreshed.email_draft:
        _save_email_draft(orchestrator, refreshed)
    elif (
        refreshed.selected_application_method == "GOOGLE_FORM"
        and refreshed.form_drafts
    ):
        _render_form_preparation(orchestrator, refreshed)
    if refreshed.preparation_status == "FAILED":
        st.warning(
            "Automatic preparation failed. You can use the assistant below "
            "without changing the Google Forms workflow."
        )
        _render_application_assistant(orchestrator, refreshed)


st.set_page_config(page_title="AI Job Application Assistant", layout="wide")
workflow = _orchestrator()
st.title("AI Job Application Assistant")
with st.sidebar:
    apply_theme(workflow.tracker, dock_sidebar=True)
st.caption(
    "Evaluate, prepare, and track applications. Email sending and form submission "
    "always require explicit action outside the automated workflow."
)

batch_controls, metadata_controls = st.columns(2)
if batch_controls.button("Reset Current Batch", key="reset_current_batch"):
    _reset_current_batch()
    st.success("Current batch cleared. Historical applications were preserved.")
    st.rerun()
if metadata_controls.button(
    "Reset Application Metadata", key="reset_application_metadata"
):
    reset_count = _reset_application_metadata(workflow)
    st.success(
        f"Application metadata reset for {reset_count} unsent application(s). "
        "Submitted records and unrelated history were preserved."
    )
    st.rerun()

(
    intake_tab,
    evaluation_tab,
    preparation_tab,
    tracking_tab,
    data_tab,
    memory_tab,
) = st.tabs(
    [
        "Job intake",
        "Job evaluation",
        "Application preparation",
        "Tracking",
        "Data management",
        "Answer memory",
    ]
)

with intake_tab:
    raw_text = st.text_area(
        "Paste one or more Telegram job posts",
        height=280,
        key="intake_text",
    )
    if st.button("Parse and evaluate batch", type="primary"):
        if not raw_text.strip():
            st.warning("Paste at least one job posting.")
        else:
            try:
                fingerprint = hashlib.sha256(
                    raw_text.strip().encode("utf-8")
                ).hexdigest()
                if st.session_state.get("current_batch_fingerprint") == fingerprint:
                    st.info("This batch is already loaded. It was not processed again.")
                else:
                    batch_id = str(uuid.uuid4())
                    with st.spinner("Parsing, filtering, and evaluating jobs..."):
                        processed = workflow.process_text(
                            raw_text, batch_id=batch_id
                        )
                    _store_current_batch(processed)
                    st.session_state.current_batch_fingerprint = fingerprint
                    report = {
                        "identified": len(processed),
                        "extracted": len(processed),
                        "failed": 0,
                        "duplicates": 0,
                        "failures": [],
                        **workflow.last_parse_report,
                    }
                    st.success(
                        f"Processed {len(processed)} job(s). Identified "
                        f"{report['identified']}; extracted "
                        f"{report['extracted']}; duplicates "
                        f"{report['duplicates']}."
                    )
                    if report["failed"] or report["failures"]:
                        st.warning(
                            f"{report['failed']} identified job(s) could not be "
                            "fully extracted. "
                            + " | ".join(report["failures"][:5])
                        )
            except (KeyError, ValueError, RuntimeError) as exc:
                st.error(f"Batch processing failed: {exc}")

    current = _current_records(workflow)
    if current:
        st.subheader("Current batch")
        for record in current:
            with st.expander(_record_label(record)):
                _show_record_summary(record)

with evaluation_tab:
    records = _current_records(workflow)
    if not records:
        st.info("Process a batch in Job intake to view evaluations.")
    else:
        decision_filter = st.multiselect(
            "Show decisions",
            ["APPLY", "REVIEW", "REJECT", "NOT_EVALUATED"],
            default=["APPLY", "REVIEW", "REJECT", "NOT_EVALUATED"],
        )
        for record in records:
            decision_name = (
                record.decision.decision if record.decision else "NOT_EVALUATED"
            )
            if decision_name not in decision_filter:
                continue
            with st.expander(_record_label(record)):
                _show_record_summary(record)
                st.json(record.job.model_dump(mode="json"))
                if (
                    record.decision
                    and record.decision.decision != "REJECT"
                    and record.application_status != "FILTERED"
                    and st.button(
                        "Select for application preparation",
                        key=f"select_{record.job_id}",
                    )
                ):
                    try:
                        selected = workflow.select_for_preparation(record)
                        st.session_state.pending_preparation_job = selected.job_id
                        st.success(
                            "Job added to application tracking. "
                            "Continue in Application preparation."
                        )
                        st.rerun()
                    except (KeyError, ValueError, RuntimeError) as exc:
                        st.error(f"Could not select job: {exc}")

with preparation_tab:
    tracked_records = workflow.list_applications()
    current_batch_id = st.session_state.get("current_batch_id")
    selectable = [
        record
        for record in tracked_records
        if record.decision
        and record.decision.decision != "REJECT"
        and record.application_status != "FILTERED"
        and record.application_status != "SUBMITTED"
        and record.batch_id == current_batch_id
    ]
    selectable_by_id = {record.job_id: record for record in selectable}
    batch_candidates = [
        record
        for record in _current_records(workflow)
        if record.decision
        and record.decision.decision != "REJECT"
        and record.application_status != "FILTERED"
        and record.job_id not in selectable_by_id
    ]
    for record in batch_candidates:
        selectable_by_id[record.job_id] = record

    if not selectable_by_id:
        st.info(
            "No applications are available in the current batch. Select jobs "
            "from Job evaluation, or start a new batch."
        )
    else:
        tracked_ids = {record.job_id for record in tracked_records}
        options = {
            job_id: (
                _record_label(record)
                if job_id in tracked_ids
                else f"{_record_label(record)} [current batch]"
            )
            for job_id, record in selectable_by_id.items()
        }
        pending_job_id = st.session_state.pop("pending_preparation_job", None)
        if pending_job_id in options:
            st.session_state["selected_preparation_job"] = pending_job_id
        selected_job_id = st.selectbox(
            "Select job to prepare or resume",
            list(options),
            format_func=lambda job_id: options[job_id],
            key="selected_preparation_job",
        )
        selected = selectable_by_id[selected_job_id]
        _show_record_summary(selected)
        if selected_job_id not in tracked_ids:
            st.info(
                "This job is still temporary. Select it to add it to persistent "
                "application tracking."
            )
            if st.button(
                "Select this batch job for application preparation",
                key=f"select_preparation_{selected_job_id}",
                type="primary",
            ):
                try:
                    selected = workflow.select_for_preparation(selected)
                    st.session_state.pending_preparation_job = selected.job_id
                    st.rerun()
                except (KeyError, ValueError, RuntimeError) as exc:
                    st.error(f"Could not select job: {exc}")
        else:
            _prepare_job(workflow, selected)

with tracking_tab:
    tracked = workflow.list_applications()
    if not tracked:
        st.info("No applications have been tracked yet.")
    else:
        st.dataframe(
            [
                {
                    "Job ID": record.job_id,
                    "Company": record.job.company,
                    "Role": record.job.role,
                    "Score": record.match_score,
                    "Decision": record.decision.decision if record.decision else "",
                    "Route": record.route,
                    "Method": record.selected_application_method,
                    "Preparation": record.preparation_status,
                    "Status": record.application_status,
                    "Updated": record.updated_at,
                    "Errors": "; ".join(record.error_details),
                }
                for record in tracked
            ],
            width="stretch",
            hide_index=True,
        )
        tracked_options = {
            record.job_id: _record_label(record) for record in tracked
        }
        tracked_id = st.selectbox(
            "Tracked job",
            list(tracked_options),
            format_func=lambda job_id: tracked_options[job_id],
            key="tracked_job",
        )
        tracked_record = workflow.resume(tracked_id)
        with st.expander("Stored job and workflow details"):
            st.json(tracked_record.model_dump(mode="json"))

        resume_col, _ = st.columns(2)
        if resume_col.button("Resume in preparation", key=f"resume_{tracked_id}"):
            resumed_batch = _current_records(workflow)
            if not any(record.job_id == tracked_id for record in resumed_batch):
                resumed_batch = [tracked_record] + resumed_batch
            _store_current_batch(resumed_batch)
            st.session_state.pending_preparation_job = tracked_id
            st.rerun()

        statuses: list[ApplicationStatus] = [
            "EVALUATED",
            "AWAITING_APPROVAL",
            "AWAITING_METHOD",
            "PREPARED",
            "FILLED_NOT_SUBMITTED",
            "MANUAL_REVIEW",
            "REJECTED",
        ]
        updated_status = st.selectbox(
            "Update status",
            statuses,
            index=max(
                0,
                statuses.index(tracked_record.application_status)
                if tracked_record.application_status in statuses
                else 0,
            ),
            key=f"status_{tracked_id}",
        )
        if st.button("Save status update", key=f"save_status_{tracked_id}"):
            workflow.tracker.update_status(
                tracked_id, application_status=updated_status
            )
            st.success(f"Status updated to {updated_status}.")
            st.rerun()

        st.markdown("#### Delete tracked application")
        if tracked_record.application_status == "SUBMITTED":
            st.info("Submitted application records are protected from deletion.")
        else:
            confirmed_delete = st.checkbox(
                "Permanently delete this application record and its generated drafts.",
                key=f"delete_confirm_{tracked_id}",
            )
            if st.button(
                "Delete application data",
                key=f"delete_{tracked_id}",
                disabled=not confirmed_delete,
                type="secondary",
            ):
                try:
                    workflow.tracker.delete_unsent(tracked_id)
                    current_batch = [
                        item
                        for item in st.session_state.get("current_batch", [])
                        if item.get("job_id") != tracked_id
                    ]
                    st.session_state.current_batch = current_batch
                    st.session_state.current_job_ids = [
                        item["job_id"] for item in current_batch
                    ]
                    for session_key in list(st.session_state.keys()):
                        if tracked_id in session_key:
                            del st.session_state[session_key]
                    st.success("Application data deleted.")
                    st.rerun()
                except (KeyError, ValueError, RuntimeError) as exc:
                    st.error(f"Could not delete application data: {exc}")

with data_tab:
    st.markdown("## Data Management")
    st.warning(
        "Deletion is permanent. Submitted applications are protected unless "
        "you explicitly authorize their deletion."
    )
    current_records = _current_records(workflow)
    historical_records = workflow.list_applications()
    current_options = {
        record.job_id: _record_label(record) for record in current_records
    }
    historical_options = {
        record.job_id: f"{_record_label(record)} — {record.application_status}"
        for record in historical_records
    }
    draft_options = {
        record.job_id: _record_label(record)
        for record in historical_records
        if (
            record.email_draft
            or record.form_page
            or record.form_drafts
            or workflow.tracker.list_conversation(record.job_id)
        )
    }
    remembered_records = workflow.tracker.list_remembered_answers()
    remembered_options = {
        memory.memory_id: memory.question for memory in remembered_records
    }

    all_count = (
        len(current_options)
        + len(historical_options)
        + len(draft_options)
        + len(remembered_options)
        + 1
    )
    select_col, deselect_col = st.columns(2)
    if select_col.button("Select All", key="data_select_all"):
        st.session_state.data_current = list(current_options)
        st.session_state.data_historical = list(historical_options)
        st.session_state.data_drafts = list(draft_options)
        st.session_state.data_memories = list(remembered_options)
        st.session_state.data_cache = True
        st.rerun()
    if deselect_col.button("Deselect All", key="data_deselect_all"):
        st.session_state.data_current = []
        st.session_state.data_historical = []
        st.session_state.data_drafts = []
        st.session_state.data_memories = []
        st.session_state.data_cache = False
        st.rerun()

    selected_current = st.multiselect(
        "Current batch data",
        list(current_options),
        format_func=lambda job_id: current_options[job_id],
        key="data_current",
    )
    selected_history = st.multiselect(
        "Historical applications",
        list(historical_options),
        format_func=lambda job_id: historical_options[job_id],
        key="data_historical",
    )
    selected_drafts = st.multiselect(
        "Email, form, and assistant drafts",
        list(draft_options),
        format_func=lambda job_id: draft_options[job_id],
        key="data_drafts",
    )
    delete_cache = st.checkbox("Cached responses", key="data_cache")
    selected_memories = st.multiselect(
        "Remembered answers",
        list(remembered_options),
        format_func=lambda memory_id: remembered_options[memory_id],
        key="data_memories",
    )

    selected_count = (
        len(selected_current)
        + len(selected_history)
        + len(selected_drafts)
        + len(selected_memories)
        + int(delete_cache)
    )
    st.info(f"{selected_count} item(s) selected across {all_count} available items.")
    affected_categories = sum(
        (
            bool(selected_current),
            bool(selected_history),
            bool(selected_drafts),
            bool(selected_memories),
            delete_cache,
        )
    )
    st.caption(f"{affected_categories} data category/categories affected.")
    submitted_selected = [
        record
        for record in historical_records
        if record.job_id in set(selected_history)
        and record.application_status == "SUBMITTED"
    ]
    allow_submitted = st.checkbox(
        (
            f"Allow permanent deletion of {len(submitted_selected)} selected "
            "submitted application(s)"
        ),
        key="data_allow_submitted",
        disabled=not submitted_selected,
    )
    confirm_selected = st.checkbox(
        "I confirm deletion of the selected items.",
        key="data_confirm_selected",
    )
    if st.button(
        "Delete Selected",
        key="data_delete_selected",
        disabled=not selected_count
        or not confirm_selected
        or bool(submitted_selected and not allow_submitted),
    ):
        failures: list[str] = []
        deleted_history: list[str] = []
        try:
            deleted_history = workflow.tracker.delete_many(
                selected_history,
                include_submitted=allow_submitted,
            )
        except Exception as exc:
            failures.append(f"Historical applications: {exc}")
        try:
            workflow.tracker.clear_drafts(selected_drafts)
        except Exception as exc:
            failures.append(f"Drafts: {exc}")
        try:
            for memory_id in selected_memories:
                workflow.tracker.delete_remembered_answer(memory_id)
        except Exception as exc:
            failures.append(f"Remembered answers: {exc}")

        if selected_current:
            selected = set(selected_current)
            remaining = [
                item
                for item in st.session_state.get("current_batch", [])
                if item.get("job_id") not in selected
            ]
            if remaining:
                st.session_state.current_batch = remaining
                st.session_state.current_job_ids = [
                    item["job_id"] for item in remaining
                ]
            else:
                _reset_current_batch()

        if delete_cache:
            st.cache_data.clear()

        for key in list(st.session_state.keys()):
            if key.startswith(("email_", "form_")) or any(
                job_id in key for job_id in deleted_history + selected_drafts
            ):
                del st.session_state[key]
        if failures:
            st.error("Partial deletion failure: " + "; ".join(failures))
        else:
            st.success("Selected data deleted.")
        st.rerun()

    st.markdown("### Delete All Data")
    st.error(
        "Delete All Data removes current batch, historical applications, drafts, "
        "remembered answers, and caches. Google browser login and candidate profile are always "
        "preserved. Submitted records remain protected unless separately authorized."
    )
    delete_all_confirm = st.checkbox(
        "I understand this will permanently delete all application-owned data.",
        key="data_delete_all_confirm",
    )
    allow_all_submitted = st.checkbox(
        "Also delete submitted application records",
        key="data_delete_all_submitted",
    )
    if st.button(
        "Delete All Data",
        key="data_delete_all",
        disabled=not delete_all_confirm,
        type="secondary",
    ):
        failures: list[str] = []
        try:
            workflow.tracker.delete_all(
                include_submitted=allow_all_submitted
            )
        except Exception as exc:
            failures.append(f"Database: {exc}")
        _reset_current_batch()
        st.cache_data.clear()
        try:
            for memory in workflow.tracker.list_remembered_answers():
                workflow.tracker.delete_remembered_answer(memory.memory_id)
        except Exception as exc:
            failures.append(f"Remembered answers: {exc}")
        if failures:
            st.error("Partial deletion failure: " + "; ".join(failures))
        else:
            st.success("All application-owned data deleted.")
        st.rerun()

with memory_tab:
    st.markdown("## My Reusable Insights")
    st.caption(
        "Store verified experience or context here, then select it from any "
        "form, email, or assistant redraft."
    )
    insights = workflow.tracker.list_reusable_insights()
    if not insights:
        st.info("No reusable insights have been stored yet.")
    else:
        for saved_insight in insights:
            text_col, action_col = st.columns([5, 1])
            text_col.write(saved_insight["content"])
            if action_col.button(
                "Delete",
                key=f"insight_delete_{saved_insight['insight_id']}",
            ):
                workflow.tracker.delete_reusable_insight(
                    saved_insight["insight_id"]
                )
                st.success("Stored insight deleted.")
                st.rerun()

    st.markdown("## Remembered Answers")
    memory_enabled = st.checkbox(
        "Enable approved answer memory",
        value=workflow.tracker.answer_memory_enabled(),
        key="answer_memory_enabled",
    )
    if memory_enabled != workflow.tracker.answer_memory_enabled():
        workflow.tracker.set_answer_memory_enabled(memory_enabled)
        st.success("Answer memory setting updated.")
    if not memory_enabled:
        st.info(
            "Answer memory is disabled. New generations will not receive "
            "remembered answers."
        )

    memories = workflow.tracker.list_remembered_answers()
    if not memories:
        st.info("No answers have been explicitly remembered yet.")
    else:
        for memory in memories:
            with st.expander(memory.question):
                question = st.text_area(
                    "Remembered question",
                    value=memory.question,
                    key=f"memory_question_{memory.memory_id}",
                )
                answer = st.text_area(
                    "Approved answer",
                    value=memory.answer,
                    key=f"memory_answer_{memory.memory_id}",
                )
                context = st.text_area(
                    "Relevant context",
                    value=memory.context,
                    key=f"memory_context_{memory.memory_id}",
                )
                st.caption(
                    f"Company: {memory.company or 'N/A'} | "
                    f"Role: {memory.role or 'N/A'}"
                )
                save_col, delete_col = st.columns(2)
                if save_col.button(
                    "Save remembered answer",
                    key=f"memory_save_{memory.memory_id}",
                ):
                    try:
                        workflow.tracker.update_remembered_answer(
                            memory.memory_id,
                            question=question,
                            answer=answer,
                            context=context,
                        )
                        st.success("Remembered answer updated.")
                        st.rerun()
                    except (KeyError, ValueError) as exc:
                        st.error(str(exc))
                if delete_col.button(
                    "Delete remembered answer",
                    key=f"memory_delete_{memory.memory_id}",
                ):
                    workflow.tracker.delete_remembered_answer(memory.memory_id)
                    st.success("Remembered answer deleted.")
                    st.rerun()
