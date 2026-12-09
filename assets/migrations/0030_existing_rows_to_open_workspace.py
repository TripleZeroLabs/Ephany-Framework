"""
Put every row that existed before workspaces into Open Ephany.

Until now there was one shared pool of data that every user could see. The
open workspace is the one every user belongs to, so moving the pool there
changes who can see it as little as possible.
"""

from django.db import migrations

# A literal, not an import from access.models: a migration must keep meaning
# what it meant when it was written.
OPEN_WORKSPACE_SLUG = "open-ephany"

MODELS = ["Manufacturer", "AssetFile", "AssetCategory", "AssetAttribute", "Asset", "Vendor", "Prototype"]


def assign(apps, schema_editor):
    Workspace = apps.get_model("access", "Workspace")
    workspace, _ = Workspace.objects.get_or_create(
        slug=OPEN_WORKSPACE_SLUG, defaults={"name": "Open Ephany"}
    )
    for name in MODELS:
        apps.get_model("assets", name).objects.filter(workspace__isnull=True).update(
            workspace=workspace
        )


class Migration(migrations.Migration):

    dependencies = [
        ("assets", "0029_add_workspace"),
        ("access", "0003_open_workspace"),
    ]

    operations = [
        # Nothing to undo: reversing the previous migration drops the column.
        migrations.RunPython(assign, migrations.RunPython.noop),
    ]
