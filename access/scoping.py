"""
Which workspace a row belongs to, asked one way everywhere.

A top-level model (Asset, Project, Manufacturer...) has a `workspace` foreign
key. A dependent model (Snapshot, PrototypeItem, VendorProduct...) has none and
belongs to whatever its parent belongs to. Each model states how to reach its
workspace in a `WORKSPACE_PATH` class attribute:

    Asset.WORKSPACE_PATH          = "workspace"
    Snapshot.WORKSPACE_PATH       = "project__workspace"
    AssetInstance.WORKSPACE_PATH  = "snapshot__project__workspace"

Views, serializers, filters and model validation all go through the helpers
here, so "is this row in that workspace?" has a single definition. A model
without a WORKSPACE_PATH is refused rather than treated as visible to all: the
failure to guard against is a new model or foreign key that nobody remembered
to scope, and that should be an error on the first request, not a leak.

This module imports no models, so models can import it.
"""

from django.core.exceptions import ImproperlyConfigured, ValidationError


def workspace_path(model):
    path = getattr(model, "WORKSPACE_PATH", None)
    if path is None:
        raise ImproperlyConfigured(
            f"{model.__name__} has no WORKSPACE_PATH, so it cannot be limited to "
            "a workspace. Inherit WorkspaceOwned, or set WORKSPACE_PATH to the "
            "lookup that reaches its parent's workspace."
        )
    return path


def is_scoped(model):
    return getattr(model, "WORKSPACE_PATH", None) is not None


def in_workspace(queryset, workspace):
    """The rows of `queryset` that belong to `workspace`."""
    return queryset.filter(**{workspace_path(queryset.model): workspace})


def workspace_id_of(obj):
    """The id of the workspace `obj` belongs to, following its parents."""
    *parents, last = workspace_path(type(obj)).split("__")
    for name in parents:
        obj = getattr(obj, name)
        if obj is None:
            return None
    return getattr(obj, f"{last}_id")


def require_same_workspace(workspace_id, **related):
    """
    Refuse a link between rows of different workspaces.

    Called from model `clean()` as the last line of defence: the API narrows
    every related field before this is reached, but the Django admin, the
    shell and management commands do not go through the API.
    """
    if workspace_id is None:
        return
    errors = {}
    for field, obj in related.items():
        if obj is not None and workspace_id_of(obj) != workspace_id:
            errors[field] = "This belongs to a different workspace."
    if errors:
        raise ValidationError(errors)
