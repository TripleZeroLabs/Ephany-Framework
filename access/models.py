import secrets

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.text import slugify

# The workspace every user belongs to. It is found by slug, never by name or
# id, so renaming it is safe and a fresh database does not depend on row order.
OPEN_WORKSPACE_SLUG = "open-ephany"
OPEN_WORKSPACE_NAME = "Open Ephany"

# Slugs no workspace may have. The web app puts the workspace slug first in its
# page addresses (`/acme/assets`), beside pages of its own (`/login`,
# `/profile`). A workspace called "login" would make its pages unreachable.
# The content section names are here too, so an old link such as `/assets` can
# be recognised as one and sent to the default workspace.
RESERVED_SLUGS = frozenset({
    # Pages of the web app, and paths a server in front of it may serve.
    "admin", "api", "docs", "help", "login", "logout", "media", "new",
    "profile", "settings", "signup", "static", "w", "workspaces",
    # Content sections, with and without list pages.
    "assets", "attribute-choices", "attributes", "categories", "files",
    "instances", "manufacturers", "projects", "prototype-items", "prototypes",
    "sites", "snapshots", "vendor-products", "vendors",
})


def validate_slug_not_reserved(value):
    if value in RESERVED_SLUGS:
        raise ValidationError(
            f"'{value}' is reserved: the web app uses it in its own page addresses.",
            code="reserved",
        )


class WorkspaceManager(models.Manager):
    def open(self):
        """
        The shared workspace, created on first use.

        The migration creates it, so in a migrated database this is a plain
        read. Creating it here as well means deleting the row by hand cannot
        leave sign-up broken.
        """
        workspace, _ = self.get_or_create(
            slug=OPEN_WORKSPACE_SLUG, defaults={"name": OPEN_WORKSPACE_NAME}
        )
        return workspace

    def for_user(self, user):
        return self.filter(memberships__user=user)


class Workspace(models.Model):
    """
    A boundary around a set of data and the people allowed to touch it.

    The slug appears in URLs (`/api/workspaces/{slug}/...`), so it is fixed at
    creation. Clients store those URLs; a slug that could change would break
    them without any error on the side that changed it.
    """

    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100, unique=True, validators=[validate_slug_not_reserved])
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = WorkspaceManager()

    class Meta:
        # slug is unique, so this is already a total order.
        ordering = ["slug"]

    def __str__(self):
        return self.name

    @property
    def is_open(self):
        return self.slug == OPEN_WORKSPACE_SLUG

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self.unused_slug(self.name)
        super().save(*args, **kwargs)

    @classmethod
    def unused_slug(cls, name):
        """
        `acme`, then `acme-2`, `acme-3`... so two teams can share a name.

        A reserved name is numbered the same way: "Projects" becomes
        `projects-2`, never `projects`.
        """
        base = slugify(name)[:90] or "workspace"
        slug, n = base, 1
        while slug in RESERVED_SLUGS or cls.objects.filter(slug=slug).exists():
            n += 1
            slug = f"{base}-{n}"
        return slug

    def membership_for(self, user):
        if not user or not user.is_authenticated:
            return None
        return self.memberships.filter(user=user).first()


class Role(models.TextChoices):
    ADMIN = "admin", "Admin"
    EDITOR = "editor", "Editor"
    VIEWER = "viewer", "Viewer"


class Membership(models.Model):
    """
    One user's role in one workspace. A user may hold many of these.

    What a role allows is answered here, by `can_edit` and `can_manage_members`,
    rather than by comparing role names at each call site. A fourth role, or a
    change to what Editor means, is then one edit instead of a search.
    """

    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="memberships"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="workspace_memberships",
    )
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.VIEWER)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "user"], name="one_membership_per_user_per_workspace"
            )
        ]
        # Ends in a unique field so pagination cannot repeat or drop rows.
        ordering = ["id"]

    def __str__(self):
        return f"{self.user} in {self.workspace} ({self.role})"

    @property
    def can_edit(self):
        """Create, change and delete the workspace's content."""
        return self.role in (Role.ADMIN, Role.EDITOR)

    @property
    def can_manage_members(self):
        """Add and remove people, and change their roles."""
        return self.role == Role.ADMIN

    def is_last_admin(self):
        if self.role != Role.ADMIN:
            return False
        return not (
            Membership.objects.filter(workspace=self.workspace, role=Role.ADMIN)
            .exclude(pk=self.pk)
            .exists()
        )


class WorkspaceOwned(models.Model):
    """
    Base for a model whose rows belong to exactly one workspace.

    Only top-level models inherit this. A dependent model (a snapshot, a
    prototype item, a vendor product) takes its workspace from its parent and
    declares the path to it as WORKSPACE_PATH instead of carrying a second
    copy that could disagree with the parent's.

    There is deliberately no default. A row created without a workspace should
    fail loudly; one that silently landed in the open workspace would be
    private data published to every user.

    PROTECT, because deleting a workspace must never quietly take its catalog
    and projects with it.
    """

    workspace = models.ForeignKey(
        "access.Workspace", on_delete=models.PROTECT, related_name="+"
    )

    # The lookup from this model to its workspace. See access/scoping.py.
    WORKSPACE_PATH = "workspace"

    class Meta:
        abstract = True


class APIClient(models.Model):
    name = models.CharField(max_length=100)
    key = models.CharField(max_length=64, unique=True, editable=False)
    is_active = models.BooleanField(default=True)
    # The workspace this key works in, as an editor. Empty means the key
    # predates workspaces: it keeps what it could always reach, the top-level
    # routes, which are now read-only and show the open workspace.
    #
    # CASCADE: a key exists to reach one workspace. Without it the key would
    # fall back to the top-level routes, quietly changing what it reads.
    workspace = models.ForeignKey(
        "access.Workspace",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="api_clients",
        help_text="Leave empty for a key limited to the read-only top-level routes.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self.key:
            # Generates a random URL-safe key once, when the row is created
            self.key = secrets.token_urlsafe(32)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name
