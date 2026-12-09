from django.contrib import admin

from .models import APIClient, Membership, Workspace


class MembershipInline(admin.TabularInline):
    model = Membership
    extra = 0
    autocomplete_fields = ["user"]


@admin.register(Workspace)
class WorkspaceAdmin(admin.ModelAdmin):
    """
    Where a superuser sees every workspace. Through the API they see only the
    ones they belong to, like anyone else.
    """

    list_display = ("name", "slug", "member_count", "created_by", "created_at")
    search_fields = ("name", "slug")
    readonly_fields = ("created_at",)
    inlines = [MembershipInline]

    @admin.display(description="Members")
    def member_count(self, obj):
        return obj.memberships.count()

    def get_readonly_fields(self, request, obj=None):
        # The slug is part of every URL under the workspace, and the open
        # workspace is found by its slug, so it is fixed once saved.
        if obj is not None:
            return (*self.readonly_fields, "slug")
        return self.readonly_fields

    def has_delete_permission(self, request, obj=None):
        # Every user belongs to the open workspace; deleting it would leave
        # sign-up recreating an empty one with no admin.
        if obj is not None and obj.is_open:
            return False
        return super().has_delete_permission(request, obj)


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "workspace", "role", "created_at")
    list_filter = ("role", "workspace")
    search_fields = ("user__username", "user__email", "workspace__name")
    autocomplete_fields = ["user", "workspace"]


@admin.register(APIClient)
class APIClientAdmin(admin.ModelAdmin):
    """
    Where a key is given a workspace, or switched off.

    The key itself is shown once the client is saved and cannot be edited: it
    is generated, and changing it by hand would only ever be a mistake.
    """

    list_display = ("name", "workspace", "is_active", "created_at")
    list_filter = ("is_active", "workspace")
    search_fields = ("name",)
    readonly_fields = ("key", "created_at")
    autocomplete_fields = ["workspace"]
