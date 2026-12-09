from django.contrib.auth.models import User
from rest_framework import permissions, viewsets

from .serializers import UserSerializer


class UserViewSet(viewsets.ModelViewSet):
    """
    User accounts. Staff manage every account; everyone else sees and edits
    only their own. Creating an account requires staff.
    """

    # The docstring above is published in the OpenAPI schema; the reasoning
    # stays down here.
    #
    # Both rules exist because any authenticated user currently has full access
    # to all data: open sign-up would hand that to anyone on the internet, and
    # letting one user edit another lets them set a superuser's password and
    # walk into the admin. Scoping happens in get_queryset rather than in an
    # object permission so another user's account is a 404, not a 403 — the
    # endpoint does not confirm which ids exist.
    #
    # API key callers have no Django user, so IsAuthenticated turns them away.

    serializer_class = UserSerializer
    # Django's own User model has no Meta.ordering; set one here so
    # pagination is stable.
    queryset = User.objects.all().order_by('id')

    def get_queryset(self):
        queryset = super().get_queryset()
        user = self.request.user
        if user.is_staff:
            return queryset
        return queryset.filter(pk=user.pk)

    def get_permissions(self):
        if self.action == 'create':
            return [permissions.IsAdminUser()]
        return [permissions.IsAuthenticated()]
