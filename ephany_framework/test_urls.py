"""
Where the API is served: at the root, and still under /api/ for clients that
were configured before 0.4.0.
"""

from django.test import TestCase, override_settings
from django.urls import reverse

from access.models import Workspace
from assets.models import Manufacturer


@override_settings(API_ALLOW_ANONYMOUS=True)
class ApiLocationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        workspace = Workspace.objects.open()
        for name in ("Acme", "Bolt", "Crate"):
            Manufacturer.objects.create(workspace=workspace, name=name, code=name[-4:])

    def test_the_canonical_address_has_no_prefix(self):
        self.assertEqual(reverse("api_version"), "/version/")
        self.assertEqual(reverse("schema"), "/schema/")

    def test_both_addresses_give_the_same_answer(self):
        for path in ("version/", "manufacturers/", "schema/?format=json"):
            with self.subTest(path=path):
                root, alias = self.client.get(f"/{path}"), self.client.get(f"/api/{path}")
                self.assertEqual(root.status_code, 200)
                self.assertEqual(root.json(), alias.json())

    def test_pagination_links_stay_at_the_address_the_client_used(self):
        """A proxy may forward only one of the two, so `next` must not cross."""
        for prefix in ("", "/api"):
            with self.subTest(prefix=prefix):
                page = self.client.get(f"{prefix}/manufacturers/?page_size=2").json()
                self.assertTrue(
                    page["next"].startswith(f"http://testserver{prefix}/manufacturers/"),
                    page["next"],
                )
                self.assertEqual(len(self.client.get(page["next"]).json()["results"]), 1)

    def test_workspace_routes_are_served_at_both(self):
        """401, not 404: the route exists and wants a credential."""
        for prefix in ("", "/api"):
            with self.subTest(prefix=prefix):
                response = self.client.get(f"{prefix}/workspaces/open-ephany/assets/")
                self.assertEqual(response.status_code, 401)

    def test_the_docs_load_the_schema_from_beside_themselves(self):
        for name in ("docs", "redoc"):
            for prefix in ("", "/api"):
                with self.subTest(name=name, prefix=prefix):
                    self.assertContains(self.client.get(f"{prefix}/{name}/"), "../schema/")

    def test_the_schema_lists_each_endpoint_once(self):
        paths = self.client.get("/schema/?format=json").json()["paths"]
        self.assertIn("/assets/", paths)
        self.assertEqual([path for path in paths if path.startswith("/api/")], [])

    def test_the_admin_is_not_shadowed(self):
        self.assertRedirects(self.client.get("/"), "/admin/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/admin/login/").status_code, 200)
