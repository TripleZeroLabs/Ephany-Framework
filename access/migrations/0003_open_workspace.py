"""
Create the open workspace and put every existing user in it.

Users created after this migration are added by the signal in
access/signals.py. This covers the ones who were already here.
"""

from django.conf import settings
from django.db import migrations

# Literals, not imports from access.models: a migration must keep meaning what
# it meant when it was written, even if those constants later change.
OPEN_WORKSPACE_SLUG = "open-ephany"
OPEN_WORKSPACE_NAME = "Open Ephany"


def create_open_workspace(apps, schema_editor):
    Workspace = apps.get_model("access", "Workspace")
    Membership = apps.get_model("access", "Membership")
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))

    workspace, _ = Workspace.objects.get_or_create(
        slug=OPEN_WORKSPACE_SLUG, defaults={"name": OPEN_WORKSPACE_NAME}
    )

    # Superusers already had the run of everything, so they administer the
    # open workspace. Everyone else becomes a viewer and is promoted by hand:
    # until now any account could change any data, and carrying that forward
    # silently is the opposite of what adding roles is for.
    for user in User.objects.all():
        Membership.objects.get_or_create(
            workspace=workspace,
            user=user,
            defaults={"role": "admin" if user.is_superuser else "viewer"},
        )


def remove_open_workspace(apps, schema_editor):
    # Memberships go with it by cascade.
    apps.get_model("access", "Workspace").objects.filter(slug=OPEN_WORKSPACE_SLUG).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("access", "0002_workspaces"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(create_open_workspace, remove_open_workspace),
    ]
