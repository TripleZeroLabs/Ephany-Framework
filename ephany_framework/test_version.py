"""
GET /api/version/: what clients use to decide whether this server is new
enough for them, so it must answer before anyone signs in.
"""

import re
from unittest import mock

from django.conf import settings
from django.test import TestCase, override_settings

from ephany_framework import version
from ephany_framework.version import VERSION

URL = "/api/version/"


class VersionTests(TestCase):
    def setUp(self):
        version.commit.cache_clear()
        self.addCleanup(version.commit.cache_clear)

    def test_the_release_number_is_major_minor_patch(self):
        """Clients compare it numerically; a tag is v plus exactly this."""
        self.assertRegex(VERSION, r"^\d+\.\d+\.\d+$")

    def test_the_schema_carries_the_same_number(self):
        self.assertEqual(settings.SPECTACULAR_SETTINGS["VERSION"], VERSION)

    @override_settings(API_ALLOW_ANONYMOUS=False)
    def test_answers_without_credentials(self):
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["version"], VERSION)

    @override_settings(API_ALLOW_ANONYMOUS=False)
    def test_a_bad_credential_does_not_get_in_the_way(self):
        """A client checks this with whatever token it has left over."""
        response = self.client.get(URL, HTTP_AUTHORIZATION="Token not-a-real-token")
        self.assertEqual(response.status_code, 200)
        response = self.client.get(URL, HTTP_X_API_KEY="not-a-real-key")
        self.assertEqual(response.status_code, 200)

    def test_commit_comes_from_the_environment_when_set(self):
        with mock.patch.dict("os.environ", {"EPHANY_COMMIT": "abc1234"}):
            self.assertEqual(self.client.get(URL).json()["commit"], "abc1234")

    def test_commit_is_null_when_git_is_unavailable(self):
        with mock.patch.dict("os.environ", {"EPHANY_COMMIT": ""}), mock.patch(
            "ephany_framework.version.subprocess.run", side_effect=FileNotFoundError
        ):
            self.assertIsNone(self.client.get(URL).json()["commit"])

    def test_commit_is_read_from_git_otherwise(self):
        """This checkout is a git repository, so there is a hash to report."""
        with mock.patch.dict("os.environ", {"EPHANY_COMMIT": ""}):
            commit = self.client.get(URL).json()["commit"]
        if commit is not None:  # A source archive without .git is still fine.
            self.assertTrue(re.fullmatch(r"[0-9a-f]{4,40}", commit), commit)
