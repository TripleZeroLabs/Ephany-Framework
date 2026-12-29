"""
Content belongs to a workspace: who can see it, change it, and link to it.

Two workspaces are built with the same rows under the same names, on purpose.
Anything that is only unique by accident of the test data would pass against
one workspace and leak across two.

The failure these tests exist to catch is silent. A request that should have
been refused succeeds, or a response carries a row from somewhere else, and
nothing errors. So refusals assert that nothing changed, and the per-route
tests walk the router itself: a new content route that nobody added here fails
instead of going untested.
"""

import datetime
import tempfile
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from rest_framework.test import APIClient as DRFClient

from access.models import APIClient, Membership, Role, Workspace
from access.scoping import workspace_id_of
from assets.models import (
    Asset,
    AssetAttribute,
    AssetAttributeChoice,
    AssetCategory,
    AssetComponent,
    AssetFile,
    Manufacturer,
    Prototype,
    PrototypeItem,
    Vendor,
    VendorProduct,
)
from ephany_framework.urls import CONTENT_ROUTES, router, workspace_router
from projects.models import AssetInstance, Project, Site, Snapshot

User = get_user_model()

DATE = datetime.date(2026, 1, 15)
MISSING = 999999


def build_content(workspace):
    """One of everything, keyed by the route that serves it."""
    maker = Manufacturer.objects.create(workspace=workspace, name="Aurora", code="AURO")
    category = AssetCategory.objects.create(workspace=workspace, name="Racks")
    attribute = AssetAttribute.objects.create(
        workspace=workspace, name="finish", data_type="choice"
    )
    choice = AssetAttributeChoice.objects.create(attribute=attribute, value="Black")
    file = AssetFile.objects.create(workspace=workspace, file="assets/files/sheet.pdf")

    child = Asset.objects.create(
        workspace=workspace, type_id="SHLF-1", manufacturer=maker, model="S1", name="Shelf"
    )
    asset = Asset.objects.create(
        workspace=workspace, type_id="RK-1", manufacturer=maker, category=category,
        model="R1", name="Rack",
    )
    component = AssetComponent.objects.create(
        parent_asset=asset, child_asset=child, can_add_per_instance=True
    )

    vendor = Vendor.objects.create(workspace=workspace, name="Meridian")
    quote = VendorProduct.objects.create(asset=asset, vendor=vendor, cost=100)

    prototype = Prototype.objects.create(
        workspace=workspace, code="STD", version="1.0", name="Standard"
    )
    item = PrototypeItem.objects.create(prototype=prototype, asset=asset, quantity=2)

    site = Site.objects.create(workspace=workspace, site_id="S-1", name="Site One")
    project = Project.objects.create(
        workspace=workspace, job_id="J-1", name="Project One", site=site
    )
    # No prototype on the snapshot: referencing one locks its items, and the
    # tests below need to add to it.
    snapshot = Snapshot.objects.create(project=project, name="As-Built", date=DATE)
    instance = AssetInstance.objects.create(snapshot=snapshot, asset=asset)

    return {
        "assets": asset,
        "categories": category,
        "manufacturers": maker,
        "attributes": attribute,
        "attribute-choices": choice,
        "files": file,
        "vendors": vendor,
        "vendor-products": quote,
        "prototypes": prototype,
        "prototype-items": item,
        "sites": site,
        "projects": project,
        "snapshots": snapshot,
        "instances": instance,
        # Not routes of their own, but needed to build requests.
        "_child": child,
        "_component": component,
    }


def url(workspace, prefix, obj=None, action=None):
    path = f"/workspaces/{workspace.slug}/{prefix}/"
    if obj is not None:
        path += f"{obj.pk}/"
    if action:
        path += f"{action}/"
    return path


def as_user(user):
    client = DRFClient()
    client.force_authenticate(user)
    return client


def with_key(key):
    client = DRFClient()
    client.credentials(HTTP_X_API_KEY=key)
    return client


class ContentTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.acme = Workspace.objects.create(name="Acme")
        cls.other = Workspace.objects.create(name="Other")
        cls.open = Workspace.objects.open()

        # No passwords: these sign in by force_authenticate, and hashing one
        # per user is most of what makes a test suite slow.
        cls.editor = User.objects.create(username="editor")
        cls.viewer = User.objects.create(username="viewer")
        cls.outsider = User.objects.create(username="outsider")
        Membership.objects.create(workspace=cls.acme, user=cls.editor, role=Role.EDITOR)
        Membership.objects.create(workspace=cls.acme, user=cls.viewer, role=Role.VIEWER)
        Membership.objects.create(workspace=cls.other, user=cls.outsider, role=Role.ADMIN)

        cls.mine = build_content(cls.acme)
        cls.theirs = build_content(cls.other)

    def content_prefixes(self):
        return [prefix for prefix, _, _ in workspace_router.registry if prefix != "members"]


