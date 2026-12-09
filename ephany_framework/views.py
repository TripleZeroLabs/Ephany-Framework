from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .version import VERSION, commit


class VersionSerializer(serializers.Serializer):
    version = serializers.CharField(help_text="The release, MAJOR.MINOR.PATCH.")
    commit = serializers.CharField(
        allow_null=True,
        help_text="Short hash of the running code, or null if it is not known.",
    )


@extend_schema(
    tags=["server"],
    summary="Which release of the API this server runs",
    description=(
        "Clients compare `version` with the oldest one they support, and can "
        "tell the user the server needs updating instead of failing request "
        "by request. Reachable without credentials."
    ),
    responses={200: VersionSerializer},
    auth=[],
)
class VersionView(APIView):
    # No authentication at all: a client checks this before anyone signs in,
    # and a stale token must not turn the answer into a 401 or 403. The
    # release number and commit are not secrets; the code is public.
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"version": VERSION, "commit": commit()})
