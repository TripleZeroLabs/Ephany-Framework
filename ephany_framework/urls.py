from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
from rest_framework.routers import DefaultRouter, SimpleRouter
from rest_framework.authtoken.views import obtain_auth_token
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)

# --- Views ---
from access.views import (
    CustomAuthToken, MembershipViewSet, WorkspaceViewSet)

from assets import views as assets_views
from projects import views as projects_views
from users.views import UserViewSet
from ephany_framework.views import VersionView

# What a workspace owns, by route name. Listed once and registered twice:
# under /workspaces/{workspace_slug}/, and as the old read-only routes.
CONTENT_ROUTES = [
    # Assets
    ('assets', assets_views.AssetViewSet, assets_views.LegacyAssetViewSet),
    ('categories', assets_views.AssetCategoryViewSet, assets_views.LegacyAssetCategoryViewSet),
    ('manufacturers', assets_views.ManufacturerViewSet, assets_views.LegacyManufacturerViewSet),
    ('attributes', assets_views.AssetAttributeViewSet, assets_views.LegacyAssetAttributeViewSet),
    ('attribute-choices', assets_views.AssetAttributeChoiceViewSet,
     assets_views.LegacyAssetAttributeChoiceViewSet),
    ('files', assets_views.AssetFileViewSet, assets_views.LegacyAssetFileViewSet),
    ('vendors', assets_views.VendorViewSet, assets_views.LegacyVendorViewSet),
    ('vendor-products', assets_views.VendorProductViewSet,
     assets_views.LegacyVendorProductViewSet),
    ('prototypes', assets_views.PrototypeViewSet, assets_views.LegacyPrototypeViewSet),
    ('prototype-items', assets_views.PrototypeItemViewSet,
     assets_views.LegacyPrototypeItemViewSet),
    # Projects
    ('sites', projects_views.SiteViewSet, projects_views.LegacySiteViewSet),
    ('projects', projects_views.ProjectViewSet, projects_views.LegacyProjectViewSet),
    ('snapshots', projects_views.SnapshotViewSet, projects_views.LegacySnapshotViewSet),
    ('instances', projects_views.AssetInstanceViewSet, projects_views.LegacyAssetInstanceViewSet),
]

# --- Router Config ---
router = DefaultRouter()

# Everything that belongs to one workspace hangs off its slug:
# /workspaces/{workspace_slug}/assets/, .../members/ and so on. A
# SimpleRouter, because a DefaultRouter would add an API root at
# /workspaces/{slug}/ and shadow the workspace's own detail route.
workspace_router = SimpleRouter()
workspace_router.register(r'members', MembershipViewSet, basename='workspace-member')

for prefix, viewset, legacy_viewset in CONTENT_ROUTES:
    # Deprecated: read-only, open workspace only. Kept for the Revit plugin
    # and the sync scripts; remove once they use the workspace routes.
    router.register(prefix, legacy_viewset)
    workspace_router.register(prefix, viewset, basename=f'workspace-{prefix}')

# Users
router.register(r'users', UserViewSet)

# Workspaces
router.register(r'workspaces', WorkspaceViewSet)

# The whole API. Paths here carry no prefix; urlpatterns below decides where
# they are served.
api_urlpatterns = [
    path('', include(router.urls)),
    path('workspaces/<slug:workspace_slug>/', include(workspace_router.urls)),

    # OpenAPI 3 schema and browsable documentation.
    # The raw spec is also committed at the repo root as openapi.yaml.
    # The schema's address is relative, so each copy of the docs loads the
    # schema from beside itself.
    path('schema/', SpectacularAPIView.as_view(), name='schema'),
    path('docs/', SpectacularSwaggerView.as_view(url='../schema/'), name='swagger-ui'),
    path('redoc/', SpectacularRedocView.as_view(url='../schema/'), name='redoc'),

    # Auth Endpoint: POST username/password to receive a Token
    path('login/', CustomAuthToken.as_view(), name='api_token_auth'),

    # Which release this server runs; reachable without credentials.
    path('version/', VersionView.as_view(), name='api_version'),
]

urlpatterns = [
    # Before the API, whose own index would otherwise answer here.
    path('', RedirectView.as_view(url='admin/', permanent=False), name='index'),
    path('admin/', admin.site.urls),

    # The API was served only under /api/ up to 0.3.0. Clients configured with
    # that address keep working: same views, same answers, and pagination links
    # that stay under /api/. Left out of the schema by
    # ephany_framework.schema.exclude_api_alias.
    path('api/', include(api_urlpatterns)),

    # The API itself. After the alias, because reverse() uses the last match.
    path('', include(api_urlpatterns)),
]

# --- Admin Customization ---
admin.site.site_header = "Ephany Admin"
admin.site.site_title = "Ephany Portal"
admin.site.index_title = "Welcome to Ephany Asset Manager"

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
