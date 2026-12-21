import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import load_dotenv
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright

from application_router import validate_google_form_url
from form_schema import FormPage, FormQuestion

PROJECT_DIR = Path(__file__).resolve().parent
PROFILE_DIR = PROJECT_DIR / "browser_data" / "google_profile"
DEBUG_DIR = PROJECT_DIR / "debug" / "google_forms"
SCHEMA_VARIABLE = "FB_PUBLIC_LOAD_DATA_"
SECTION_TYPE = 8

FIELD_TYPES = {
    0: "TEXT",
    1: "LONG_TEXT",
    2: "RADIO",
    3: "DROPDOWN",
    4: "CHECKBOX",
    5: "LINEAR_SCALE",
    7: "GRID",
    9: "DATE",
    10: "TIME",
    13: "FILE_UPLOAD",
}

_active_playwright = None
_active_browser_session = None
_active_browser_owner = None
_manual_sign_in_process: subprocess.Popen | None = None


class GoogleAuthenticationRequiredError(RuntimeError):
    pass


class GooglePermissionDeniedError(RuntimeError):
    pass


class GoogleNetworkError(RuntimeError):
    pass


class GoogleBrowserError(RuntimeError):
    pass


class GoogleBrowserRejectedError(RuntimeError):
    pass


class GoogleAuthenticationState(str, Enum):
    AUTHENTICATED = "AUTHENTICATED"
    SIGN_IN_REQUIRED = "SIGN_IN_REQUIRED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    NETWORK_ERROR = "NETWORK_ERROR"
    BROWSER_REJECTED = "BROWSER_REJECTED"


@dataclass(frozen=True)
class GoogleAuthenticationResult:
    state: GoogleAuthenticationState
    message: str

    @property
    def authenticated(self) -> bool:
        return self.state == GoogleAuthenticationState.AUTHENTICATED


def _browser_launch_options() -> dict[str, Any]:
    """Prefer a locally installed browser accepted by Google for sign-in."""
    load_dotenv(PROJECT_DIR / ".env")
    configured_channel = os.getenv("JOB_BROWSER_CHANNEL", "").strip().lower()
    channel = configured_channel or "chrome"
    if channel not in {"chrome", "msedge", "chromium"}:
        raise RuntimeError(
            "JOB_BROWSER_CHANNEL must be 'chrome', 'msedge', or 'chromium'"
        )

    executable = os.getenv("JOB_BROWSER_EXECUTABLE", "").strip()
    if executable:
        path = Path(executable).expanduser()
        if not path.is_file():
            raise RuntimeError(
                f"Configured browser executable does not exist: {path}"
            )
        return {"executable_path": str(path)}

    candidates = {
        "chrome": [
            Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        ],
        "msedge": [
            Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
        ],
        "chromium": [],
    }
    for candidate in candidates[channel]:
        if candidate.is_file():
            return {"executable_path": str(candidate)}

    if channel == "chromium" or not configured_channel:
        if not configured_channel:
            for candidate in candidates["msedge"]:
                if candidate.is_file():
                    return {"executable_path": str(candidate)}
        return {}
    return {"channel": channel}


def _launch_persistent_browser(playwright, **kwargs):
    options = {
        **kwargs,
        **_browser_launch_options(),
        "ignore_default_args": ["--no-sandbox"],
    }
    try:
        return playwright.chromium.launch_persistent_context(**options)
    except Exception as exc:
        configured_channel = (
            os.getenv("JOB_BROWSER_CHANNEL", "chromium").strip().lower()
        )
        if configured_channel == "chrome" and not os.getenv("JOB_BROWSER_EXECUTABLE"):
            edge_candidates = [
                Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft/Edge/Application/msedge.exe",
                Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft/Edge/Application/msedge.exe",
                Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
            ]
            for edge in edge_candidates:
                if edge.is_file():
                    try:
                        return playwright.chromium.launch_persistent_context(
                            **kwargs,
                            executable_path=str(edge),
                            ignore_default_args=["--no-sandbox"],
                        )
                    except Exception:
                        break
        if options.get("channel") not in {"chrome", "msedge"}:
            raise
        raise RuntimeError(
            "The installed Chrome/Edge browser could not be launched by Playwright. "
            "Set JOB_BROWSER_EXECUTABLE in .env to the full browser path, or close "
            "all instances using the same persistent profile and retry."
        ) from exc


