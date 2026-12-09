"""
`--workspace` for management commands.

Commands write through the ORM, where nothing supplies a workspace for them
the way a URL does for the API. Each one that creates or looks up content
takes the workspace as an option, defaulting to the open one, which is where
all data lived before workspaces existed.
"""

from django.core.management.base import CommandError

from .models import OPEN_WORKSPACE_SLUG, Workspace


def add_workspace_argument(parser):
    parser.add_argument(
        "--workspace",
        default=OPEN_WORKSPACE_SLUG,
        metavar="SLUG",
        help=f"Slug of the workspace to work in. Defaults to '{OPEN_WORKSPACE_SLUG}'.",
    )


def workspace_from_options(options):
    slug = options["workspace"]
    if slug == OPEN_WORKSPACE_SLUG:
        return Workspace.objects.open()
    try:
        return Workspace.objects.get(slug=slug)
    except Workspace.DoesNotExist:
        known = ", ".join(Workspace.objects.values_list("slug", flat=True)) or "none"
        raise CommandError(f"No workspace with slug '{slug}'. Existing: {known}.")
