"""
Every new user joins the open workspace.

Done on the user's post_save rather than in the sign-up view because accounts
are created in several places — the API, the Django admin, `createsuperuser`,
seed commands — and a user who missed this step would belong to nothing.
"""

from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Membership, Role, Workspace


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def join_open_workspace(sender, instance, created, raw=False, **kwargs):
    # raw: loading a fixture, which brings its own membership rows.
    if not created or raw:
        return

    # Viewer by default: sign-up is open to anyone, and the open workspace
    # holds shared data, so a new account must not be able to change it.
    #
    # A superuser created on a fresh database is the exception. Nobody else
    # exists yet to promote them, and without this the open workspace would
    # have no admin at all.
    role = Role.ADMIN if instance.is_superuser else Role.VIEWER

    Membership.objects.get_or_create(
        workspace=Workspace.objects.open(),
        user=instance,
        defaults={"role": role},
    )
