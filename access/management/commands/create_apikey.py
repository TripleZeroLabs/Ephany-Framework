from django.core.management.base import BaseCommand, CommandError

from access.models import APIClient, Workspace


class Command(BaseCommand):
    help = (
        "Create an API key. With --workspace the key can read and write that "
        "workspace's content as an editor; without it the key is limited to "
        "the read-only top-level routes."
    )

    def add_arguments(self, parser):
        parser.add_argument("name", type=str, help="Name for this API client")
        parser.add_argument(
            "--workspace",
            metavar="SLUG",
            default=None,
            help="Slug of the workspace this key works in, e.g. open-ephany.",
        )

    def handle(self, *args, **options):
        name = options["name"]

        workspace = None
        if options["workspace"]:
            try:
                workspace = Workspace.objects.get(slug=options["workspace"])
            except Workspace.DoesNotExist:
                known = ", ".join(Workspace.objects.values_list("slug", flat=True)) or "none"
                raise CommandError(
                    f"No workspace with slug '{options['workspace']}'. Existing: {known}."
                )

        client = APIClient.objects.create(name=name, workspace=workspace)
        self.stdout.write(self.style.SUCCESS(f"Created API client '{name}'"))
        if workspace:
            self.stdout.write(
                f"Workspace: {workspace.name} (/api/workspaces/{workspace.slug}/), as an editor"
            )
        else:
            self.stdout.write(
                "No workspace: read-only, top-level routes only. "
                "Pass --workspace <slug> for a key that can write."
            )
        self.stdout.write(self.style.WARNING("API key (store this somewhere safe):"))
        self.stdout.write(client.key)