def _is_google_sign_in_page(page: Page) -> bool:
    parsed_url = urlsplit(page.url)
    path = parsed_url.path.casefold()
    try:
        title = page.title().casefold()
        body = page.locator("body").inner_text(timeout=1000).casefold()
    except Exception:
        title = ""
        body = ""
    login_markers = (
        "sign in - google accounts" in title
        or "to continue to google forms" in body
        or "sign in to fill out this form" in body
        or "you must sign in to view this form" in body
        or "email or phone" in body
        or "enter your password" in body
    )
    accounts_path = (
        parsed_url.hostname == "accounts.google.com"
        and (
            "/signin" in path
            or "/servicelogin" in path
            or "/accountchooser" in path
            or "/challenge" in path
        )
    )
    return login_markers or accounts_path


def _authentication_result(page: Page) -> GoogleAuthenticationResult:
    try:
        body = page.locator("body").inner_text(timeout=2000).casefold()
        title = page.title().casefold()
    except Exception:
        body = ""
        title = ""
    browser_restriction_markers = (
        "couldn’t sign you in",
        "couldn't sign you in",
        "browser or app may not be secure",
        "trying to sign in from a browser or app that doesn't allow",
        "trying a different browser",
    )
    if any(
        marker in body or marker in title for marker in browser_restriction_markers
    ):
        return GoogleAuthenticationResult(
            GoogleAuthenticationState.BROWSER_REJECTED,
            "Google rejected this browser as unsupported or insecure for sign-in. "
            "Set JOB_BROWSER_CHANNEL to chrome or msedge and restart Streamlit.",
        )
    if _is_google_sign_in_page(page):
        return GoogleAuthenticationResult(
            GoogleAuthenticationState.SIGN_IN_REQUIRED,
            "Google sign-in is required. Complete sign-in in the persistent browser.",
        )
    if not body and not title:
        return GoogleAuthenticationResult(
            GoogleAuthenticationState.NETWORK_ERROR,
            "The Google page could not be read after navigation.",
        )

    restriction_markers = (
        "you need permission",
        "request access",
        "access denied",
        "not allowed to view",
        "requires permission",
    )
    network_markers = (
        "this site can’t be reached",
        "this site can't be reached",
        "err_internet_disconnected",
        "err_name_not_resolved",
        "err_connection",
        "network error",
    )
    if any(marker in body for marker in restriction_markers):
        return GoogleAuthenticationResult(
            GoogleAuthenticationState.PERMISSION_DENIED,
            "The signed-in Google account does not have permission to access this form.",
        )
    if any(marker in body or marker in title for marker in network_markers):
        return GoogleAuthenticationResult(
            GoogleAuthenticationState.NETWORK_ERROR,
            "The Google page could not be reached because of a network error.",
        )

    parsed = urlsplit(page.url)
    authenticated = (
        parsed.hostname in {"docs.google.com", "accounts.google.com"}
        and bool(parsed.path)
    )
    return GoogleAuthenticationResult(
        (
            GoogleAuthenticationState.AUTHENTICATED
            if authenticated
            else GoogleAuthenticationState.NETWORK_ERROR
        ),
        (
            "Google authentication verified."
            if authenticated
            else "Navigation did not reach a recognized Google page."
        ),
    )


def _wait_for_google_form_access(page: Page, timeout: int = 30000) -> None:
    if not _is_google_sign_in_page(page):
        result = _authentication_result(page)
        if result.state == GoogleAuthenticationState.PERMISSION_DENIED:
            raise GooglePermissionDeniedError(result.message)
        if result.state == GoogleAuthenticationState.NETWORK_ERROR:
            raise GoogleNetworkError(result.message)
        if result.state == GoogleAuthenticationState.BROWSER_REJECTED:
            raise GoogleBrowserRejectedError(result.message)
        return
    try:
        page.wait_for_url(
            re.compile(r".*docs\.google\.com/forms/.*"), timeout=timeout
        )
    except PlaywrightTimeoutError as exc:
        raise GoogleAuthenticationRequiredError(
            "Google authentication is required. Sign in to the persistent "
            "Playwright profile using 'Open persistent Google sign-in browser', "
            "then retry after the form loads."
        ) from exc
    result = _authentication_result(page)
    if result.state == GoogleAuthenticationState.BROWSER_REJECTED:
        raise GoogleBrowserRejectedError(result.message)
    if _is_google_sign_in_page(page):
        raise GoogleAuthenticationRequiredError(
            "Google authentication did not complete. Sign in to the persistent "
            "Playwright profile using 'Open persistent Google sign-in browser' "
            "and retry."
        )


