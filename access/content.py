"""
The one place content is tied to a workspace.

Every viewset that serves assets, projects or anything else a workspace owns
is built from the pieces here, so the rules are written once:

  * the workspace comes from the URL, and the caller must belong to it
  * a list or a lookup only ever sees that workspace's rows
  * a new row is created in that workspace
  * a viewer reads; an editor or admin writes
  * a related id (a manufacturer, a snapshot, a prototype...) only resolves
    if it is in that workspace too

The last rule is the one most likely to leak. Filtering what a caller can
*list* is not enough if they can still *link* to a row they cannot see: an
asset pointed at another workspace's manufacturer would serialize that
manufacturer straight back to them. So narrowing is automatic for every
related field, and a field whose model cannot be narrowed is an error.
"""

from django_filters.rest_framework import DjangoFilterBackend
from django.db.models import UniqueConstraint
from django.db.models.functions import Lower
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import OpenApiParameter
from rest_framework import serializers
from rest_framework.relations import ManyRelatedField, RelatedField

from .models import Workspace
from .permissions import HasAPIKeyOrAuthenticated, IsWorkspaceMember, ViewerReadOnly
from .scoping import in_workspace, is_scoped, workspace_path

DEPRECATION_NOTE = (
    "**Deprecated.** This route is read-only and returns the Open Ephany "
    "workspace only. Use the same path under "
    "`/workspaces/{workspace_slug}/` instead; this one will be removed."
)


# --- Serializers -------------------------------------------------------------

class WorkspaceScopedSerializer(serializers.Serializer):
    """
    Mixin for any serializer that accepts ids of workspace-owned rows.

    Limits every writable related field to the workspace in the serializer
    context, which the view puts there. That covers explicit
    PrimaryKeyRelatedFields, the ones ModelSerializer builds for foreign keys,
    and `many=True` relations. An id from another workspace then fails exactly
    as an id that does not exist: 400, "object does not exist". The caller
    learns nothing about what other workspaces hold.

    Used without a workspace (schema generation, or a nested read-only use)
    no related id resolves at all, which is the safe way to be wrong.
    """

    @property
    def workspace(self):
        return self.context.get("workspace")

    def get_fields(self):
        fields = super().get_fields()
        workspace = self.workspace
        for field in fields.values():
            relation = field.child_relation if isinstance(field, ManyRelatedField) else field
            if not isinstance(relation, RelatedField) or relation.queryset is None:
                continue  # not a relation, or read-only
            if workspace is None:
                relation.queryset = relation.queryset.none()
            else:
                # Raises for a model with no WORKSPACE_PATH, so a new foreign
                # key cannot be added without deciding how it is scoped.
                relation.queryset = in_workspace(relation.queryset, workspace)
        return fields

    def validate(self, attrs):
        attrs = super().validate(attrs)
        self._check_unique_in_workspace(attrs)
        return attrs

    def _check_unique_in_workspace(self, attrs):
        """
        Answer a duplicate with a 400 instead of a database error.

        `type_id`, `job_id` and the rest are unique per workspace, enforced by
        constraints that include the `workspace` column. That column is not a
        serializer field (the view supplies it), so DRF cannot build its usual
        uniqueness validator and a duplicate would otherwise surface as an
        IntegrityError.
        """
        model = getattr(getattr(self, "Meta", None), "model", None)
        workspace = self.workspace
        if model is None or workspace is None or workspace_path(model) != "workspace":
            return

        for constraint in model._meta.constraints:
            if not isinstance(constraint, UniqueConstraint):
                continue
            # Field name -> the lookup the constraint compares it with.
            lookups = {name: name for name in constraint.fields}
            for expression in constraint.expressions:
                if isinstance(expression, Lower):
                    name = expression.source_expressions[0].name
                    lookups[name] = f"{name}__iexact"
                else:
                    lookups[expression.name] = expression.name
            if lookups.pop("workspace", None) is None:
                continue
            names = list(lookups)
            if not any(name in attrs for name in names):
                continue  # a partial update that touches none of them

            values = {
                name: attrs[name] if name in attrs else getattr(self.instance, name, None)
                for name in names
            }
            clash = model.objects.filter(
                workspace=workspace, **{lookups[name]: value for name, value in values.items()}
            )
            if self.instance is not None:
                clash = clash.exclude(pk=self.instance.pk)
            existing = clash.first()
            if existing is not None:
                label = model._meta.verbose_name
                article = "An" if label[0].lower() in "aeiou" else "A"
                described = " and ".join(
                    str(model._meta.get_field(name).verbose_name) for name in names
                )
                raise serializers.ValidationError(
                    {names[0]: f"{article} {label} with this {described} already exists: {existing}."}
                )


# --- Filtering ---------------------------------------------------------------

