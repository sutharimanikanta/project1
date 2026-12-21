import unittest
import os
from pathlib import Path
from unittest.mock import Mock, patch

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from form_extractor import (
    GoogleAuthenticationResult,
    GoogleAuthenticationState,
    GoogleBrowserError,
    GoogleNetworkError,
    GooglePermissionDeniedError,
    _browser_launch_options,
    _launch_persistent_browser,
    _authentication_result,
    _extract_with_accessibility,
    _is_google_sign_in_page,
    _wait_for_google_form_access,
    fill_google_form,
    finish_google_sign_in,
    open_google_sign_in_browser,
    verify_google_authentication,
)
from form_schema import FormPage, FormQuestion


class FormAccessibilityExtractionTests(unittest.TestCase):
    def test_defaults_to_original_playwright_chromium(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(
            Path, "is_file", return_value=False
        ), patch("form_extractor.load_dotenv"):
            self.assertEqual(_browser_launch_options(), {})

    def test_defaults_to_installed_chrome_for_google_sign_in(self):
        chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        with patch.dict(
            os.environ,
            {"PROGRAMFILES": r"C:\Program Files"},
            clear=True,
        ), patch.object(
            Path, "is_file", lambda path: str(path) == chrome
        ):
            self.assertEqual(
                _browser_launch_options(), {"executable_path": chrome}
            )

    def test_installed_chrome_path_is_discovered(self):
        chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        with patch.dict(
            os.environ,
            {
                "PROGRAMFILES": r"C:\Program Files",
                "JOB_BROWSER_CHANNEL": "chrome",
            },
            clear=True,
        ), patch.object(
            Path, "is_file", lambda path: str(path) == chrome
        ):
            self.assertEqual(
                _browser_launch_options(), {"executable_path": chrome}
            )

    def test_explicit_browser_executable_takes_precedence(self):
        with patch.dict(
            os.environ,
            {
                "JOB_BROWSER_CHANNEL": "chrome",
                "JOB_BROWSER_EXECUTABLE": r"C:\Browser\browser.exe",
            },
            clear=True,
        ), patch.object(Path, "is_file", return_value=True):
            self.assertEqual(
                _browser_launch_options(),
                {"executable_path": r"C:\Browser\browser.exe"},
            )

    def test_launch_ignores_playwright_no_sandbox_default(self):
        playwright = Mock()
        context = Mock()
        playwright.chromium.launch_persistent_context.return_value = context
        with patch(
            "form_extractor._browser_launch_options",
            return_value={"executable_path": r"C:\Chrome\chrome.exe"},
        ):
            result = _launch_persistent_browser(
                playwright, user_data_dir=r"C:\profile"
            )

        self.assertIs(result, context)
        playwright.chromium.launch_persistent_context.assert_called_once_with(
            user_data_dir=r"C:\profile",
            executable_path=r"C:\Chrome\chrome.exe",
            ignore_default_args=["--no-sandbox"],
        )

    def test_manual_sign_in_uses_normal_browser_not_playwright(self):
        process = Mock()
        process.poll.return_value = 0
        with patch(
            "form_extractor._browser_launch_options",
            return_value={"executable_path": r"C:\Chrome\chrome.exe"},
        ), patch("form_extractor.subprocess.Popen", return_value=process) as popen, patch(
            "form_extractor.close_active_form_browser"
        ):
            url = open_google_sign_in_browser()
            completed = finish_google_sign_in()

        self.assertEqual(url, "https://accounts.google.com/")
        self.assertTrue(completed)
        command = popen.call_args.args[0]
        self.assertEqual(command[0], r"C:\Chrome\chrome.exe")
        self.assertIn("--new-window", command)
        self.assertNotIn("--remote-debugging-pipe", command)
        self.assertFalse(any("--no-sandbox" in arg for arg in command))

    def test_manual_sign_in_waits_for_browser_to_close(self):
        process = Mock()
        process.poll.return_value = None
        with patch(
            "form_extractor._browser_launch_options",
            return_value={"executable_path": r"C:\Chrome\chrome.exe"},
        ), patch("form_extractor.subprocess.Popen", return_value=process), patch(
            "form_extractor.close_active_form_browser"
        ):
            open_google_sign_in_browser()
            self.assertFalse(finish_google_sign_in())

    def test_public_form_account_link_is_not_authentication_page(self):
        page = Mock()
        page.url = "https://docs.google.com/forms/d/e/form-id/viewform"
        page.title.return_value = "Application Form"
        page.locator.return_value.inner_text.return_value = (
            "Application questions. Sign in with Google to save your progress."
        )

        self.assertFalse(_is_google_sign_in_page(page))

    def test_authenticated_google_account_home_is_not_sign_in_page(self):
        page = Mock()
        page.url = "https://accounts.google.com/"
        page.title.return_value = "Google Account"
        page.locator.return_value.inner_text.return_value = (
            "Manage your Google Account. Welcome, Candidate."
        )

        self.assertFalse(_is_google_sign_in_page(page))

    def test_authentication_timeout_has_actionable_error(self):
        page = Mock()
        page.wait_for_url.side_effect = PlaywrightTimeoutError("timed out")

        with patch(
            "form_extractor._is_google_sign_in_page", return_value=True
        ):
            with self.assertRaisesRegex(
                RuntimeError, "Google authentication is required"
            ):
                _wait_for_google_form_access(page)
        page.wait_for_url.assert_called_once()
        self.assertEqual(page.wait_for_url.call_args.kwargs["timeout"], 30000)

    def test_permission_and_network_authentication_failures_are_distinct(self):
        permission_page = Mock()
        permission_page.url = "https://docs.google.com/forms/d/e/form-id/viewform"
        permission_page.title.return_value = "Google Forms"
        permission_page.locator.return_value.inner_text.return_value = (
            "You need permission to view this form. Request access."
        )
        network_page = Mock()
        network_page.url = "chrome-error://chromewebdata/"
        network_page.title.return_value = "This site can't be reached"
        network_page.locator.return_value.inner_text.return_value = (
            "ERR_INTERNET_DISCONNECTED"
        )

        self.assertEqual(
            _authentication_result(permission_page).state,
            GoogleAuthenticationState.PERMISSION_DENIED,
        )
        self.assertEqual(
            _authentication_result(network_page).state,
            GoogleAuthenticationState.NETWORK_ERROR,
        )

    def test_google_unsupported_browser_message_is_classified(self):
        page = Mock()
        page.url = "https://accounts.google.com/signin/v2"
        page.title.return_value = "Couldn't sign you in"
        page.locator.return_value.inner_text.return_value = (
            "This browser or app may not be secure. Try again using a "
            "different browser."
        )

        result = _authentication_result(page)

        self.assertEqual(
            result.state, GoogleAuthenticationState.BROWSER_REJECTED
        )
        self.assertIn("chrome or msedge", result.message)

    def test_verify_google_authentication_reuses_browser_owner_across_retries(self):
        page = Mock()
        page.url = "https://docs.google.com/forms/d/e/form-id/viewform"
        page.title.return_value = "Application Form"
        page.locator.return_value.inner_text.return_value = "Application questions"
        context = Mock()
        context.pages = [page]

        owner = Mock()
        owner.call.side_effect = lambda callback: callback(context)
        with patch("form_extractor._active_browser_owner", owner), patch(
            "form_extractor._start_persistent_browser_owner"
        ) as start_owner:
            first = verify_google_authentication(
                "https://docs.google.com/forms/d/e/form-id/viewform"
            )
            second = verify_google_authentication(
                "https://docs.google.com/forms/d/e/form-id/viewform"
            )

        self.assertTrue(first.authenticated)
        self.assertTrue(second.authenticated)
        start_owner.assert_not_called()
        self.assertEqual(owner.call.call_count, 2)

    def test_verify_google_authentication_classifies_browser_crash(self):
        owner = Mock()
        owner.call.side_effect = RuntimeError("browser disconnected")
        with patch("form_extractor._active_browser_owner", owner), patch(
            "form_extractor.close_active_form_browser"
        ) as close:
            with self.assertRaisesRegex(
                GoogleBrowserError, "stopped unexpectedly"
            ):
                verify_google_authentication(
                    "https://docs.google.com/forms/d/e/form-id/viewform"
                )
        close.assert_called_once()

    def test_custom_combobox_is_extracted_without_input_value(self):
        combobox = Mock()
        combobox.get_attribute.side_effect = lambda name: {
            "aria-label": "Employment type",
            "name": "entry.42",
            "aria-required": "true",
        }.get(name)
        combobox.evaluate.side_effect = AssertionError(
            "aria-labelled controls do not need a DOM value"
        )
        combobox.input_value.side_effect = AssertionError(
            "custom combobox is not an input"
        )

        empty = Mock()
        empty.count.return_value = 0
        comboboxes = Mock()
        comboboxes.count.return_value = 1
        comboboxes.nth.return_value = combobox
        page = Mock()
        page.get_by_role.side_effect = lambda role: {
            "textbox": empty,
            "radio": empty,
            "checkbox": empty,
            "combobox": comboboxes,
        }[role]

        form_page = _extract_with_accessibility(
            page, "https://docs.google.com/forms/d/e/form-id/viewform"
        )

        self.assertEqual(len(form_page.questions), 1)
        self.assertEqual(form_page.questions[0].question, "Employment type")
        self.assertEqual(form_page.questions[0].field_type, "DROPDOWN")
        combobox.input_value.assert_not_called()

    def test_custom_unlabelled_combobox_uses_text_content(self):
        combobox = Mock()
        combobox.get_attribute.side_effect = lambda name: {
            "aria-label": None,
            "name": "entry.7",
            "aria-required": None,
        }.get(name)
        combobox.evaluate.return_value = " Current selection "
        combobox.input_value.side_effect = AssertionError(
            "custom combobox is not an input"
        )

        empty = Mock()
        empty.count.return_value = 0
        comboboxes = Mock()
        comboboxes.count.return_value = 1
        comboboxes.nth.return_value = combobox
        page = Mock()
        page.get_by_role.side_effect = lambda role: {
            "textbox": empty,
            "radio": empty,
            "checkbox": empty,
            "combobox": comboboxes,
        }[role]

        form_page = _extract_with_accessibility(
            page, "https://docs.google.com/forms/d/e/form-id/viewform"
        )

        self.assertEqual(form_page.questions[0].question, "Current selection")
        combobox.input_value.assert_not_called()

    def test_autofill_rejects_missing_required_but_allows_missing_optional(self):
        required = FormQuestion(
            question_id="entry.1",
            entry_id="1",
            question="Required answer",
            field_type="TEXT",
            required=True,
        )
        optional = FormQuestion(
            question_id="entry.2",
            entry_id="2",
            question="Optional answer",
            field_type="CHECKBOX",
            required=False,
            options=["One"],
        )
        page = FormPage(
            page_number=1,
            questions=[required, optional],
            form_url="https://docs.google.com/forms/d/e/form-id/viewform",
        )
        owner = Mock()
        owner.call.return_value = (["Required answer"], [])

        with patch(
            "form_extractor._start_persistent_browser_owner",
            return_value=owner,
        ) as start, patch("form_extractor.close_active_form_browser"):
            with self.assertRaisesRegex(ValueError, "Required answer"):
                fill_google_form(
                    page, {"entry.1": "", "entry.2": []}
                )
            start.assert_not_called()

            filled, manual = fill_google_form(
                page, {"entry.1": "Completed", "entry.2": []}
            )

        self.assertEqual(filled, ["Required answer"])
        self.assertEqual(manual, [])
        start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