class _PersistentBrowserOwner:
    """Own one Playwright context on a stable thread for Streamlit reruns."""

    def __init__(self) -> None:
        self._requests = queue.Queue()
        self._ready = threading.Event()
        self._startup_error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run,
            name="google-forms-playwright",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=60)
        if self._startup_error is not None:
            raise RuntimeError("Could not start the persistent browser") from (
                self._startup_error
            )
        if not self._ready.is_set() or not self._thread.is_alive():
            raise RuntimeError("Persistent browser startup timed out")

    def _run(self) -> None:
        playwright = None
        context = None
        try:
            playwright = sync_playwright().start()
            context = _launch_persistent_browser(
                playwright,
                user_data_dir=str(PROFILE_DIR),
                headless=False,
                viewport={"width": 1366, "height": 900},
                accept_downloads=True,
            )
            self._ready.set()
            while True:
                operation = self._requests.get()
                if operation is None:
                    break
                callback, completed, result = operation
                try:
                    result["value"] = callback(context)
                except BaseException as exc:
                    result["error"] = exc
                finally:
                    completed.set()
        except BaseException as exc:
            self._startup_error = exc
            self._ready.set()
        finally:
            if context is not None:
                context.close()
            if playwright is not None:
                playwright.stop()

    def call(self, callback):
        if not self._thread.is_alive():
            raise RuntimeError("The persistent browser is no longer running")
        completed = threading.Event()
        result: dict[str, Any] = {}
        self._requests.put((callback, completed, result))
        completed.wait()
        if "error" in result:
            raise result["error"]
        return result.get("value")

    def close(self) -> None:
        if self._thread.is_alive():
            self._requests.put(None)
            self._thread.join(timeout=15)
        if self._thread.is_alive():
            raise RuntimeError("The persistent browser did not close cleanly")


def _start_persistent_browser_owner() -> _PersistentBrowserOwner:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    return _PersistentBrowserOwner()


def open_google_sign_in_browser() -> str:
    """Open normal installed Chrome/Edge for user-controlled Google sign-in."""
    global _manual_sign_in_process
    close_active_form_browser()
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    options = _browser_launch_options()
    executable = options.get("executable_path")
    if not executable and options.get("channel"):
        executable = options["channel"]
    if not executable:
        raise GoogleBrowserRejectedError(
            "Normal-browser sign-in requires installed Google Chrome or Microsoft "
            "Edge. Set JOB_BROWSER_EXECUTABLE to chrome.exe or msedge.exe."
        )

    _manual_sign_in_process = subprocess.Popen(
        [
            executable,
            f"--user-data-dir={PROFILE_DIR}",
            "--no-first-run",
            "--no-default-browser-check",
            "--new-window",
            "https://accounts.google.com/",
        ],
        close_fds=True,
    )
    return "https://accounts.google.com/"


def finish_google_sign_in() -> bool:
    """Confirm the normal sign-in browser was closed so its profile is persisted."""
    global _manual_sign_in_process
    if _manual_sign_in_process is None:
        return False
    if _manual_sign_in_process.poll() is None:
        return False
    _manual_sign_in_process = None
    return True


def verify_google_authentication(url: str) -> GoogleAuthenticationResult:
    """Verify access with the same persistent profile used for sign-in and forms."""
    global _active_browser_owner
    validated_url = validate_google_form_url(url)
    if not validated_url:
        raise ValueError("Please provide a Google Forms URL")
    if _active_browser_owner is None:
        _active_browser_owner = _start_persistent_browser_owner()

    def verify(context):
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(validated_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1500)
        except PlaywrightTimeoutError as exc:
            raise GoogleNetworkError(
                "Google Forms did not load within 60 seconds. Check the network and retry."
            ) from exc
        return _authentication_result(page)

    try:
        return _active_browser_owner.call(verify)
    except (
        GoogleAuthenticationRequiredError,
        GooglePermissionDeniedError,
        GoogleNetworkError,
        GoogleBrowserRejectedError,
    ):
        raise
    except BaseException as exc:
        close_active_form_browser()
        raise GoogleBrowserError(
            "The persistent Google browser stopped unexpectedly. Retry verification."
        ) from exc