class WorkspaceFilterBackend(DjangoFilterBackend):
    """
    DjangoFilterBackend whose foreign-key filters only know this workspace.

    `?asset=7` is validated against a queryset of assets before it filters
    anything. Left alone that queryset is every asset in the system, so an id
    from another workspace returned an empty list while a made-up id returned
    400 — which tells a caller which ids exist elsewhere.
    """

    def get_filterset(self, request, queryset, view):
        filterset = super().get_filterset(request, queryset, view)
        workspace = getattr(view, "workspace", None)
        if filterset is None or workspace is None:
            return filterset

        for filter_ in filterset.filters.values():
            related = getattr(filter_, "queryset", None)
            if related is not None and is_scoped(related.model):
                filter_.queryset = in_workspace(related, workspace)
        return filterset


# --- Schema ------------------------------------------------------------------

def _resource_tag(path):
    """`/workspaces/{workspace_slug}/assets/{id}/` -> `assets`."""
    parts = [part for part in path.split("/") if part and not part.startswith("{")]
    if "workspaces" in parts:
        parts = parts[parts.index("workspaces") + 1:]
    return parts[0] if parts else "workspaces"


class WorkspaceAutoSchema(AutoSchema):
    """Groups workspace routes by resource, as the old routes are grouped."""

    def get_tags(self):
        return [_resource_tag(self.path)]

    def get_override_parameters(self):
        return [
            *super().get_override_parameters(),
            OpenApiParameter(
                "workspace_slug", str, OpenApiParameter.PATH,
                description="The workspace's slug.",
            ),
        ]


class LegacyAutoSchema(AutoSchema):
    """Marks every operation on an old top-level route as deprecated."""

    def is_deprecated(self):
        return True

    def get_description(self):
        original = super().get_description()
        return f"{DEPRECATION_NOTE}\n\n{original}" if original else DEPRECATION_NOTE


# --- Views -------------------------------------------------------------------

class WorkspaceScopedViewMixin:
    """
    What a view does once it knows its workspace.

    Shared by the workspace routes and the old top-level ones, which differ
    only in how `self.workspace` gets set. Everything about *using* it lives
    here so the two cannot drift apart.
    """

    def get_queryset(self):
        workspace = getattr(self, "workspace", None)
        if workspace is None:
            # Schema generation builds the view without a request. Anything
            # else that got here without a workspace sees nothing.
            return super().get_queryset().none()
        return in_workspace(super().get_queryset(), workspace)

    def scoped(self, queryset):
        """For actions that query a model other than the view's own."""
        workspace = getattr(self, "workspace", None)
        if workspace is None:
            return queryset.none()
        return in_workspace(queryset, workspace)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["workspace"] = getattr(self, "workspace", None)
        return context

    def perform_create(self, serializer):
        # Top-level models are given the workspace here. Dependent models
        # have no such column: their parent was already narrowed to this
        # workspace by the serializer, and that is what places them.
        if workspace_path(serializer.Meta.model) == "workspace":
            serializer.save(workspace=self.workspace)
        else:
            serializer.save()


class WorkspaceContentMixin(WorkspaceScopedViewMixin):
    """
    For viewsets served under `/workspaces/{workspace_slug}/`.

    IsWorkspaceMember sets `self.workspace` and `self.membership` from the URL
    and the caller, and answers 404 for a workspace they are not in.
    ViewerReadOnly then lets a viewer read and refuses their writes with 403:
    they are a member, so pretending the workspace is not there would be wrong.
    """

    permission_classes = [IsWorkspaceMember, ViewerReadOnly]
    schema = WorkspaceAutoSchema()


class LegacyOpenWorkspaceMixin(WorkspaceScopedViewMixin):
    """
    For the old top-level routes (`/assets/` and the rest).

    Read-only, and fixed to the open workspace. They stay because the Revit
    plugin and the sync scripts still call them; they can be removed once
    those have moved to the workspace routes.

    The permission is the one these routes always had, so an API key with no
    workspace keeps working here. Writing was dropped rather than kept for
    the open workspace's editors, because a route with no workspace in its
    URL is exactly where a client would write to the wrong place by accident.
    """

    permission_classes = [HasAPIKeyOrAuthenticated]
    http_method_names = ["get", "head", "options"]
    schema = LegacyAutoSchema()

    def initial(self, request, *args, **kwargs):
        self.workspace = Workspace.objects.open()
        self.membership = None
        super().initial(request, *args, **kwargs)


def legacy(viewset):
    """
    The read-only, open-workspace twin of a workspace viewset.

    A subclass with the legacy mixin first, so its permission, allowed methods
    and schema win while the queryset, filters, search, ordering, serializer
    and actions are inherited unchanged. The two routes cannot disagree about
    what a response looks like.
    """
    if not issubclass(viewset, WorkspaceContentMixin):
        raise TypeError(f"{viewset.__name__} does not use WorkspaceContentMixin.")
    return type(
        f"Legacy{viewset.__name__}",
        (LegacyOpenWorkspaceMixin, viewset),
        {"__doc__": viewset.__doc__, "__module__": viewset.__module__},
    )
