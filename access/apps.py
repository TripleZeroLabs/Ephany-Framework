from django.apps import AppConfig


class AccessConfig(AppConfig):
    name = 'access'

    def ready(self):
        # These modules register things as a side effect of import: the system
        # checks, the drf-spectacular auth extension, and the signal that puts
        # each new user in the open workspace. None is referenced by name
        # anywhere else, so without these imports they are silently inert.
        from . import checks  # noqa: F401
        from . import schema  # noqa: F401
        from . import signals  # noqa: F401
