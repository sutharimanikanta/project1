import re
from dataclasses import dataclass, replace
from typing import Any, Callable, Literal
from urllib.parse import urlsplit

from decision_schema import JobDecision
from email_schema import EmailDraft
from form_schema import DraftBatch, FormPage
from schemas import EffectiveApplicationType, Job

RouteName = Literal["EMAIL", "GOOGLE_FORM", "BOTH", "MANUAL_REVIEW"]
WorkflowName = Literal["EMAIL", "GOOGLE_FORM"]

_EMAIL_LOCAL_PATTERN = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+")
_GOOGLE_FORM_PATH_PATTERN = re.compile(
    r"^/forms/(?:u/\d+/)?d/(?:e/)?[^/]+(?:/.*)?$"
)


def validate_email_address(value: Any) -> str | None:
    """Return a normalized email address, or None when it is not usable."""
    if not isinstance(value, str):
        return None

    address = value.strip()
    if len(address) > 254 or address.count("@") != 1:
        return None

    local, domain = address.rsplit("@", 1)
    if (
        not local
        or len(local) > 64
        or not _EMAIL_LOCAL_PATTERN.fullmatch(local)
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or not domain
        or len(domain) > 253
    ):
        return None

    labels = domain.split(".")
    if len(labels) < 2 or any(
        not label
        or len(label) > 63
        or not label[0].isalnum()
        or not label[-1].isalnum()
        or any(not character.isalnum() and character != "-" for character in label)
        for label in labels
    ):
        return None
    return address


def validate_google_form_url(value: Any) -> str | None:
    """Validate a canonical or shortened Google Forms URL."""
    if not isinstance(value, str):
        return None

    url = value.strip()
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None

    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or port is not None
        or parsed.fragment
    ):
        return None

    host = parsed.hostname.lower()
    if host == "forms.gle":
        if not re.fullmatch(r"/[A-Za-z0-9_-]+/?", parsed.path):
            return None
    elif host == "docs.google.com":
        if not _GOOGLE_FORM_PATH_PATTERN.fullmatch(parsed.path):
            return None
    else:
        return None
    return url


def is_google_form_url(value: Any) -> bool:
    return validate_google_form_url(value) is not None


@dataclass(frozen=True)
class ApplicationRoute:
    job: Job
    decision: JobDecision
    route: RouteName
    effective_application_type: EffectiveApplicationType = (
        EffectiveApplicationType.MANUAL_REVIEW
    )
    application_email: str | None = None
    form_url: str | None = None
    available_workflows: tuple[WorkflowName, ...] = ()
    email_draft: EmailDraft | None = None
    form_page: FormPage | None = None
    form_drafts: DraftBatch | None = None
    messages: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


def derive_effective_application_type(
    application_email: str | None,
    form_url: str | None,
) -> EffectiveApplicationType:
    if application_email and form_url:
        return EffectiveApplicationType.BOTH
    if application_email:
        return EffectiveApplicationType.EMAIL
    if form_url:
        return EffectiveApplicationType.GOOGLE_FORM
    return EffectiveApplicationType.MANUAL_REVIEW


def classify_job_applications(job: Job) -> tuple[Job, str | None, str | None]:
    application_email = next(
        (
            address
            for raw_address in job.application_email
            for address in [validate_email_address(raw_address)]
            if address
        ),
        None,
    )
    form_url = next(
        (
            url
            for raw_url in job.application_urls
            for url in [validate_google_form_url(raw_url)]
            if url
        ),
        None,
    )
    effective_type = derive_effective_application_type(
        application_email, form_url
    )
    job.effective_application_type = effective_type
    return job, application_email, form_url


EmailWorkflow = Callable[..., EmailDraft]
FormExtractionWorkflow = Callable[[str], FormPage]
AnswerGenerationWorkflow = Callable[[FormPage, dict[str, Any]], DraftBatch]
RememberedAnswerProvider = Callable[[str, dict[str, Any]], list[dict[str, Any]]]