def extract_fb_public_load_data(html: str) -> list[Any]:
    """Extract and decode Google Forms' JSON bootstrap variable."""
    variable_at = html.find(SCHEMA_VARIABLE)
    if variable_at < 0:
        raise ValueError(f"{SCHEMA_VARIABLE} was not found in the form HTML")

    assignment_at = html.find("=", variable_at + len(SCHEMA_VARIABLE))
    if assignment_at < 0:
        raise ValueError(f"Invalid {SCHEMA_VARIABLE} assignment")

    decoder = json.JSONDecoder()
    _, end_of_whitespace = re.match(
        r"\s*", html[assignment_at + 1 :]
    ).span()
    value_at = assignment_at + 1 + end_of_whitespace
    try:
        data, _ = decoder.raw_decode(html[value_at:])
    except json.JSONDecodeError as exc:
        raise ValueError(f"Could not decode {SCHEMA_VARIABLE}: {exc}") from exc

    if not isinstance(data, list):
        raise ValueError(f"{SCHEMA_VARIABLE} did not contain a JSON array")
    return data


def _entry_items(form_data: list[Any]) -> list[list[Any]]:
    try:
        entries = form_data[1][1]
    except (IndexError, TypeError) as exc:
        raise ValueError("Google Forms schema has no question entries") from exc
    if not isinstance(entries, list):
        raise ValueError("Google Forms question entries are invalid")
    return entries


def _split_pages(
    entries: list[list[Any]],
) -> tuple[list[list[list[Any]]], dict[int, int]]:
    pages: list[list[list[Any]]] = [[]]
    page_ids: dict[int, int] = {}

    for entry in entries:
        if len(entry) < 4:
            continue
        if entry[3] == SECTION_TYPE:
            if pages[-1]:
                pages.append([])
            page_ids[int(entry[0])] = len(pages) - 1
        pages[-1].append(entry)

    if len(pages) > 1 and not pages[0]:
        pages.pop(0)
        page_ids = {page_id: index - 1 for page_id, index in page_ids.items()}
    return pages, page_ids


