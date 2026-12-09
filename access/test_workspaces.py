"""
Workspaces, memberships and roles.

A permission bug does not announce itself: the request that should have been
refused simply succeeds. So each rule is pinned from both sides — the caller
who may, and the caller who may not — and the refusals assert that nothing
changed, not only that the status code was right.
"""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient as DRFClient

from access.models import (
    OPEN_WORKSPACE_SLUG,
    RESERVED_SLUGS,
    APIClient,
    Membership,
    Role,
    Workspace,
)

User = get_user_model()

WORKSPACES_URL = "/api/workspaces/"


def workspace_url(workspace):
    return f"{WORKSPACES_URL}{workspace.slug}/"


def members_url(workspace):
    return f"{WORKSPACES_URL}{workspace.slug}/members/"


def member_url(membership):
    return f"{members_url(membership.workspace)}{membership.pk}/"


def as_user(user):
    client = DRFClient()
    token, _ = Token.objects.get_or_create(user=user)
    client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
    return client


class OpenWorkspaceTests(TestCase):
    """Every user is in Open Ephany, and stays there."""

    def test_migration_created_the_open_workspace(self):
        self.assertTrue(Workspace.objects.filter(slug=OPEN_WORKSPACE_SLUG).exists())

    def test_new_user_joins_as_viewer(self):
        user = User.objects.create_user(username="newcomer", password="pw-12345")
        membership = Membership.objects.get(user=user)
        self.assertTrue(membership.workspace.is_open)
        self.assertEqual(membership.role, Role.VIEWER)

    def test_new_superuser_joins_as_admin(self):
        """On a fresh database nobody else exists to promote them."""
        root = User.objects.create_superuser(username="root", password="pw-12345")
        self.assertEqual(Membership.objects.get(user=root).role, Role.ADMIN)

    def test_saving_a_user_again_does_not_change_their_role(self):
        user = User.objects.create_user(username="promoted", password="pw-12345")
        Membership.objects.filter(user=user).update(role=Role.EDITOR)
        user.first_name = "Pat"
        user.save()
        self.assertEqual(Membership.objects.get(user=user).role, Role.EDITOR)

    def test_sign_up_survives_the_open_workspace_being_deleted(self):
        Workspace.objects.filter(slug=OPEN_WORKSPACE_SLUG).delete()
        user = User.objects.create_user(username="later", password="pw-12345")
        self.assertTrue(Membership.objects.get(user=user).workspace.is_open)

    def test_nobody_can_leave(self):
        user = User.objects.create_user(username="stuck", password="pw-12345")
        membership = Membership.objects.get(user=user)
        self.assertEqual(as_user(user).delete(member_url(membership)).status_code, 403)
        self.assertTrue(Membership.objects.filter(pk=membership.pk).exists())

    def test_not_even_its_admin_can_remove_someone(self):
        root = User.objects.create_superuser(username="root", password="pw-12345")
        user = User.objects.create_user(username="stuck", password="pw-12345")
        membership = Membership.objects.get(user=user)
        self.assertEqual(as_user(root).delete(member_url(membership)).status_code, 403)
        self.assertTrue(Membership.objects.filter(pk=membership.pk).exists())

    def test_its_admin_can_promote_a_viewer(self):
        root = User.objects.create_superuser(username="root", password="pw-12345")
        user = User.objects.create_user(username="helper", password="pw-12345")
        membership = Membership.objects.get(user=user)
        response = as_user(root).patch(
            member_url(membership), {"role": "editor"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        membership.refresh_from_db()
        self.assertEqual(membership.role, Role.EDITOR)


class WorkspaceEndpointTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(
            username="alice", email="alice@example.com", password="pw-12345"
        )
        cls.bob = User.objects.create_user(
            username="bob", email="bob@example.com", password="pw-12345"
        )
        cls.acme = Workspace.objects.create(name="Acme")
        Membership.objects.create(workspace=cls.acme, user=cls.alice, role=Role.ADMIN)

    # -- Who gets in at all ---------------------------------------------------

    def test_anonymous_is_refused(self):
        self.assertEqual(DRFClient().get(WORKSPACES_URL).status_code, 401)
        self.assertEqual(DRFClient().get(members_url(self.acme)).status_code, 401)

    def test_api_key_is_refused(self):
        """Keys are not tied to a workspace yet, so they belong to none."""
        client = DRFClient()
        client.credentials(HTTP_X_API_KEY=APIClient.objects.create(name="plugin").key)
        self.assertEqual(client.get(WORKSPACES_URL).status_code, 403)
        self.assertEqual(client.get(members_url(self.acme)).status_code, 403)

    def test_superuser_gets_no_bypass_through_the_api(self):
        root = User.objects.create_superuser(username="root", password="pw-12345")
        self.assertEqual(as_user(root).get(workspace_url(self.acme)).status_code, 404)
        self.assertEqual(as_user(root).get(members_url(self.acme)).status_code, 404)

    # -- Listing and reading --------------------------------------------------

    def test_list_shows_only_your_workspaces_with_your_role(self):
        response = as_user(self.alice).get(WORKSPACES_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {w["slug"]: w["role"] for w in response.json()["results"]},
            {"acme": "admin", OPEN_WORKSPACE_SLUG: "viewer"},
        )

        response = as_user(self.bob).get(WORKSPACES_URL)
        self.assertEqual(
            [w["slug"] for w in response.json()["results"]], [OPEN_WORKSPACE_SLUG]
        )

    def test_list_does_not_repeat_a_workspace_with_many_members(self):
        """The role annotation joins memberships; it must not fan out."""
        Membership.objects.create(workspace=self.acme, user=self.bob, role=Role.VIEWER)
        response = as_user(self.alice).get(WORKSPACES_URL)
        slugs = [w["slug"] for w in response.json()["results"]]
        self.assertEqual(sorted(slugs), sorted(set(slugs)))
        self.assertEqual(response.json()["count"], 2)

    def test_someone_elses_workspace_is_not_found(self):
        """404, the same as a slug that does not exist."""
        self.assertEqual(as_user(self.bob).get(workspace_url(self.acme)).status_code, 404)
        self.assertEqual(as_user(self.bob).get(members_url(self.acme)).status_code, 404)
        self.assertEqual(
            as_user(self.bob).get(f"{WORKSPACES_URL}no-such-place/members/").status_code,
            404,
        )

    # -- Creating -------------------------------------------------------------

    def test_creator_becomes_admin(self):
        response = as_user(self.bob).post(WORKSPACES_URL, {"name": "Bob's Lab"}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["slug"], "bobs-lab")
        self.assertEqual(response.json()["role"], "admin")
        membership = Membership.objects.get(workspace__slug="bobs-lab")
        self.assertEqual((membership.user, membership.role), (self.bob, Role.ADMIN))

    def test_two_workspaces_can_share_a_name(self):
        response = as_user(self.bob).post(WORKSPACES_URL, {"name": "Acme"}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["slug"], "acme-2")

    def test_a_taken_slug_is_refused(self):
        response = as_user(self.bob).post(
            WORKSPACES_URL, {"name": "Mine", "slug": OPEN_WORKSPACE_SLUG}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_a_reserved_slug_is_refused(self):
        """The web app's own pages sit beside workspace slugs: /login, /acme."""
        for slug in ("login", "profile", "workspaces", "assets"):
            with self.subTest(slug):
                response = as_user(self.bob).post(
                    WORKSPACES_URL, {"name": "Mine", "slug": slug}, format="json"
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("reserved", response.json()["slug"][0])
        self.assertFalse(Workspace.objects.filter(slug__in=RESERVED_SLUGS).exists())

    def test_a_reserved_name_gets_a_numbered_slug(self):
        response = as_user(self.bob).post(WORKSPACES_URL, {"name": "Projects"}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["slug"], "projects-2")

    def test_the_admin_refuses_a_reserved_slug_too(self):
        workspace = Workspace(name="Profile", slug="profile")
        with self.assertRaises(ValidationError):
            workspace.full_clean()

    # -- Changing -------------------------------------------------------------

    def test_admin_can_rename(self):
        response = as_user(self.alice).patch(
            workspace_url(self.acme), {"name": "Acme Corp"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.acme.refresh_from_db()
        self.assertEqual((self.acme.name, self.acme.slug), ("Acme Corp", "acme"))

    def test_slug_cannot_be_changed(self):
        response = as_user(self.alice).patch(
            workspace_url(self.acme), {"slug": "renamed"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.acme.refresh_from_db()
        self.assertEqual(self.acme.slug, "acme")

    def test_editor_and_viewer_cannot_rename(self):
        for role in (Role.EDITOR, Role.VIEWER):
            with self.subTest(role=role):
                Membership.objects.update_or_create(
                    workspace=self.acme, user=self.bob, defaults={"role": role}
                )
                response = as_user(self.bob).patch(
                    workspace_url(self.acme), {"name": "Hijacked"}, format="json"
                )
                self.assertEqual(response.status_code, 403)
                self.acme.refresh_from_db()
                self.assertEqual(self.acme.name, "Acme")

    def test_there_is_no_delete(self):
        self.assertEqual(as_user(self.alice).delete(workspace_url(self.acme)).status_code, 405)
        self.assertTrue(Workspace.objects.filter(pk=self.acme.pk).exists())


class MemberManagementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(
            username="admin", email="admin@example.com", password="pw-12345"
        )
        cls.editor = User.objects.create_user(
            username="editor", email="editor@example.com", password="pw-12345"
        )
        cls.viewer = User.objects.create_user(
            username="viewer", email="viewer@example.com", password="pw-12345"
        )
        cls.outsider = User.objects.create_user(
            username="outsider", email="outsider@example.com", password="pw-12345"
        )
        cls.acme = Workspace.objects.create(name="Acme")
        cls.admin_m = Membership.objects.create(
            workspace=cls.acme, user=cls.admin, role=Role.ADMIN
        )
        cls.editor_m = Membership.objects.create(
            workspace=cls.acme, user=cls.editor, role=Role.EDITOR
        )
        cls.viewer_m = Membership.objects.create(
            workspace=cls.acme, user=cls.viewer, role=Role.VIEWER
        )

    # -- Seeing members -------------------------------------------------------

    def test_admin_sees_every_member(self):
        response = as_user(self.admin).get(members_url(self.acme))
        self.assertEqual(
            {m["username"]: m["role"] for m in response.json()["results"]},
            {"admin": "admin", "editor": "editor", "viewer": "viewer"},
        )

    def test_others_see_only_themselves(self):
        """Otherwise the open workspace would list every account to anyone."""
        for user in (self.editor, self.viewer):
            with self.subTest(user=user.username):
                response = as_user(user).get(members_url(self.acme))
                self.assertEqual(
                    [m["username"] for m in response.json()["results"]], [user.username]
                )
                self.assertEqual(
                    as_user(user).get(member_url(self.admin_m)).status_code, 404
                )

    def test_members_of_another_workspace_are_not_reachable_through_this_one(self):
        other = Workspace.objects.create(name="Other")
        theirs = Membership.objects.create(
            workspace=other, user=self.outsider, role=Role.ADMIN
        )
        url = f"{members_url(self.acme)}{theirs.pk}/"
        self.assertEqual(as_user(self.admin).get(url).status_code, 404)
        self.assertEqual(as_user(self.admin).delete(url).status_code, 404)
        self.assertTrue(Membership.objects.filter(pk=theirs.pk).exists())

    # -- Adding ---------------------------------------------------------------

    def test_admin_adds_by_username(self):
        response = as_user(self.admin).post(
            members_url(self.acme), {"username": "outsider", "role": "editor"}, format="json"
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["username"], "outsider")
        self.assertEqual(
            Membership.objects.get(workspace=self.acme, user=self.outsider).role, Role.EDITOR
        )

    def test_admin_adds_by_email_and_role_defaults_to_viewer(self):
        response = as_user(self.admin).post(
            members_url(self.acme), {"email": "OUTSIDER@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            Membership.objects.get(workspace=self.acme, user=self.outsider).role, Role.VIEWER
        )

    def test_editor_and_viewer_cannot_add(self):
        for user in (self.editor, self.viewer):
            with self.subTest(user=user.username):
                response = as_user(user).post(
                    members_url(self.acme), {"username": "outsider"}, format="json"
                )
                self.assertEqual(response.status_code, 403)
        self.assertFalse(
            Membership.objects.filter(workspace=self.acme, user=self.outsider).exists()
        )

    def test_bad_additions_are_refused(self):
        cases = {
            "unknown user": {"username": "nobody"},
            "already a member": {"username": "editor"},
            "neither field": {"role": "viewer"},
            "both fields": {"username": "outsider", "email": "outsider@example.com"},
            "unknown role": {"username": "outsider", "role": "owner"},
        }
        for name, body in cases.items():
            with self.subTest(name):
                response = as_user(self.admin).post(members_url(self.acme), body, format="json")
                self.assertEqual(response.status_code, 400)
        self.assertEqual(Membership.objects.filter(workspace=self.acme).count(), 3)

    def test_ambiguous_email_is_refused_rather_than_guessed(self):
        User.objects.create_user(
            username="outsider2", email="outsider@example.com", password="pw-12345"
        )
        response = as_user(self.admin).post(
            members_url(self.acme), {"email": "outsider@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    # -- Changing roles -------------------------------------------------------

    def test_admin_changes_a_role(self):
        response = as_user(self.admin).patch(
            member_url(self.viewer_m), {"role": "editor"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.viewer_m.refresh_from_db()
        self.assertEqual(self.viewer_m.role, Role.EDITOR)

    def test_nobody_else_can_promote_themselves(self):
        for membership in (self.editor_m, self.viewer_m):
            with self.subTest(role=membership.role):
                before = membership.role
                response = as_user(membership.user).patch(
                    member_url(membership), {"role": "admin"}, format="json"
                )
                self.assertEqual(response.status_code, 403)
                membership.refresh_from_db()
                self.assertEqual(membership.role, before)

    def test_the_only_admin_cannot_be_demoted(self):
        response = as_user(self.admin).patch(
            member_url(self.admin_m), {"role": "viewer"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.admin_m.refresh_from_db()
        self.assertEqual(self.admin_m.role, Role.ADMIN)

    def test_an_admin_can_step_down_once_there_is_another(self):
        Membership.objects.filter(pk=self.editor_m.pk).update(role=Role.ADMIN)
        response = as_user(self.admin).patch(
            member_url(self.admin_m), {"role": "viewer"}, format="json"
        )
        self.assertEqual(response.status_code, 200)

    # -- Removing -------------------------------------------------------------

    def test_admin_removes_a_member(self):
        response = as_user(self.admin).delete(member_url(self.viewer_m))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Membership.objects.filter(pk=self.viewer_m.pk).exists())

    def test_a_member_can_leave(self):
        response = as_user(self.viewer).delete(member_url(self.viewer_m))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Membership.objects.filter(pk=self.viewer_m.pk).exists())

    def test_a_member_cannot_remove_someone_else(self):
        response = as_user(self.editor).delete(member_url(self.viewer_m))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Membership.objects.filter(pk=self.viewer_m.pk).exists())

    def test_the_only_admin_cannot_leave(self):
        response = as_user(self.admin).delete(member_url(self.admin_m))
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Membership.objects.filter(pk=self.admin_m.pk).exists())


class RoleCapabilityTests(TestCase):
    """What each role means, in the one place that defines it."""

    def test_capabilities(self):
        expected = {
            Role.ADMIN: (True, True),
            Role.EDITOR: (True, False),
            Role.VIEWER: (False, False),
        }
        for role, (can_edit, can_manage) in expected.items():
            with self.subTest(role=role):
                membership = Membership(role=role)
                self.assertEqual(membership.can_edit, can_edit)
                self.assertEqual(membership.can_manage_members, can_manage)


class OpenWorkspaceMigrationTests(TransactionTestCase):
    """
    The data migration, run against accounts that existed before workspaces.

    The signal covers users created afterwards. This is the only test of the
    ones who were already there, which on a live site is everybody.
    """

    BEFORE = [("access", "0002_workspaces")]
    AFTER = [("access", "0003_open_workspace")]

    def test_existing_users_are_placed_by_what_they_already_were(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.BEFORE)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(self.AFTER))

        # bulk_create sends no post_save, so these arrive the way pre-existing
        # rows would: with no membership.
        old = executor.loader.project_state(self.BEFORE).apps
        OldUser = old.get_model("auth", "User")
        OldUser.objects.bulk_create(
            [
                OldUser(username="root", is_superuser=True, is_staff=True),
                OldUser(username="plain"),
            ]
        )
        self.assertFalse(old.get_model("access", "Membership").objects.exists())

        executor = MigrationExecutor(connection)
        executor.migrate(self.AFTER)

        self.assertEqual(
            sorted(
                Membership.objects.values_list("user__username", "workspace__slug", "role")
            ),
            [
                ("plain", OPEN_WORKSPACE_SLUG, "viewer"),
                ("root", OPEN_WORKSPACE_SLUG, "admin"),
            ],
        )