@dataclass
class ApplicationRouter:
    """Classify approved jobs and prepare their existing application workflows."""

    email_workflow: EmailWorkflow | None = None
    form_extraction_workflow: FormExtractionWorkflow | None = None
    answer_generation_workflow: AnswerGenerationWorkflow | None = None
    remembered_answer_provider: RememberedAnswerProvider | None = None

    def route(
        self,
        job: Job,
        decision: JobDecision,
        *,
        prepare: bool = True,
    ) -> ApplicationRoute:
        if decision.decision != "APPLY":
            return ApplicationRoute(
                job=job,
                decision=decision,
                route="MANUAL_REVIEW",
                messages=("The job decision is not APPLY; routing was not approved.",),
            )

        result = self.categorize(job, decision)

        if not prepare or result.route in {"BOTH", "MANUAL_REVIEW"}:
            return result
        workflow: WorkflowName = (
            "EMAIL" if result.route == "EMAIL" else "GOOGLE_FORM"
        )
        return self.prepare(result, workflow)

    def categorize(
        self, job: Job, decision: JobDecision
    ) -> ApplicationRoute:
        """Classify available application methods without preparing content."""
        job, application_email, form_url = classify_job_applications(job)
        effective_type = job.effective_application_type
        available: tuple[WorkflowName, ...] = ()
        if application_email:
            available += ("EMAIL",)
        if form_url:
            available += ("GOOGLE_FORM",)

        route_name = self._classify_route(effective_type)
        messages = self._route_messages(effective_type)
        return ApplicationRoute(
            job=job,
            decision=decision,
            route=route_name,
            effective_application_type=effective_type,
            application_email=application_email,
            form_url=form_url,
            available_workflows=available,
            messages=tuple(messages),
        )

    def prepare(
        self, routed: ApplicationRoute, workflow: WorkflowName
    ) -> ApplicationRoute:
        if workflow not in routed.available_workflows:
            return replace(
                routed,
                errors=routed.errors
                + (f"{workflow} is not available for this job.",),
            )
        try:
            if workflow == "EMAIL":
                return self._prepare_email(routed)
            return self._prepare_form(routed)
        except Exception as exc:
            message = f"{workflow} workflow failed: {exc}"
            errors = routed.errors + (message,)
            if routed.route == "BOTH":
                return replace(routed, errors=errors)
            return replace(
                routed,
                route="MANUAL_REVIEW",
                messages=routed.messages
                + ("The workflow requires manual review after an error.",),
                errors=errors,
            )

    def route_batch(
        self,
        jobs: list[Job],
        decisions: list[JobDecision],
        *,
        prepare: bool = True,
    ) -> list[ApplicationRoute]:
        if len(jobs) != len(decisions):
            raise ValueError("Job and decision counts must match")

        return [
            self._route_safely(job, decision, prepare=prepare)
            for job, decision in zip(jobs, decisions)
        ]

    def _route_safely(
        self, job: Job, decision: JobDecision, *, prepare: bool
    ) -> ApplicationRoute:
        try:
            return self.route(job, decision, prepare=prepare)
        except Exception as exc:
            return ApplicationRoute(
                job=job,
                decision=decision,
                route="MANUAL_REVIEW",
                errors=(f"Routing failed: {exc}",),
            )

    def _classify_route(
        self,
        application_type: EffectiveApplicationType,
    ) -> RouteName:
        if application_type == EffectiveApplicationType.BOTH:
            return "BOTH"
        if application_type == EffectiveApplicationType.EMAIL:
            return "EMAIL"
        if application_type == EffectiveApplicationType.GOOGLE_FORM:
            return "GOOGLE_FORM"
        return "MANUAL_REVIEW"

    @staticmethod
    def _route_messages(
        application_type: EffectiveApplicationType,
    ) -> list[str]:
        if application_type == EffectiveApplicationType.MANUAL_REVIEW:
            return ["No valid supported application method is available."]
        return []

    def _prepare_email(self, routed: ApplicationRoute) -> ApplicationRoute:
        if routed.email_draft is not None:
            return routed
        workflow = self.email_workflow
        if workflow is None:
            from email_generator import generate_email

            workflow = generate_email
        draft = workflow(
            routed.job,
            application_email=routed.application_email,
        )
        return replace(routed, email_draft=draft)

    def _prepare_form(self, routed: ApplicationRoute) -> ApplicationRoute:
        if routed.form_page is not None and routed.form_drafts is not None:
            return routed
        extract = self.form_extraction_workflow
        generate = self.answer_generation_workflow
        if extract is None:
            from form_extractor import extract_google_form

            extract = extract_google_form
        if generate is None:
            from answer_generator import generate_answers

            generate = generate_answers
        if not routed.form_url:
            raise ValueError("A valid Google Forms URL is required")
        form_page = extract(routed.form_url)
        job_data = routed.job.model_dump(mode="json")
        if self.remembered_answer_provider is None:
            drafts = generate(form_page, job_data)
        else:
            remembered_answers = []
            for question in form_page.questions:
                remembered_answers.extend(
                    self.remembered_answer_provider(question.question, job_data)
                )
            drafts = generate(
                form_page,
                job_data,
                remembered_answers=list(
                    {
                        (item["question"], item["answer"]): item
                        for item in remembered_answers
                    }.values()
                ),
            )
        return replace(routed, form_page=form_page, form_drafts=drafts)


def route_application(
    job: Job,
    decision: JobDecision,
    *,
    prepare: bool = True,
) -> ApplicationRoute:
    """Route one approved job using the default existing workflows."""
    return ApplicationRouter().route(job, decision, prepare=prepare)


def route_applications(
    jobs: list[Job],
    decisions: list[JobDecision],
    *,
    prepare: bool = True,
) -> list[ApplicationRoute]:
    """Route a batch while isolating errors to individual jobs."""
    return ApplicationRouter().route_batch(jobs, decisions, prepare=prepare)