def _clean_option(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def parse_google_form_schema(
    form_data: list[Any], form_url: str | None = None
) -> FormPage:
    """Parse a Google Forms bootstrap payload into the existing schema."""
    entries = _entry_items(form_data)
    pages, page_ids = _split_pages(entries)
    default_next_pages: dict[int, int] = {}
    questions: list[FormQuestion] = []

    for page_index, page in enumerate(pages):
        next_page = page_index + 1 if page_index + 1 < len(pages) else -1
        for entry in page:
            if len(entry) > 3 and entry[3] == SECTION_TYPE:
                section_id = entry[0]
                destination = entry[5] if len(entry) > 5 else None
                if destination == section_id:
                    next_page = -1
                elif isinstance(destination, int) and destination > 0:
                    next_page = page_ids.get(destination, next_page)
                break
        default_next_pages[page_index] = next_page

        section_name = (
            str(page[0][1]).strip()
            if page and len(page[0]) > 3 and page[0][3] == SECTION_TYPE
            else None
        )
        for entry in page:
            if len(entry) < 5 or entry[3] == SECTION_TYPE:
                continue
            question_name = _clean_option(entry[1]) or section_name or "Question"
            type_id = entry[3] if isinstance(entry[3], int) else -1
            field_type = FIELD_TYPES.get(type_id, "UNKNOWN")
            sub_entries = entry[4] if isinstance(entry[4], list) else []

            for sub_index, sub_entry in enumerate(sub_entries, 1):
                if not isinstance(sub_entry, list) or not sub_entry:
                    continue
                row_labels = (
                    [_clean_option(part) for part in sub_entry[3]]
                    if len(sub_entry) > 3 and isinstance(sub_entry[3], list)
                    else []
                )
                row_labels = [part for part in row_labels if part]
                row_name = " - ".join(row_labels)
                display_name = (
                    f"{question_name} - {row_name}" if row_name else question_name
                )
                entry_id = str(sub_entry[0])
                multiple_selection = bool(
                    len(sub_entry) > 11
                    and isinstance(sub_entry[11], list)
                    and sub_entry[11]
                    and sub_entry[11][0] == 1
                )
                required = (
                    len(sub_entry) > 2
                    and (sub_entry[2] == 1 or sub_entry[2] is True)
                )
                options_data = (
                    sub_entry[1]
                    if len(sub_entry) > 1 and isinstance(sub_entry[1], list)
                    else []
                )
                options = [
                    option
                    for option_item in options_data
                    if isinstance(option_item, list)
                    and option_item
                    for option in [_clean_option(option_item[0])]
                    if option
                ]
                next_page_by_option: dict[str, int] = {}
                for option_item in options_data:
                    if (
                        not isinstance(option_item, list)
                        or not option_item
                        or len(option_item) < 3
                        or option_item[2] is None
                    ):
                        continue
                    option = _clean_option(option_item[0])
                    if not option:
                        continue
                    destination = option_item[2]
                    if isinstance(destination, int):
                        next_page_by_option[option] = (
                            -1
                            if destination <= 0
                            else page_ids.get(destination, -1)
                        )

                question_id = f"entry.{entry_id}"
                questions.append(
                    FormQuestion(
                        question_id=question_id,
                        entry_id=entry_id,
                        question=display_name,
                        field_type=field_type,
                        required=required,
                        options=options,
                        page_number=page_index + 1,
                        page_id=(
                            int(page[0][0])
                            if page
                            and len(page[0]) > 3
                            and page[0][3] == SECTION_TYPE
                            else None
                        ),
                        next_page_by_option=next_page_by_option,
                        fillable=field_type != "FILE_UPLOAD",
                        multiple_selection=multiple_selection,
                        row_label=row_name or None,
                    )
                )

    try:
        collect_email = form_data[1][10][6] > 1
    except (IndexError, TypeError):
        collect_email = False
    if collect_email:
        questions.insert(
            0,
            FormQuestion(
                question_id="emailAddress",
                entry_id="emailAddress",
                question="Email address",
                field_type="TEXT",
                required=True,
                page_number=1,
                fillable=True,
            ),
        )

    if not questions:
        raise ValueError("No questions were found in the Google Forms schema")

    return FormPage(
        page_number=1,
        questions=questions,
        page_count=len(pages),
        default_next_pages=default_next_pages,
        form_url=form_url,
    )


def _extract_with_accessibility(page: Page, form_url: str) -> FormPage:
    """Fallback for dynamic forms that do not expose a usable bootstrap schema."""
    questions: list[FormQuestion] = []
    controls = page.get_by_role("textbox")
    radio_controls = page.get_by_role("radio")
    checkbox_controls = page.get_by_role("checkbox")
    combobox_controls = page.get_by_role("combobox")

    seen: set[tuple[str, str]] = set()
    for index, locator, field_type in (
        *[(i, controls.nth(i), "TEXT") for i in range(controls.count())],
        *[(i, radio_controls.nth(i), "RADIO") for i in range(radio_controls.count())],
        *[
            (i, checkbox_controls.nth(i), "CHECKBOX")
            for i in range(checkbox_controls.count())
        ],
        *[
            (i, combobox_controls.nth(i), "DROPDOWN")
            for i in range(combobox_controls.count())
        ],
    ):
        label = locator.get_attribute("aria-label") or ""
        name = locator.get_attribute("name") or ""
        question = label.strip() or locator.evaluate(
            """
            element => {
                const tag = element.tagName.toLowerCase();
                if (tag === "input" || tag === "textarea" || tag === "select") {
                    return element.value || "";
                }
                return element.textContent || "";
            }
            """
        ).strip()
        if not question or (name, question) in seen:
            continue
        seen.add((name, question))
        entry_id = name.removeprefix("entry.") or f"dom_{index + 1}"
        questions.append(
            FormQuestion(
                question_id=name or f"dom_{index + 1}",
                entry_id=entry_id if name else None,
                question=question,
                field_type=field_type,
                required=locator.get_attribute("aria-required") == "true",
                fillable=bool(name),
            )
        )

    if not questions:
        raise ValueError("Neither schema nor accessibility fallback found questions")
    return FormPage(
        page_number=1,
        questions=questions,
        form_url=form_url,
    )


def extract_google_form(url: str) -> FormPage:
    validated_url = validate_google_form_url(url)
    if not validated_url:
        raise ValueError("Please provide a Google Forms URL")
    url = validated_url

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    close_active_form_browser()

    with sync_playwright() as p:
        context = _launch_persistent_browser(
            p,
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1366, "height": 900},
            accept_downloads=True,
        )

        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(5000)
            _wait_for_google_form_access(page)
            page.wait_for_timeout(3000)
            try:
                form_data = extract_fb_public_load_data(page.content())
                return parse_google_form_schema(form_data, page.url)
            except ValueError:
                return _extract_with_accessibility(page, page.url)
        finally:
            context.close()


