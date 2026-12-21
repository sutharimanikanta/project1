from collections.abc import Callable
from dataclasses import dataclass, field

from application_router import ApplicationRoute, ApplicationRouter
from application_tracker import ApplicationRecord, ApplicationTracker
from decision_agent import evaluate_jobs
from decision_schema import DecisionBatch
from job_filter import check_job
from parser import parse_jobs
from schemas import Job, JobBatch

Parser = Callable[[str], JobBatch]
DecisionEvaluator = Callable[[JobBatch], DecisionBatch]


@dataclass
class WorkflowOrchestrator:
    tracker: ApplicationTracker
    router: ApplicationRouter
    parser: Parser = parse_jobs
    decision_evaluator: DecisionEvaluator = evaluate_jobs
    last_parse_report: dict = field(default_factory=dict)

    def process_text(
        self, raw_text: str, batch_id: str | None = None
    ) -> list[ApplicationRecord]:
        batch = self.parser(raw_text)
        self.last_parse_report = {
            "identified": batch.identified_job_count,
            "extracted": batch.extracted_job_count,
            "failed": batch.failed_job_count,
            "duplicates": batch.duplicate_job_count,
            "failures": list(batch.extraction_failures),
        }
        return self.process_batch(batch, batch_id=batch_id)

    def process_batch(
        self, batch: JobBatch, batch_id: str | None = None
    ) -> list[ApplicationRecord]:
        results: list[ApplicationRecord] = []
        for job in batch.jobs:
            results.append(self._process_job(job, batch_id=batch_id))
        return results

    def select_for_preparation(
        self, record: ApplicationRecord
    ) -> ApplicationRecord:
        if record.decision is None:
            raise ValueError("This job has not been evaluated")
        if record.decision.decision == "REJECT":
            raise ValueError("Rejected jobs cannot be selected for preparation")
        existing = self.tracker.find_duplicate(record.job)
        if existing is not None:
            if existing.application_status != "SUBMITTED" and (
                record.batch_id
                and existing.batch_id != record.batch_id
            ):
                existing.batch_id = record.batch_id
                existing = self.tracker.save(existing)
            return existing.model_copy(update={"is_duplicate": True})
        selected = record.model_copy(deep=True, update={"is_duplicate": False})
        if selected.application_status == "FILTERED":
            raise ValueError("Filtered jobs cannot be selected for preparation")
        if selected.application_status not in {
            "AWAITING_APPROVAL",
            "AWAITING_METHOD",
        }:
            selected.application_status = "AWAITING_APPROVAL"
            selected.preparation_status = "AWAITING_APPROVAL"
        return self.tracker.save(selected)

    def approve_and_prepare(
        self,
        job_id: str,
        selected_method: str | None = None,
    ) -> ApplicationRecord:
        record = self._require_record(job_id)
        if record.decision is None:
            raise ValueError("This job has not been evaluated")
        if record.decision.decision == "REJECT":
            record.application_status = "REJECTED"
            return self.tracker.save(record)
        if record.route == "BOTH" and selected_method is None:
            record.application_status = "AWAITING_METHOD"
            return self.tracker.save(record)

        method = selected_method
        if method is None:
            if record.route == "EMAIL":
                method = "EMAIL"
            elif record.route == "GOOGLE_FORM":
                method = "GOOGLE_FORM"
            else:
                record.application_status = "MANUAL_REVIEW"
                return self.tracker.save(record)

        if method not in record.available_workflows:
            raise ValueError(f"{method} is not available for this job")
        if record.selected_application_method == method:
            if record.email_draft is not None and method == "EMAIL":
                return record
            if (
                record.form_page is not None
                and record.form_drafts is not None
                and method == "GOOGLE_FORM"
            ):
                return record

        route = self._route_from_record(record)
        prepared = self.router.prepare(route, method)
        return self._save_prepared(record, prepared, method)

    def resume(self, job_id: str) -> ApplicationRecord:
        return self._require_record(job_id)

    def list_applications(self) -> list[ApplicationRecord]:
        return self.tracker.list_records()

    def list_incomplete(self) -> list[ApplicationRecord]:
        return self.tracker.list_incomplete()

    def _process_job(self, job: Job, batch_id: str | None = None) -> ApplicationRecord:
        record = ApplicationRecord.from_job(job)
        record.batch_id = batch_id
        filter_result = check_job(job)
        if not filter_result["passed"]:
            record.filter_reasons = list(filter_result["reasons"])
            record.application_status = "FILTERED"
            record.preparation_status = "NOT_STARTED"
            return record

        record.application_status = "EVALUATED"
        try:
            decision_batch = self.decision_evaluator(JobBatch(jobs=[job]))
            if len(decision_batch.decisions) != 1:
                raise ValueError("Decision count does not match job count")
            decision = decision_batch.decisions[0]
            if (
                job.company
                and decision.company.strip().casefold()
                != job.company.strip().casefold()
            ) or (
                job.role
                and decision.role.strip().casefold() != job.role.strip().casefold()
            ):
                raise ValueError(
                    "Decision company or role does not match the evaluated job"
                )
            record.decision = decision
            routed = self.router.categorize(job, decision)
            self._apply_route(record, routed)
            if decision.decision == "REJECT":
                record.application_status = "REJECTED"
            elif routed.route == "MANUAL_REVIEW":
                record.application_status = "MANUAL_REVIEW"
            else:
                record.application_status = "AWAITING_APPROVAL"
                record.preparation_status = "AWAITING_APPROVAL"
        except Exception as exc:
            record.application_status = "EVALUATION_FAILED"
            record.preparation_status = "FAILED"
            record.error_details = [f"Evaluation failed: {exc}"]
        return record

    def _route_from_record(self, record: ApplicationRecord) -> ApplicationRoute:
        if record.decision is None:
            raise ValueError("Cannot prepare a job without a decision")
        route = record.route
        if route == "MANUAL_REVIEW" and record.preparation_status == "FAILED":
            workflows = set(record.available_workflows)
            if workflows == {"EMAIL", "GOOGLE_FORM"}:
                route = "BOTH"
            elif len(workflows) == 1:
                route = next(iter(workflows))
        return ApplicationRoute(
            job=record.job,
            decision=record.decision,
            route=route,
            effective_application_type=record.effective_application_type,
            application_email=record.application_email,
            form_url=record.form_url,
            available_workflows=tuple(record.available_workflows),
            email_draft=record.email_draft,
            form_page=record.form_page,
            form_drafts=record.form_drafts,
            messages=tuple(record.messages),
            errors=(),
        )

    def _save_prepared(
        self,
        record: ApplicationRecord,
        routed: ApplicationRoute,
        method: str,
    ) -> ApplicationRecord:
        original_route = record.route
        self._apply_route(record, routed)
        record.selected_application_method = (
            "EMAIL" if method == "EMAIL" else "GOOGLE_FORM"
        )
        if routed.errors:
            record.route = original_route
            record.preparation_status = "FAILED"
            record.application_status = "MANUAL_REVIEW"
        else:
            record.preparation_status = "PREPARED"
            record.application_status = "PREPARED"
        return self.tracker.save(record)

    @staticmethod
    def _apply_route(
        record: ApplicationRecord, routed: ApplicationRoute
    ) -> None:
        record.job = routed.job
        record.route = routed.route
        record.effective_application_type = routed.effective_application_type
        record.available_workflows = list(routed.available_workflows)
        record.application_email = routed.application_email
        record.form_url = routed.form_url
        record.email_draft = routed.email_draft
        record.form_page = routed.form_page
        record.form_drafts = routed.form_drafts
        record.messages = list(dict.fromkeys(routed.messages))
        record.error_details = list(dict.fromkeys(routed.errors))

    def _require_record(self, job_id: str) -> ApplicationRecord:
        record = self.tracker.get(job_id)
        if record is None:
            raise KeyError(f"Unknown job ID: {job_id}")
        return record
