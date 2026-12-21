import tempfile
import unittest
from pathlib import Path

from data_management import (
    UnsafeDeletionPathError,
    clear_candidate_profile,
    delete_browser_profile,
)


class DataManagementPathTests(unittest.TestCase):
    def test_browser_and_profile_deletion_stay_inside_owned_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            browser = project / "browser_data" / "google_profile"
            browser.mkdir(parents=True)
            (browser / "login-cookie").write_text("cookie", encoding="utf-8")
            profile = project / "profile.py"
            profile.write_text("CANDIDATE_PROFILE = {'name': 'A'}\n", encoding="utf-8")

            self.assertEqual(delete_browser_profile(browser, project), 1)
            self.assertFalse(browser.exists())
            self.assertTrue(clear_candidate_profile(profile, project))
            self.assertEqual(profile.read_text(encoding="utf-8"), "CANDIDATE_PROFILE = {}\n")

    def test_rejects_paths_outside_application_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "app"
            project.mkdir()
            outside = Path(directory) / "outside"
            outside.mkdir()

            with self.assertRaises(UnsafeDeletionPathError):
                delete_browser_profile(outside, project)
            with self.assertRaises(UnsafeDeletionPathError):
                clear_candidate_profile(outside / "profile.py", project)


if __name__ == "__main__":
    unittest.main()
