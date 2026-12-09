from django.contrib.auth import get_user_model
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import RESERVED_SLUGS, Membership, Role, Workspace

User = get_user_model()


class AuthTokenResponseSerializer(serializers.Serializer):
    """
    The body returned by POST /api/login/.

    Declared so the response is described in the OpenAPI schema. The view
    builds the dict by hand; keep this in step with it.
    """

    token = serializers.CharField(
        help_text='Send as "Authorization: Token <token>" on subsequent requests.'
    )
    user_id = serializers.IntegerField()
    email = serializers.EmailField(allow_blank=True)


class WorkspaceSerializer(serializers.ModelSerializer):
    slug = serializers.SlugField(
        max_length=100,
        required=False,
        help_text=(
            "Appears in URLs. Derived from the name if omitted, and fixed once "
            "the workspace exists."
        ),
    )
    role = serializers.SerializerMethodField(help_text="Your role in this workspace.")
    is_open = serializers.BooleanField(
        read_only=True,
        help_text="True for the shared workspace every user belongs to.",
    )

    class Meta:
        model = Workspace
        fields = ["id", "name", "slug", "role", "is_open", "created_at"]
        read_only_fields = ["id", "created_at"]

    @extend_schema_field(serializers.ChoiceField(choices=Role.choices))
    def get_role(self, obj):
        # The list and detail querysets annotate this. A workspace that was
        # just created is not annotated, so look it up.
        role = getattr(obj, "my_role", None)
        if role is None:
            membership = obj.membership_for(self.context["request"].user)
            role = membership.role if membership else None
        return role

    def validate_slug(self, value):
        if self.instance is not None and value != self.instance.slug:
            raise serializers.ValidationError(
                "A workspace's slug cannot be changed: it is part of every URL "
                "under the workspace."
            )
        if self.instance is None and value in RESERVED_SLUGS:
            raise serializers.ValidationError(
                f"'{value}' is reserved: the web app uses it in its own page addresses."
            )
        if self.instance is None and Workspace.objects.filter(slug=value).exists():
            raise serializers.ValidationError("A workspace with this slug already exists.")
        return value


class MembershipSerializer(serializers.ModelSerializer):
    """A member as read, and the only thing that can be changed: their role."""

    user_id = serializers.IntegerField(read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    email = serializers.EmailField(source="user.email", read_only=True)

    class Meta:
        model = Membership
        fields = ["id", "user_id", "username", "email", "role", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate_role(self, value):
        if self.instance and value != Role.ADMIN and self.instance.is_last_admin():
            raise serializers.ValidationError(
                "This is the workspace's only admin. Make someone else an admin first."
            )
        return value


class MembershipCreateSerializer(serializers.Serializer):
    """Add an existing user to the workspace, named by username or email."""

    username = serializers.CharField(required=False)
    email = serializers.EmailField(required=False)
    role = serializers.ChoiceField(choices=Role.choices, default=Role.VIEWER)

    def validate(self, attrs):
        username, email = attrs.get("username"), attrs.get("email")
        if bool(username) == bool(email):
            raise serializers.ValidationError("Give either a username or an email, not both.")

        if username:
            matches = User.objects.filter(username=username)
            field = "username"
        else:
            matches = User.objects.filter(email__iexact=email)
            field = "email"

        # Django does not require emails to be unique, so two accounts can
        # share one. Guessing which was meant would add the wrong person.
        found = list(matches[:2])
        if not found:
            raise serializers.ValidationError({field: "No user matches."})
        if len(found) > 1:
            raise serializers.ValidationError(
                {field: "More than one user matches. Use their username instead."}
            )

        user = found[0]
        workspace = self.context["workspace"]
        if Membership.objects.filter(workspace=workspace, user=user).exists():
            raise serializers.ValidationError(
                {field: "This user is already a member of the workspace."}
            )

        attrs["user"] = user
        return attrs

    def create(self, validated_data):
        return Membership.objects.create(
            workspace=self.context["workspace"],
            user=validated_data["user"],
            role=validated_data["role"],
        )
