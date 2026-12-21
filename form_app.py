import streamlit as st

from answer_generator import generate_answers
from form_extractor import (
    close_active_form_browser,
    extract_google_form,
    fill_google_form,
)

st.set_page_config(page_title="AI Form Assistant", page_icon="🤖", layout="wide")
from application_tracker import ApplicationTracker
from theme_ui import apply_theme

apply_theme(ApplicationTracker())

st.title("🤖 AI Job Application Assistant")

form_url = st.text_input(
    "Google Form URL", placeholder="https://docs.google.com/forms/d/e/..."
)

company = st.text_input("Company name")
role = st.text_input("Job role")

job_description = st.text_area("Job Description", height=180)

if st.button("Extract Questions & Generate Answers"):
    if not form_url or not job_description:
        st.warning("Please provide the form URL and job description.")

    else:
        try:
            with st.spinner("Opening Google Form..."):
                form_page = extract_google_form(form_url)

            st.success(f"Extracted {len(form_page.questions)} questions!")

            st.subheader("Extracted Questions")

            for question in form_page.questions:
                with st.expander(question.question):
                    st.write("Type:", question.field_type)
                    st.write("Required:", question.required)
                    st.write("Options:", question.options)

            job = {"company": company, "role": role, "job_description": job_description}

            with st.spinner("Generating personalized answers..."):
                drafts = generate_answers(form_page, job)

            st.session_state.form_page = form_page
            st.session_state.form_drafts = drafts

            st.success("Answer generation completed!")

        except Exception as e:
            st.error(f"Error: {e}")

if "form_page" in st.session_state and "form_drafts" in st.session_state:
    form_page = st.session_state.form_page
    drafts = st.session_state.form_drafts
    questions_by_id = {
        question.question_id: question for question in form_page.questions
    }
    reviewed_answers: dict[str, str | list[str]] = {}

    st.subheader("Review and edit answers")
    st.info("Nothing will be submitted automatically. Review every answer first.")

    for answer in drafts.answers:
        question = questions_by_id[answer.question_id]
        with st.expander(answer.question):
            if question.field_type in {"RADIO", "DROPDOWN", "LINEAR_SCALE"} or (
                question.field_type == "GRID" and not question.multiple_selection
            ):
                values = [""] + question.options
                current = answer.answer if answer.answer in values else ""
                reviewed_answers[answer.question_id] = st.selectbox(
                    "Reviewed response",
                    values,
                    index=values.index(current),
                    key=f"review_{answer.question_id}",
                )
            elif question.field_type == "CHECKBOX" or (
                question.field_type == "GRID" and question.multiple_selection
            ):
                current_values = [
                    option
                    for option in question.options
                    if option in answer.answer
                ]
                reviewed_answers[answer.question_id] = st.multiselect(
                    "Reviewed responses",
                    question.options,
                    default=current_values,
                    key=f"review_{answer.question_id}",
                )
            elif question.field_type == "FILE_UPLOAD":
                st.warning("File uploads cannot be filled automatically.")
                reviewed_answers[answer.question_id] = st.text_input(
                    "Manual note",
                    value=answer.answer,
                    key=f"review_{answer.question_id}",
                )
            else:
                reviewed_answers[answer.question_id] = st.text_area(
                    "Reviewed response",
                    value=answer.answer,
                    key=f"review_{answer.question_id}",
                    max_chars=question.max_length,
                )

            st.caption(answer.reasoning)
            if answer.needs_user_input:
                st.warning("Confirm or replace this answer with verified information.")
            if st.button(
                "Regenerate this answer",
                key=f"regenerate_{answer.question_id}",
            ):
                try:
                    single_page = form_page.model_copy(
                        update={"questions": [question], "page_count": 1}
                    )
                    with st.spinner("Regenerating this answer..."):
                        regenerated = generate_answers(
                            single_page,
                            {
                                "company": company,
                                "role": role,
                                "job_description": job_description,
                            },
                        ).answers[0]
                    answer.answer = regenerated.answer
                    answer.reasoning = regenerated.reasoning
                    answer.needs_user_input = regenerated.needs_user_input
                    st.session_state.pop(f"review_{answer.question_id}", None)
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not regenerate answer: {exc}")

    if st.button("Save reviewed answers"):
        for answer in drafts.answers:
            value = reviewed_answers.get(answer.question_id, answer.answer)
            answer.answer = value if isinstance(value, str) else str(value)
            answer.needs_user_input = False
        st.session_state.form_drafts = drafts
        st.success("Reviewed answers saved for this session.")

    missing_required = [
        question.question
        for question in form_page.questions
        if question.required
        and question.fillable
        and not reviewed_answers.get(question.question_id)
    ]
    if missing_required:
        st.warning("Complete required answers: " + "; ".join(missing_required))

    fill_col, close_col = st.columns(2)
    if fill_col.button(
        "Fill reviewed answers",
        type="primary",
        disabled=bool(missing_required),
    ):
        try:
            with st.spinner("Opening the browser and filling visible questions..."):
                filled, manual = fill_google_form(form_page, reviewed_answers)
            st.success(f"Filled {len(filled)} questions. Browser left open for review.")
            if manual:
                st.warning("Manual completion required: " + "; ".join(manual))
            st.info("The final Submit button was not clicked.")
        except Exception as e:
            st.error(f"Autofill error: {e}")

    if close_col.button("Close autofill browser"):
        close_active_form_browser()
        st.success("Autofill browser closed.")