def _value_list(value: str | list[str]) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if value.lstrip().startswith("["):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    if len(lines) > 1:
        return lines
    return [part.strip() for part in value.split(",") if part.strip()]


def _question_scope(page: Page, question: FormQuestion):
    if question.entry_id:
        scoped = page.locator(f'[data-params*="{question.entry_id}"]')
        if scoped.count():
            return scoped.first
    return page


def _first_visible(locator):
    for candidate in locator.all():
        if candidate.is_visible():
            return candidate
    return None


def _question_is_visible(page: Page, question: FormQuestion) -> bool:
    if question.entry_id == "emailAddress":
        return _first_visible(page.locator('input[type="email"]')) is not None

    if question.entry_id:
        scoped = page.locator(f'[data-params*="{question.entry_id}"]')
        if scoped.count():
            scope = scoped.first
        else:
            named = page.locator(f'[name="entry.{question.entry_id}"]')
            named_controls = [
                control
                for control in named.all()
                if control.is_visible()
            ]
            return bool(named_controls)
    else:
        scope = page
    control_types = (
        'input:not([type="hidden"]), textarea, [role="listbox"], '
        '[role="radio"], [role="checkbox"]'
    )
    return _first_visible(scope.locator(control_types)) is not None


def _click_labeled_control(
    page: Page, question: FormQuestion, option: str, role: str
) -> bool:
    scope = _question_scope(page, question)
    option_control = scope.get_by_role(role, name=option, exact=True)
    visible_control = _first_visible(option_control)
    if visible_control is not None:
        visible_control.click()
        return True
    if question.field_type == "GRID" and question.row_label:
        grid_name = f"{option}, response for {question.row_label}"
        visible_control = _first_visible(
            scope.get_by_role(role, name=grid_name, exact=True)
        )
        if visible_control is not None:
            visible_control.click()
            return True
    return False


def _visible_dropdown_option(dropdown, expected: str):
    for candidate in dropdown.get_by_role("option").all():
        matches = (
            candidate.get_attribute("data-value") == expected
            or (candidate.inner_text() or "").strip() == expected
        )
        if matches and candidate.is_visible():
            try:
                if candidate.is_enabled() and candidate.bounding_box() is not None:
                    return candidate
            except Exception:
                return None
    return None


def _dropdown_verification(
    page: Page, dropdown, expected: str, hidden_name: str
) -> tuple[bool, str]:
    selected_option = None
    for candidate in dropdown.get_by_role("option").all():
        if candidate.get_attribute("aria-selected") == "true":
            if (
                candidate.get_attribute("data-value") == expected
                or (candidate.inner_text() or "").strip() == expected
            ):
                selected_option = candidate
                break

    displayed = (
        selected_option is not None
        and selected_option.is_visible()
        and dropdown.get_attribute("aria-expanded") == "false"
    )
    hidden_value = None
    hidden = page.locator(f'[name="{hidden_name}"]')
    if hidden.count():
        hidden_value = hidden.first.input_value()

    hidden_matches = hidden_value is None or hidden_value == expected
    if selected_option is not None and displayed and hidden_matches:
        return True, "selected option and displayed value verified"
    return False, (
        f"selected_option={selected_option is not None}, displayed={displayed}, "
        f"hidden_value={hidden_value!r}"
    )


def _capture_dropdown_failure(
    page: Page, question: FormQuestion, expected: str, available: list[str]
) -> str:
    DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    screenshot_path = DEBUG_DIR / f"dropdown-{question.entry_id}-{timestamp}.png"
    page.screenshot(path=str(screenshot_path), full_page=True)
    logging.error(
        "Dropdown selection failed: question_id=%s expected=%r available=%s "
        "screenshot=%s",
        question.question_id,
        expected,
        available,
        screenshot_path,
    )
    return str(screenshot_path)