class RouteCoverageTests(ContentTestCase):
    """The tests below are only as complete as this list."""

    def test_every_content_route_has_test_data(self):
        self.assertEqual(
            sorted(self.content_prefixes()),
            sorted(key for key in self.mine if not key.startswith("_")),
        )

    def test_every_content_route_is_served_both_ways(self):
        self.assertEqual(
            sorted(self.content_prefixes()), sorted(prefix for prefix, _, _ in CONTENT_ROUTES)
        )
        old = {prefix for prefix, _, _ in router.registry}
        self.assertTrue(set(self.content_prefixes()) <= old)


class IsolationTests(ContentTestCase):
    """A member of one workspace cannot list, read or change another's rows."""

    def test_a_list_shows_only_this_workspace(self):
        client = as_user(self.editor)
        for prefix in self.content_prefixes():
            with self.subTest(prefix):
                response = client.get(url(self.acme, prefix))
                self.assertEqual(response.status_code, 200)
                ids = [row["id"] for row in response.json()["results"]]
                self.assertIn(self.mine[prefix].pk, ids)
                self.assertNotIn(self.theirs[prefix].pk, ids)

    def test_another_workspaces_row_is_not_found_through_mine(self):
        client = as_user(self.editor)
        for prefix in self.content_prefixes():
            theirs = self.theirs[prefix]
            with self.subTest(prefix):
                detail = url(self.acme, prefix, theirs)
                self.assertEqual(client.get(detail).status_code, 404)
                self.assertEqual(client.patch(detail, {}, format="json").status_code, 404)
                self.assertEqual(client.delete(detail).status_code, 404)
                self.assertTrue(type(theirs).objects.filter(pk=theirs.pk).exists())

    def test_a_workspace_i_am_not_in_is_not_found(self):
        """Same answer as a workspace that does not exist."""
        client = as_user(self.editor)
        for prefix in self.content_prefixes():
            with self.subTest(prefix):
                self.assertEqual(client.get(url(self.other, prefix)).status_code, 404)
                self.assertEqual(
                    client.get(url(self.other, prefix, self.theirs[prefix])).status_code, 404
                )
                self.assertEqual(
                    client.get(f"/workspaces/no-such-place/{prefix}/").status_code, 404
                )

    def test_no_credential_is_a_401_even_when_anonymous_access_is_on(self):
        with override_settings(API_ALLOW_ANONYMOUS=True):
            for prefix in self.content_prefixes():
                with self.subTest(prefix):
                    self.assertEqual(DRFClient().get(url(self.acme, prefix)).status_code, 401)

    def test_superuser_gets_no_bypass(self):
        root = User.objects.create(username="root", is_superuser=True, is_staff=True)
        self.assertEqual(as_user(root).get(url(self.acme, "assets")).status_code, 404)

    def test_detail_actions_are_scoped_too(self):
        client = as_user(self.editor)
        self.assertEqual(
            client.get(url(self.acme, "assets", self.theirs["assets"], "summary")).status_code,
            404,
        )
        self.assertEqual(
            client.get(url(self.acme, "snapshots", self.theirs["snapshots"], "drift")).status_code,
            404,
        )
        response = client.post(
            url(self.acme, "projects", self.theirs["projects"], "instantiate"),
            {"prototype": self.mine["prototypes"].pk, "name": "X", "date": "2026-02-01"},
            format="json",
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.theirs["projects"].snapshots.count(), 1)

    def test_unpaginated_lists_are_scoped(self):
        AssetCategory.objects.create(workspace=self.other, name="Only Theirs")
        Manufacturer.objects.create(workspace=self.other, name="Only Theirs", code="ONLY")
        client = as_user(self.editor)

        categories = client.get(url(self.acme, "assets") + "all_categories/").json()
        self.assertEqual([row["name"] for row in categories], ["Racks"])
        makers = client.get(url(self.acme, "assets") + "all_manufacturers/").json()
        self.assertEqual([row["name"] for row in makers], ["Aurora"])

    def test_summary_counts_only_this_workspace(self):
        payload = as_user(self.editor).get(
            url(self.acme, "assets", self.mine["assets"], "summary")
        ).json()
        self.assertEqual(payload["totals"]["total_installed"], 1)
        self.assertEqual([site["site_id"] for site in payload["sites"]], ["S-1"])


