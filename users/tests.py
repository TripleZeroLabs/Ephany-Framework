"""
Who may do what on /api/users/.

Until per-workspace permissions exist, any authenticated user has full access
to all data. That makes this endpoint the perimeter: an account is a key to
everything, and the ability to edit someone else's account is the ability to
become them. Each test here pins one way in that used to be open.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient as DRFClient

from access.models import APIClient

User = get_user_model()

USERS_URL = "/api/users/"

NEW_USER = {
    "username": "newcomer",
    "email": "newcomer@example.com",
    "password": "a-long-test-password",
}


def detail(user):
    return f"{USERS_URL}{user.pk}/"


# Anonymous access being on must not reopen any of this: the endpoint sets its
# own permissions, so it is tested under the most permissive setting.
@override_settings(API_ALLOW_ANONYMOUS=True)
class UserEndpointTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(username="alice", password="pw-alice-1")
        cls.bob = User.objects.create_user(username="bob", password="pw-bob-1")
        cls.admin = User.objects.create_user(
            username="admin", password="pw-admin-1", is_staff=True, is_superuser=True
        )

    def as_user(self, user):
        client = DRFClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=user).key}")
        return client

    # -- Creating accounts ----------------------------------------------------

    def test_anonymous_cannot_register(self):
        response = DRFClient().post(USERS_URL, NEW_USER, format="json")
        self.assertEqual(response.status_code, 401)
        self.assertFalse(User.objects.filter(username="newcomer").exists())

    def test_ordinary_user_cannot_create_accounts(self):
        response = self.as_user(self.alice).post(USERS_URL, NEW_USER, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(User.objects.filter(username="newcomer").exists())

    def test_staff_can_create_accounts(self):
        response = self.as_user(self.admin).post(USERS_URL, NEW_USER, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertTrue(User.objects.filter(username="newcomer").exists())

    # -- Seeing accounts ------------------------------------------------------

    def test_anonymous_cannot_list_users(self):
        self.assertEqual(DRFClient().get(USERS_URL).status_code, 401)

    def test_ordinary_user_lists_only_themselves(self):
        response = self.as_user(self.alice).get(USERS_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([u["username"] for u in response.json()["results"]], ["alice"])

    def test_staff_lists_everyone(self):
        response = self.as_user(self.admin).get(USERS_URL)
        self.assertEqual(response.json()["count"], 3)

    def test_another_users_account_is_not_found(self):
        """404 rather than 403, so the endpoint does not confirm which ids exist."""
        self.assertEqual(self.as_user(self.alice).get(detail(self.bob)).status_code, 404)

    # -- Changing accounts ----------------------------------------------------

    def test_ordinary_user_cannot_set_another_users_password(self):
        """The takeover: set the superuser's password, then log into the admin."""
        response = self.as_user(self.alice).patch(
            detail(self.admin), {"password": "attacker-chosen-1"}, format="json"
        )
        self.assertEqual(response.status_code, 404)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password("pw-admin-1"))

    def test_ordinary_user_cannot_delete_another_user(self):
        response = self.as_user(self.alice).delete(detail(self.bob))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(User.objects.filter(pk=self.bob.pk).exists())

    def test_user_can_change_their_own_password(self):
        response = self.as_user(self.alice).patch(
            detail(self.alice), {"password": "alice-new-pw-2"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.check_password("alice-new-pw-2"))

    def test_staff_can_edit_another_user(self):
        response = self.as_user(self.admin).patch(
            detail(self.bob), {"first_name": "Robert"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.bob.refresh_from_db()
        self.assertEqual(self.bob.first_name, "Robert")

    # -- Machine clients ------------------------------------------------------

    def test_api_key_cannot_reach_user_accounts(self):
        """A key identifies an integration, not a person, so it has no account to see."""
        key = APIClient.objects.create(name="plugin").key
        client = DRFClient()
        client.credentials(HTTP_X_API_KEY=key)
        self.assertEqual(client.get(USERS_URL).status_code, 403)
        self.assertEqual(client.post(USERS_URL, NEW_USER, format="json").status_code, 403)