def _select_dropdown(
    page: Page, question: FormQuestion, dropdown, expected: str, hidden_name: str
) -> None:
    dropdown.click()
    deadline = time.monotonic() + 2.0
    option = None
    while time.monotonic() < deadline:
        option = _visible_dropdown_option(dropdown, expected)
        if option is not None:
            break
        page.wait_for_timeout(50)

    available = list(
        dict.fromkeys(
            candidate.get_attribute("data-value")
            or (candidate.inner_text() or "").strip()
            for candidate in dropdown.get_by_role("option").all()
            if (
                candidate.get_attribute("data-value")
                or (candidate.inner_text() or "").strip()
            )
        )
    )
    if option is None:
        screenshot = _capture_dropdown_failure(
            page, question, expected, available
        )
        raise ValueError(
            f"Dropdown option '{expected}' was not visible/interactable within "
            f"2 seconds. Screenshot: {screenshot}"
        )

    option.focus()
    page.keyboard.press("Enter")
    verification_deadline = time.monotonic() + 2.0
    verified = False
    reason = ""
    while time.monotonic() < verification_deadline:
        verified, reason = _dropdown_verification(
            page, dropdown, expected, hidden_name
        )
        if verified:
            return
        page.wait_for_timeout(50)

    screenshot = _capture_dropdown_failure(page, question, expected, available)
    raise ValueError(
        f"Dropdown selection for '{expected}' could not be verified ({reason}). "
        f"Screenshot: {screenshot}"
    )


def _fill_question(
    page: Page, question: FormQuestion, value: str | list[str]
) -> None:
    if not question.fillable or question.field_type == "FILE_UPLOAD":
        return

    entry_name = (
        question.entry_id
        if question.entry_id == "emailAddress"
        else f"entry.{question.entry_id}"
    )
    named_controls = page.locator(f'[name="{entry_name}"]')
    scope = _question_scope(page, question)

    if question.field_type in {"TEXT", "LONG_TEXT"}:
        visible_textboxes = scope.get_by_role("textbox")
        control = _first_visible(visible_textboxes)
        if control is None:
            control = _first_visible(named_controls)
        if control is None:
            raise ValueError(f"Could not find text field for '{question.question}'")
        control.fill(str(value))
    elif question.field_type in {"RADIO", "DROPDOWN"}:
        selected = str(value).strip()
        if question.options and selected not in question.options:
            raise ValueError(
                f"Answer for '{question.question}' is not an available option"
            )
        if question.field_type == "RADIO":
            if not _click_labeled_control(page, question, selected, "radio"):
                raise ValueError(f"Could not find radio option: {selected}")
        else:
            listbox = scope.get_by_role("listbox")
            combobox = scope.get_by_role("combobox")
            dropdown = _first_visible(listbox) or _first_visible(combobox)
            if dropdown is None:
                raise ValueError(
                    f"Could not find dropdown for '{question.question}'"
                )
            _select_dropdown(page, question, dropdown, selected, entry_name)
    elif question.field_type == "CHECKBOX" or (
        question.field_type == "GRID" and question.multiple_selection
    ):
        selected_values = _value_list(value)
        invalid = set(selected_values) - set(question.options)
        if invalid:
            raise ValueError(
                f"Answers for '{question.question}' include invalid options: "
                f"{', '.join(sorted(invalid))}"
            )
        for selected in selected_values:
            if not _click_labeled_control(page, question, selected, "checkbox"):
                raise ValueError(f"Could not find option: {selected}")
    elif question.field_type == "GRID":
        if not _click_labeled_control(page, question, str(value), "radio"):
            raise ValueError(f"Could not find grid option: {value}")
    elif question.field_type == "LINEAR_SCALE":
        if not _click_labeled_control(page, question, str(value), "radio"):
            raise ValueError(f"Could not find scale value: {value}")
    elif question.field_type == "DATE":
        match = re.fullmatch(
            r"\s*(\d{4})[-/](\d{1,2})[-/](\d{1,2})\s*", str(value)
        )
        if not match:
            raise ValueError(f"Date for '{question.question}' must use YYYY-MM-DD")
        year, month, day = match.groups()
        native_date = _first_visible(scope.locator('input[type="date"]'))
        if native_date is not None:
            native_date.fill(f"{year}-{int(month):02d}-{int(day):02d}")
        else:
            for suffix, part in (("year", year), ("month", month), ("day", day)):
                control = page.locator(f'[name="{entry_name}_{suffix}"]')
                visible_control = (
                    control.first
                    if control.count() and control.first.is_visible()
                    else _first_visible(
                        scope.get_by_role("textbox", name=re.compile(suffix, re.I))
                    )
                )
                if visible_control is None:
                    raise ValueError(f"Could not find {suffix} field for date")
                visible_control.fill(part)
    elif question.field_type == "TIME":
        match = re.fullmatch(
            r"\s*(\d{1,2}):(\d{2})(?:\s*(AM|PM))?\s*",
            str(value),
            flags=re.IGNORECASE,
        )
        if not match:
            raise ValueError(f"Time for '{question.question}' must use HH:MM")
        hour, minute, meridiem = match.groups()
        for suffix, part in (("hour", hour), ("minute", minute)):
            control = page.locator(f'[name="{entry_name}_{suffix}"]')
            visible_control = (
                control.first
                if control.count() and control.first.is_visible()
                else _first_visible(
                    scope.get_by_label(re.compile(f"^{suffix}$", re.I))
                )
            )
            if visible_control is None:
                raise ValueError(f"Could not find {suffix} field for time")
            visible_control.fill(part)
        if meridiem and page.get_by_role("radio", name=meridiem.upper()).count():
            page.get_by_role("radio", name=meridiem.upper()).first.click()
    else:
        raise ValueError(
            f"Field type {question.field_type} for '{question.question}' "
            "cannot be filled automatically"
        )