class RoleTests(ContentTestCase):
    """A viewer reads. An editor writes."""

    def test_viewer_can_read_everything(self):
        client = as_user(self.viewer)
        for prefix in self.content_prefixes():
            with self.subTest(prefix):
                self.assertEqual(client.get(url(self.acme, prefix)).status_code, 200)
                self.assertEqual(
                    client.get(url(self.acme, prefix, self.mine[prefix])).status_code, 200
                )

    def test_viewer_cannot_write_anything(self):
        """403, not 404: they are a member and can see the row."""
        client = as_user(self.viewer)
        for prefix in self.content_prefixes():
            mine = self.mine[prefix]
            with self.subTest(prefix):
                detail = url(self.acme, prefix, mine)
                before = type(mine).objects.count()
                self.assertEqual(
                    client.post(url(self.acme, prefix), {}, format="json").status_code, 403
                )
                self.assertEqual(client.patch(detail, {}, format="json").status_code, 403)
                self.assertEqual(client.put(detail, {}, format="json").status_code, 403)
                self.assertEqual(client.delete(detail).status_code, 403)
                self.assertEqual(type(mine).objects.count(), before)

    def test_viewer_cannot_instantiate(self):
        response = as_user(self.viewer).post(
            url(self.acme, "projects", self.mine["projects"], "instantiate"),
            {"prototype": self.mine["prototypes"].pk, "name": "X", "date": "2026-02-01"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.mine["projects"].snapshots.count(), 1)

    def creation_payloads(self):
        mine = self.mine
        return {
            "manufacturers": {"name": "Corvid", "code": "CORV"},
            "categories": {"name": "Cooling"},
            "attributes": {"name": "voltage", "data_type": "int"},
            "attribute-choices": {"attribute": mine["attributes"].pk, "value": "White"},
            "vendors": {"name": "Trellis"},
            "vendor-products": {
                "asset_id": mine["_child"].pk, "vendor_id": mine["vendors"].pk, "cost": "5.00",
            },
            "prototypes": {"code": "NEW", "version": "1.0", "name": "New"},
            "prototype-items": {
                "prototype": mine["prototypes"].pk, "asset_id": mine["_child"].pk, "quantity": 1,
            },
            "sites": {"site_id": "S-2", "name": "Site Two"},
            "projects": {"job_id": "J-2", "name": "Project Two", "site": mine["sites"].pk},
            "snapshots": {
                "project": mine["projects"].pk, "name": "Design", "date": "2026-02-01",
                "prototype": mine["prototypes"].pk,
            },
            "instances": {
                "snapshot": mine["snapshots"].pk,
                "asset": mine["assets"].pk,
                "optional_component_data": [
                    {"asset_component_id": mine["_component"].pk, "quantity": 1}
                ],
            },
            "assets": {
                "type_id": "RK-2",
                "manufacturer_id": mine["manufacturers"].pk,
                "category_id": mine["categories"].pk,
                "model": "R2",
                "name": "Rack Two",
                "file_ids": [mine["files"].pk],
                "component_data": [{"child_asset_id": mine["_child"].pk, "quantity_required": 2}],
                "custom_fields": {"finish": "Black"},
            },
        }

    def test_editor_can_create_and_it_lands_in_this_workspace(self):
        client = as_user(self.editor)
        payloads = self.creation_payloads()
        # Files are uploads rather than JSON; they have their own test below.
        self.assertEqual(sorted([*payloads, "files"]), sorted(self.content_prefixes()))

        for prefix, payload in payloads.items():
            with self.subTest(prefix):
                response = client.post(url(self.acme, prefix), payload, format="json")
                self.assertEqual(response.status_code, 201, response.content)
                created = type(self.mine[prefix]).objects.get(pk=response.json()["id"])
                self.assertEqual(workspace_id_of(created), self.acme.pk)

    def test_editor_can_upload_a_file(self):
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            response = as_user(self.editor).post(
                url(self.acme, "files"),
                {"file": SimpleUploadedFile("cut.pdf", b"%PDF-1.4"), "category": "PDS"},
                format="multipart",
            )
            self.assertEqual(response.status_code, 201, response.content)
            created = AssetFile.objects.get(pk=response.json()["id"])
            self.assertEqual(created.workspace, self.acme)
            # Close the handle so Windows lets the temporary directory go.
            created.file.close()

    def test_editor_can_change_and_delete(self):
        client = as_user(self.editor)
        site = Site.objects.create(workspace=self.acme, site_id="S-9")
        detail = url(self.acme, "sites", site)

        self.assertEqual(client.patch(detail, {"name": "Renamed"}, format="json").status_code, 200)
        site.refresh_from_db()
        self.assertEqual(site.name, "Renamed")
        self.assertEqual(client.delete(detail).status_code, 204)
        self.assertFalse(Site.objects.filter(pk=site.pk).exists())

    def test_editor_can_instantiate_and_read_drift(self):
        client = as_user(self.editor)
        response = client.post(
            url(self.acme, "projects", self.mine["projects"], "instantiate"),
            {"prototype": self.mine["prototypes"].pk, "name": "Stamped", "date": "2026-03-01"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        snapshot = Snapshot.objects.get(pk=response.json()["snapshot"]["id"])
        self.assertEqual(snapshot.project.workspace, self.acme)

        drift = client.get(url(self.acme, "snapshots", snapshot, "drift"))
        self.assertEqual(drift.status_code, 200)
        self.assertTrue(drift.json()["summary"]["is_compliant"])


class CrossWorkspaceLinkTests(ContentTestCase):
    """
    An id from another workspace is refused exactly like an id that does not
    exist. One test per field that takes an id, because each is a separate way
    for one workspace's row to end up serialized into another's response.
    """

    def assert_refused_like_a_missing_id(self, prefix, payload, field, foreign, wrap=None):
        """POST `payload` with `field` set to a foreign id, then to a missing one."""
        client = as_user(self.editor)
        model = type(self.mine[prefix])
        before = model.objects.count()
        wrap = wrap or (lambda value: value)

        foreign_response = client.post(
            url(self.acme, prefix), {**payload, field: wrap(foreign.pk)}, format="json"
        )
        missing_response = client.post(
            url(self.acme, prefix), {**payload, field: wrap(MISSING)}, format="json"
        )

        self.assertEqual(foreign_response.status_code, 400, foreign_response.content)
        self.assertEqual(missing_response.status_code, 400, missing_response.content)
        self.assertEqual(
            foreign_response.content.decode().replace(str(foreign.pk), "ID"),
            missing_response.content.decode().replace(str(MISSING), "ID"),
            "The two refusals differ, which tells a caller the id exists elsewhere.",
        )
        self.assertEqual(model.objects.count(), before)

    def base(self, prefix):
        return RoleTests.creation_payloads(self)[prefix]

    # -- assets ---------------------------------------------------------------

    def test_asset_manufacturer(self):
        self.assert_refused_like_a_missing_id(
            "assets", self.base("assets"), "manufacturer_id", self.theirs["manufacturers"]
        )

    def test_asset_category(self):
        self.assert_refused_like_a_missing_id(
            "assets", self.base("assets"), "category_id", self.theirs["categories"]
        )

    def test_asset_files(self):
        self.assert_refused_like_a_missing_id(
            "assets", self.base("assets"), "file_ids", self.theirs["files"], wrap=lambda v: [v]
        )

    def test_asset_component_child(self):
        self.assert_refused_like_a_missing_id(
            "assets", self.base("assets"), "component_data", self.theirs["_child"],
            wrap=lambda v: [{"child_asset_id": v, "quantity_required": 1}],
        )

    def test_asset_custom_field_defined_only_in_another_workspace(self):
        AssetAttribute.objects.create(workspace=self.other, name="their_field", data_type="str")
        response = as_user(self.editor).post(
            url(self.acme, "assets"),
            {**self.base("assets"), "custom_fields": {"their_field": "x"}},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("custom_fields", response.json())

    def test_changing_an_existing_asset_to_point_elsewhere(self):
        asset = self.mine["assets"]
        response = as_user(self.editor).patch(
            url(self.acme, "assets", asset),
            {"manufacturer_id": self.theirs["manufacturers"].pk},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        asset.refresh_from_db()
        self.assertEqual(asset.manufacturer, self.mine["manufacturers"])

    # -- vendors and standards ------------------------------------------------

    def test_vendor_product_asset(self):
        self.assert_refused_like_a_missing_id(
            "vendor-products", self.base("vendor-products"), "asset_id", self.theirs["assets"]
        )

    def test_vendor_product_vendor(self):
        self.assert_refused_like_a_missing_id(
            "vendor-products", self.base("vendor-products"), "vendor_id", self.theirs["vendors"]
        )

    def test_prototype_item_asset(self):
        self.assert_refused_like_a_missing_id(
            "prototype-items", self.base("prototype-items"), "asset_id", self.theirs["assets"]
        )

    def test_prototype_item_prototype(self):
        self.assert_refused_like_a_missing_id(
            "prototype-items", self.base("prototype-items"), "prototype",
            self.theirs["prototypes"],
        )

    def test_attribute_choice_attribute(self):
        self.assert_refused_like_a_missing_id(
            "attribute-choices", self.base("attribute-choices"), "attribute",
            self.theirs["attributes"],
        )

    # -- projects -------------------------------------------------------------

    def test_project_site(self):
        self.assert_refused_like_a_missing_id(
            "projects", self.base("projects"), "site", self.theirs["sites"]
        )

    def test_snapshot_project(self):
        self.assert_refused_like_a_missing_id(
            "snapshots", self.base("snapshots"), "project", self.theirs["projects"]
        )

    def test_snapshot_prototype(self):
        self.assert_refused_like_a_missing_id(
            "snapshots", self.base("snapshots"), "prototype", self.theirs["prototypes"]
        )

    def test_instance_asset(self):
        payload = {k: v for k, v in self.base("instances").items() if k != "optional_component_data"}
        self.assert_refused_like_a_missing_id(
            "instances", payload, "asset", self.theirs["assets"]
        )

    def test_instance_snapshot(self):
        self.assert_refused_like_a_missing_id(
            "instances", self.base("instances"), "snapshot", self.theirs["snapshots"]
        )

    def test_instance_optional_component(self):
        self.assert_refused_like_a_missing_id(
            "instances", self.base("instances"), "optional_component_data",
            self.theirs["_component"],
            wrap=lambda v: [{"asset_component_id": v, "quantity": 1}],
        )

    def test_instantiate_prototype(self):
        client = as_user(self.editor)
        action = url(self.acme, "projects", self.mine["projects"], "instantiate")
        body = {"name": "X", "date": "2026-02-01"}

        foreign = client.post(
            action, {**body, "prototype": self.theirs["prototypes"].pk}, format="json"
        )
        missing = client.post(action, {**body, "prototype": MISSING}, format="json")

        self.assertEqual(foreign.status_code, 400)
        self.assertEqual(
            foreign.content.decode().replace(str(self.theirs["prototypes"].pk), "ID"),
            missing.content.decode().replace(str(MISSING), "ID"),
        )
        self.assertEqual(self.mine["projects"].snapshots.count(), 1)

    # -- filters --------------------------------------------------------------

    def test_filtering_by_a_foreign_id_is_refused_like_a_missing_one(self):
        """Otherwise 200-and-empty versus 400 says which ids exist elsewhere."""
        client = as_user(self.editor)
        cases = [
            ("instances", "asset", self.theirs["assets"]),
            ("instances", "snapshot", self.theirs["snapshots"]),
            ("snapshots", "project", self.theirs["projects"]),
            ("snapshots", "prototype", self.theirs["prototypes"]),
            ("projects", "site", self.theirs["sites"]),
            ("vendor-products", "vendor", self.theirs["vendors"]),
            ("vendor-products", "asset", self.theirs["assets"]),
            ("prototype-items", "prototype", self.theirs["prototypes"]),
            ("prototype-items", "asset", self.theirs["assets"]),
            ("attribute-choices", "attribute", self.theirs["attributes"]),
        ]
        for prefix, parameter, foreign in cases:
            with self.subTest(f"{prefix}?{parameter}"):
                base = url(self.acme, prefix)
                foreign_response = client.get(f"{base}?{parameter}={foreign.pk}")
                missing_response = client.get(f"{base}?{parameter}={MISSING}")
                self.assertEqual(foreign_response.status_code, 400)
                self.assertEqual(foreign_response.content, missing_response.content)

    # -- below the API --------------------------------------------------------

    def test_the_models_refuse_it_too(self):
        """The admin, the shell and commands do not go through a serializer."""
        with self.assertRaises(ValidationError):
            AssetComponent.objects.create(
                parent_asset=self.mine["assets"], child_asset=self.theirs["_child"]
            )
        with self.assertRaises(ValidationError):
            PrototypeItem.objects.create(
                prototype=self.mine["prototypes"], asset=self.theirs["assets"]
            )
        with self.assertRaises(ValidationError):
            AssetInstance(
                snapshot=self.mine["snapshots"], asset=self.theirs["assets"]
            ).full_clean()
        with self.assertRaises(ValidationError):
            Snapshot(
                project=self.mine["projects"], name="X", date=DATE,
                prototype=self.theirs["prototypes"],
            ).full_clean()
        with self.assertRaises(ValidationError):
            VendorProduct(
                asset=self.theirs["assets"], vendor=self.mine["vendors"], cost=1
            ).full_clean()

        asset = self.mine["assets"]
        asset.manufacturer = self.theirs["manufacturers"]
        with self.assertRaises(ValidationError):
            asset.full_clean()


class UniquenessTests(ContentTestCase):
    """Unique within a workspace; free to repeat across workspaces."""

    CASES = {
        "manufacturers": {"name": "Aurora", "code": "NEW"},
        "categories": {"name": "Racks"},
        "attributes": {"name": "finish", "data_type": "str"},
        "sites": {"site_id": "S-1"},
        "projects": {"job_id": "J-1", "name": "Again"},
        "prototypes": {"code": "STD", "version": "1.0", "name": "Again"},
    }

    def test_the_fixture_already_repeats_every_value_across_workspaces(self):
        for prefix in [*self.CASES, "assets"]:
            mine, theirs = self.mine[prefix], self.theirs[prefix]
            with self.subTest(prefix):
                self.assertNotEqual(mine.pk, theirs.pk)
                self.assertEqual(str(mine), str(theirs))

    def test_a_duplicate_within_the_workspace_is_a_400(self):
        """Not a 500: the constraint includes a column the serializer never sees."""
        client = as_user(self.editor)
        for prefix, payload in self.CASES.items():
            with self.subTest(prefix):
                response = client.post(url(self.acme, prefix), payload, format="json")
                self.assertEqual(response.status_code, 400, response.content)

        response = client.post(
            url(self.acme, "assets"),
            {"type_id": "RK-1", "manufacturer_id": self.mine["manufacturers"].pk,
             "model": "M", "name": "Duplicate"},
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("type_id", response.json())

    def test_type_id_ignores_case(self):
        client = as_user(self.editor)
        payload = {
            "type_id": "rk-1", "manufacturer_id": self.mine["manufacturers"].pk,
            "model": "M", "name": "Duplicate",
        }
        response = client.post(url(self.acme, "assets"), payload, format="json")
        self.assertEqual(response.status_code, 400, response.content)
        # Says which asset has it.
        self.assertEqual(
            response.json()["type_id"],
            [f"An asset with this Type ID already exists: {self.mine['assets']}."],
        )

        # Changing only the case of an asset's own Type ID is not a clash.
        response = client.patch(
            url(self.acme, "assets", self.mine["assets"]), {"type_id": "rk-1"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["type_id"], "rk-1")

        with self.assertRaises(IntegrityError), transaction.atomic():
            Asset.objects.create(
                workspace=self.acme, type_id="Rk-1", manufacturer=self.mine["manufacturers"],
                model="M", name="Duplicate",
            )

    def test_manufacturer_code(self):
        client = as_user(self.editor)
        makers = url(self.acme, "manufacturers")

        response = client.post(makers, {"name": "Corvid", "code": "CORV"}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["code"], "CORV")

        # The same ID in another case is taken, on create and on update.
        response = client.post(makers, {"name": "Corvus", "code": "corv"}, format="json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("code", response.json())
        aurora = url(self.acme, "manufacturers", self.mine["manufacturers"])
        response = client.patch(aurora, {"code": "corv"}, format="json")
        self.assertEqual(response.status_code, 400, response.content)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Manufacturer.objects.create(workspace=self.acme, name="Direct", code="Corv")

        # Another workspace has its own.
        Manufacturer.objects.create(workspace=self.other, name="Corvid", code="CORV")

        response = client.patch(aurora, {"code": "ABCDE"}, format="json")
        self.assertEqual(response.status_code, 400, response.content)

    def test_a_manufacturer_needs_a_code(self):
        client = as_user(self.editor)
        makers = url(self.acme, "manufacturers")
        for payload in ({"name": "One"}, {"name": "One", "code": ""}, {"name": "One", "code": None}):
            with self.subTest(payload):
                response = client.post(makers, payload, format="json")
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn("code", response.json())

        response = client.patch(
            url(self.acme, "manufacturers", self.mine["manufacturers"]), {"code": ""}, format="json"
        )
        self.assertEqual(response.status_code, 400, response.content)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Manufacturer.objects.create(workspace=self.acme, name="Direct")

    def test_suggested_code_is_free_in_this_workspace(self):
        client = as_user(self.editor)
        suggest = url(self.acme, "manufacturers") + "suggest_code/"

        # AURO is taken here, whatever its case.
        Manufacturer.objects.filter(pk=self.mine["manufacturers"].pk).update(code="auro")
        code = client.get(suggest, {"name": "Aurora"}).json()["code"]
        self.assertNotEqual(code, "AURO")
        response = client.post(
            url(self.acme, "manufacturers"), {"name": "Aurora Two", "code": code}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.content)

        # One used only in another workspace is free here, and says nothing about it.
        Manufacturer.objects.create(workspace=self.other, name="Zephyr", code="ZEPH")
        self.assertEqual(client.get(suggest, {"name": "Zephyr"}).json(), {"code": "ZEPH"})

        self.assertEqual(client.get(suggest).status_code, 400)

    def type_ids(self):
        return sorted(self.mine["manufacturers"].assets.values_list("type_id", flat=True))

    def prefixed_assets(self):
        maker = self.mine["manufacturers"]
        for type_id in ("AURO-1", "auro-2", "AUROX-3"):
            Asset.objects.create(
                workspace=self.acme, type_id=type_id, manufacturer=maker, model="M", name=type_id
            )
        return url(self.acme, "manufacturers", maker)

    def test_changing_a_code_can_update_type_ids(self):
        maker = self.prefixed_assets()
        theirs = Asset.objects.create(
            workspace=self.other, type_id="AURO-1", manufacturer=self.theirs["manufacturers"],
            model="M", name="Theirs",
        )
        client = as_user(self.editor)
        before = self.type_ids()

        preview = client.get(maker + "type_id_changes/", {"new_code": "NEW"}).json()
        self.assertEqual(
            {(c["type_id"], c["new_type_id"], c["conflict"]) for c in preview["changes"]},
            {("AURO-1", "NEW-1", False), ("auro-2", "NEW-2", False)},
        )
        self.assertEqual(preview["unchanged_count"], len(before) - 2)
        self.assertEqual(self.type_ids(), before)

        response = client.patch(maker, {"code": "NEW", "update_type_ids": True}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotIn("update_type_ids", response.json())
        expected = {"AURO-1": "NEW-1", "auro-2": "NEW-2"}
        self.assertEqual(self.type_ids(), sorted(expected.get(t, t) for t in before))
        theirs.refresh_from_db()
        self.assertEqual(theirs.type_id, "AURO-1")

    def test_changing_a_code_leaves_type_ids_unless_asked(self):
        maker = self.prefixed_assets()
        before = self.type_ids()
        response = as_user(self.editor).patch(maker, {"code": "NEW"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.type_ids(), before)

    def test_changing_only_the_case_of_a_code_updates_type_ids(self):
        maker = self.prefixed_assets()
        response = as_user(self.editor).patch(
            maker, {"code": "auro", "update_type_ids": True}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("auro-1", self.type_ids())

    def test_a_taken_type_id_stops_the_whole_change(self):
        maker = self.prefixed_assets()
        Asset.objects.create(
            workspace=self.acme, type_id="new-2", manufacturer=self.mine["manufacturers"],
            model="M", name="In the way",
        )
        before = self.type_ids()
        client = as_user(self.editor)
        preview = client.get(maker + "type_id_changes/", {"new_code": "NEW"}).json()
        self.assertEqual([c["new_type_id"] for c in preview["changes"] if c["conflict"]], ["NEW-2"])

        response = client.patch(maker, {"code": "NEW", "update_type_ids": True}, format="json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("NEW-2", response.json()["update_type_ids"])
        self.mine["manufacturers"].refresh_from_db()
        self.assertEqual(self.mine["manufacturers"].code, "AURO")
        self.assertEqual(self.type_ids(), before)

    def test_previewing_a_code_that_cannot_be_saved_is_a_400(self):
        Manufacturer.objects.create(workspace=self.acme, name="Taken", code="TKN")
        maker = url(self.acme, "manufacturers", self.mine["manufacturers"])
        for code in ("", "tkn", "ABCDE"):
            with self.subTest(code):
                response = as_user(self.editor).get(maker + "type_id_changes/", {"new_code": code})
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn("code", response.json())

    def test_an_asset_form_can_send_several_files(self):
        """The web app saves an asset as multipart, repeating file_ids."""
        files = [
            AssetFile.objects.create(workspace=self.acme, file=f"assets/files/{n}.txt").pk
            for n in range(2)
        ]
        response = as_user(self.editor).patch(
            url(self.acme, "assets", self.mine["assets"]),
            {"name": "Rack", "file_ids": files}, format="multipart",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertCountEqual([f["id"] for f in response.json()["files"]], files)

    def test_renaming_onto_an_existing_value_is_a_400(self):
        other = Site.objects.create(workspace=self.acme, site_id="S-2")
        response = as_user(self.editor).patch(
            url(self.acme, "sites", other), {"site_id": "S-1"}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_saving_a_row_unchanged_is_not_a_clash_with_itself(self):
        response = as_user(self.editor).patch(
            url(self.acme, "sites", self.mine["sites"]), {"site_id": "S-1"}, format="json"
        )
        self.assertEqual(response.status_code, 200)

    def test_a_prototype_version_can_be_added_alongside_another(self):
        response = as_user(self.editor).post(
            url(self.acme, "prototypes"),
            {"code": "STD", "version": "2.0", "name": "Standard"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)


class OldRouteTests(ContentTestCase):
    """`/assets/` and the rest: read-only, and Open Ephany only."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shared = build_content(cls.open)

    def old(self, prefix, obj=None, action=None):
        path = f"/{prefix}/"
        if obj is not None:
            path += f"{obj.pk}/"
        if action:
            path += f"{action}/"
        return path

    def test_lists_show_only_the_open_workspace(self):
        client = as_user(self.editor)
        for prefix in self.content_prefixes():
            with self.subTest(prefix):
                response = client.get(self.old(prefix))
                self.assertEqual(response.status_code, 200)
                ids = [row["id"] for row in response.json()["results"]]
                self.assertIn(self.shared[prefix].pk, ids)
                self.assertNotIn(self.mine[prefix].pk, ids)
                self.assertNotIn(self.theirs[prefix].pk, ids)

    def test_a_row_from_my_own_workspace_is_not_found_here(self):
        """Even to its editor: these routes are the open workspace, nothing else."""
        client = as_user(self.editor)
        for prefix in self.content_prefixes():
            with self.subTest(prefix):
                self.assertEqual(client.get(self.old(prefix, self.mine[prefix])).status_code, 404)
                self.assertEqual(
                    client.get(self.old(prefix, self.shared[prefix])).status_code, 200
                )

    def test_every_write_is_refused(self):
        """Even from an admin of the open workspace."""
        admin = User.objects.create(username="open-admin")
        Membership.objects.filter(user=admin, workspace=self.open).update(role=Role.ADMIN)
        client = as_user(admin)

        for prefix in self.content_prefixes():
            shared = self.shared[prefix]
            with self.subTest(prefix):
                before = type(shared).objects.count()
                detail = self.old(prefix, shared)
                self.assertEqual(client.post(self.old(prefix), {}, format="json").status_code, 405)
                self.assertEqual(client.patch(detail, {}, format="json").status_code, 405)
                self.assertEqual(client.put(detail, {}, format="json").status_code, 405)
                self.assertEqual(client.delete(detail).status_code, 405)
                self.assertEqual(type(shared).objects.count(), before)

    def test_instantiate_is_refused(self):
        admin = User.objects.create(username="open-admin")
        Membership.objects.filter(user=admin, workspace=self.open).update(role=Role.ADMIN)
        response = as_user(admin).post(
            self.old("projects", self.shared["projects"], "instantiate"),
            {"prototype": self.shared["prototypes"].pk, "name": "X", "date": "2026-02-01"},
            format="json",
        )
        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.shared["projects"].snapshots.count(), 1)

    def test_read_actions_still_work(self):
        client = as_user(self.editor)
        summary = client.get(self.old("assets", self.shared["assets"], "summary"))
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.json()["totals"]["total_installed"], 1)

        categories = client.get(self.old("assets") + "all_categories/").json()
        self.assertEqual([row["id"] for row in categories], [self.shared["categories"].pk])

        self.assertEqual(
            client.get(self.old("assets", self.mine["assets"], "summary")).status_code, 404
        )

    @override_settings(API_ALLOW_ANONYMOUS=False)
    def test_they_keep_the_permission_they_always_had(self):
        self.assertEqual(DRFClient().get(self.old("assets")).status_code, 401)
        key = APIClient.objects.create(name="plugin").key
        self.assertEqual(with_key(key).get(self.old("assets")).status_code, 200)

    @override_settings(API_ALLOW_ANONYMOUS=True)
    def test_anonymous_reads_work_in_development(self):
        response = DRFClient().get(self.old("assets"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 2)


@override_settings(API_ALLOW_ANONYMOUS=False)
class APIKeyTests(ContentTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.bound = APIClient.objects.create(name="acme sync", workspace=cls.acme)
        cls.unbound = APIClient.objects.create(name="old plugin")

    def test_a_workspace_key_reads_and_writes_its_workspace(self):
        client = with_key(self.bound.key)
        self.assertEqual(client.get(url(self.acme, "assets")).status_code, 200)

        response = client.post(url(self.acme, "manufacturers"), {"name": "Corvid", "code": "CORV"}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(Manufacturer.objects.get(name="Corvid").workspace, self.acme)

    def test_a_workspace_key_cannot_reach_another_workspace(self):
        client = with_key(self.bound.key)
        self.assertEqual(client.get(url(self.other, "assets")).status_code, 404)
        self.assertEqual(
            client.get(url(self.acme, "assets", self.theirs["assets"])).status_code, 404
        )
        self.assertEqual(client.get("/workspaces/no-such-place/assets/").status_code, 404)

    def test_a_workspace_key_cannot_link_across_workspaces(self):
        response = with_key(self.bound.key).post(
            url(self.acme, "projects"),
            {"job_id": "J-9", "name": "P", "site": self.theirs["sites"].pk},
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_a_workspace_key_is_not_a_person(self):
        """It edits content. It does not manage members or list workspaces."""
        client = with_key(self.bound.key)
        self.assertEqual(client.get(f"/workspaces/{self.acme.slug}/members/").status_code, 403)
        self.assertEqual(client.get("/workspaces/").status_code, 403)

    def test_a_key_without_a_workspace_is_refused_on_workspace_routes(self):
        """The same answer for a real slug and a made-up one."""
        client = with_key(self.unbound.key)
        real = client.get(url(self.acme, "assets"))
        made_up = client.get("/workspaces/no-such-place/assets/")
        self.assertEqual(real.status_code, 403)
        self.assertEqual(real.content, made_up.content)

    def test_a_key_without_a_workspace_keeps_the_old_routes_read_only(self):
        client = with_key(self.unbound.key)
        self.assertEqual(client.get("/assets/").status_code, 200)
        self.assertEqual(client.post("/manufacturers/", {"name": "X"}, format="json").status_code, 405)

    def test_an_inactive_key_is_refused_everywhere(self):
        self.bound.is_active = False
        self.bound.save()
        client = with_key(self.bound.key)
        self.assertEqual(client.get(url(self.acme, "assets")).status_code, 403)
        self.assertEqual(client.get("/assets/").status_code, 403)

    def test_create_apikey_can_bind_a_workspace(self):
        out = StringIO()
        call_command("create_apikey", "cli key", "--workspace", self.acme.slug, stdout=out)
        self.assertEqual(APIClient.objects.get(name="cli key").workspace, self.acme)

        call_command("create_apikey", "plain key", stdout=StringIO())
        self.assertIsNone(APIClient.objects.get(name="plain key").workspace)

        with self.assertRaises(CommandError):
            call_command("create_apikey", "bad", "--workspace", "no-such-place", stdout=StringIO())
        self.assertFalse(APIClient.objects.filter(name="bad").exists())
