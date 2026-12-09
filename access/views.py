from django.db import transaction
from django.db.models import F
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.serializers import AuthTokenSerializer

from .models import Membership, Role, Workspace
from .permissions import IsWorkspaceMember
from .serializers import (
    AuthTokenResponseSerializer,
    MembershipCreateSerializer,
    MembershipSerializer,
    WorkspaceSerializer,
)


@extend_schema(
    tags=["access"],
    summary="Exchange username and password for an auth token",
    description=(
        '''Returns a DRF auth token for the given credentials. Send it on
subsequent requests as "Authorization: Token <token>".

This endpoint declares AllowAny, so it stays reachable without credentials
even when anonymous access to the rest of the API is closed.'''
    ),
    request=AuthTokenSerializer,
    responses={200: AuthTokenResponseSerializer},
    auth=[],
)
class CustomAuthToken(APIView):
    # 1. Clear Authentication (Don't try to read headers)
    authentication_classes = []
    # 2. Clear Permissions (Don't check for keys/users)
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        # Use the standard serializer to validate user/pass
        serializer = AuthTokenSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)

        user = serializer.validated_data['user']
        token, created = Token.objects.get_or_create(user=user)

        return Response({
            'token': token.key,
            'user_id': user.pk,
            'email': user.email
        })

@extend_schema(tags=["workspaces"])
class WorkspaceViewSet(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.ListModelMixin,
    viewsets.GenericViewSet,
):
    """
    The workspaces you belong to. Any signed-in user can create one and becomes
    its admin; only an admin can rename it.
    """

    # Not published: there is deliberately no DELETE. From phase 2 a workspace
    # owns all of its data, and removing one will need more care than a single
    # unguarded request. Until then, delete through the Django admin.

    queryset = Workspace.objects.all()
    serializer_class = WorkspaceSerializer
    permission_classes = [IsAuthenticated]
    lookup_field = "slug"
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        # Only workspaces the caller belongs to, so someone else's is a 404.
        # my_role reuses the membership join the filter already made, which
        # spares the serializer a query per row.
        return (
            Workspace.objects.for_user(self.request.user)
            .annotate(my_role=F("memberships__role"))
            .order_by("slug")
        )

    @transaction.atomic
    def perform_create(self, serializer):
        workspace = serializer.save(created_by=self.request.user)
        Membership.objects.create(
            workspace=workspace, user=self.request.user, role=Role.ADMIN
        )

    def partial_update(self, request, *args, **kwargs):
        # Before validation, so a non-admin learns they may not do this rather
        # than what was wrong with the body they sent.
        if self.get_object().my_role != Role.ADMIN:
            raise PermissionDenied("Only an admin of this workspace can change it.")
        return super().partial_update(request, *args, **kwargs)


WORKSPACE_SLUG_PARAMETER = OpenApiParameter(
    "workspace_slug", str, OpenApiParameter.PATH, description="The workspace's slug."
)


@extend_schema(tags=["workspaces"], parameters=[WORKSPACE_SLUG_PARAMETER])
class MembershipViewSet(viewsets.ModelViewSet):
    """
    Who belongs to a workspace, and in what role.

    Admins see and manage every member. Anyone else sees only their own
    membership.
    """

    # Why non-admins do not see the member list: the open workspace contains
    # every user of the system, so listing its members to any of them would
    # hand every account's username and email to anyone who signs up.

    queryset = Membership.objects.select_related("user")
    permission_classes = [IsAuthenticated, IsWorkspaceMember]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_serializer_class(self):
        if self.action == "create":
            return MembershipCreateSerializer
        return MembershipSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["workspace"] = getattr(self, "workspace", None)
        return context

    def get_queryset(self):
        # Schema generation instantiates the view without a request.
        if getattr(self, "swagger_fake_view", False):
            return Membership.objects.none()

        queryset = super().get_queryset().filter(workspace=self.workspace)
        if not self.membership.can_manage_members:
            queryset = queryset.filter(user=self.request.user)
        return queryset

    def require_admin(self):
        if not self.membership.can_manage_members:
            raise PermissionDenied("Only an admin of this workspace can manage its members.")

    @extend_schema(
        summary="Add an existing user to the workspace",
        request=MembershipCreateSerializer,
        responses={201: MembershipSerializer},
    )
    def create(self, request, *args, **kwargs):
        self.require_admin()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        membership = serializer.save()
        return Response(
            MembershipSerializer(membership, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(summary="Change a member's role")
    def partial_update(self, request, *args, **kwargs):
        self.require_admin()
        return super().partial_update(request, *args, **kwargs)

    @extend_schema(summary="Remove a member, or leave the workspace")
    def destroy(self, request, *args, **kwargs):
        membership = self.get_object()

        # Checked before the role, so the answer is the same for everyone:
        # nobody leaves the open workspace and nobody is removed from it.
        if self.workspace.is_open:
            raise PermissionDenied(
                f"Every user belongs to {self.workspace.name}. Membership of it "
                "cannot be removed."
            )

        # Admins remove anyone; anyone may remove themselves. get_object has
        # already limited a non-admin to their own membership, so this is
        # belt and braces rather than the only guard.
        if membership.user_id != request.user.id:
            self.require_admin()

        if membership.is_last_admin():
            raise ValidationError(
                "This is the workspace's only admin. Make someone else an admin first."
            )

        membership.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