def close_active_form_browser() -> None:
    global _active_playwright, _active_browser_session, _active_browser_owner
    owner = _active_browser_owner
    _active_browser_owner = None
    if owner is not None:
        owner.close()
    if _active_browser_session is not None:
        _active_browser_session.close()
    if _active_playwright is not None:
        _active_playwright.stop()
    _active_browser_session = None
    _active_playwright = None


def fill_google_form(
    form_page: FormPage,
    answers: dict[str, str | list[str]],
    keep_open: bool = True,
) -> tuple[list[str], list[str]]:
    """Fill reviewed answers and stop before the final Submit control."""
    global _active_browser_owner
    close_active_form_browser()
    if not form_page.form_url:
        raise ValueError("The extracted form does not contain its URL")

    def has_answer(value: Any) -> bool:
        if isinstance(value, (list, tuple, set)):
            return bool([item for item in value if str(item).strip()])
        return bool(str(value or "").strip())

    missing = [
        question.question
        for question in form_page.questions
        if question.required
        and question.fillable
        and not has_answer(answers.get(question.question_id))
    ]
    if missing:
        raise ValueError(f"Required answers are missing: {', '.join(missing)}")

    _active_browser_owner = _start_persistent_browser_owner()

    def fill_in_browser(context):
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(form_page.form_url, wait_until="domcontentloaded", timeout=60000)
        _wait_for_google_form_access(page)

        filled: list[str] = []
        manual: list[str] = []
        completed_question_ids: set[str] = set()

        for _ in range(max(form_page.page_count, 1) + 10):
            for question in form_page.questions:
                if question.question_id in completed_question_ids:
                    continue
                if not question.fillable:
                    manual.append(question.question)
                    completed_question_ids.add(question.question_id)
                    continue
                if not _question_is_visible(page, question):
                    continue
                value = answers.get(question.question_id)
                if not has_answer(value):
                    if question.required:
                        manual.append(
                            f"{question.question} (required answer missing)"
                        )
                    continue
                _fill_question(page, question, value)
                filled.append(question.question)
                completed_question_ids.add(question.question_id)

            unanswered_required_dropdowns = [
                question
                for question in form_page.questions
                if question.required
                and question.field_type == "DROPDOWN"
                and _question_is_visible(page, question)
                and question.question_id not in completed_question_ids
            ]
            if unanswered_required_dropdowns:
                missing_names = ", ".join(
                    question.question
                    for question in unanswered_required_dropdowns
                )
                raise ValueError(
                    f"Cannot navigate: required dropdowns remain unanswered: "
                    f"{missing_names}"
                )

            next_button = None
            for button in page.get_by_role("button").all():
                label = (
                    button.get_attribute("aria-label")
                    or button.inner_text()
                    or ""
                ).strip()
                if re.fullmatch(
                    r"next|continue|siguiente|suivant", label, re.I
                ):
                    next_button = button
                    break
            if next_button is None:
                break
            next_button.click()
            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(800)

        return list(dict.fromkeys(filled)), list(dict.fromkeys(manual))

    try:
        result = _active_browser_owner.call(fill_in_browser)
        if not keep_open:
            close_active_form_browser()
        return result
    except BaseException:
        close_active_form_browser()
        raise
