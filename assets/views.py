from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response
from rest_framework.filters import SearchFilter
from ephany_framework.filters import StableOrderingFilter
from .summary import AssetSummarySerializer, asset_summary
from access.content import WorkspaceContentMixin, WorkspaceFilterBackend, legacy

from .codes import suggest_code, type_id_changes
from .models import (
    Manufacturer,
    Asset,
    AssetAttribute,
    AssetAttributeChoice,
    AssetCategory,
    AssetFile,
    Prototype,
    PrototypeItem,
    Vendor,
    VendorProduct
)
from .serializers import (
    ManufacturerSerializer,
    SuggestedCodeSerializer,
    TypeIdChangesSerializer,
    AssetSerializer,
    AssetFileSerializer,
    AssetCategorySerializer,
    AssetAttributeSerializer,
    AssetAttributeChoiceSerializer,
    CategoryListSerializer,
    PrototypeSerializer,
    PrototypeItemSerializer,
    VendorSerializer,
    VendorProductSerializer,
)


class ManufacturerViewSet(WorkspaceContentMixin, viewsets.ModelViewSet):
    """
    ViewSet for viewing and editing manufacturers.
    Supports search by name or code, and ordering.
    """
    queryset = Manufacturer.objects.all()
    serializer_class = ManufacturerSerializer

    filter_backends = [WorkspaceFilterBackend, SearchFilter, StableOrderingFilter]

    # Fields for 'WorkspaceFilterBackend' (exact matches)
    filterset_fields = {
        'name': ['exact', 'iexact', 'icontains'],
        'code': ['exact', 'iexact'],
    }

    # Fields for 'SearchFilter' (?search=...)
    search_fields = ['name', 'code']

    # Default ordering and allowed ordering fields
    ordering_fields = ['name', 'code']
    ordering = ['name']

    @extend_schema(
        summary="Suggest an unused manufacturer ID",
        parameters=[OpenApiParameter(
            "name", str, required=True, description="The manufacturer's name, to base the ID on."
        )],
        responses={200: SuggestedCodeSerializer},
        filters=False,
    )
    @action(detail=False, methods=['get'], pagination_class=None)
    def suggest_code(self, request, **kwargs):
        """
        A 3 or 4 character `code` that no manufacturer in the workspace has.
        It is not reserved: someone else can take it before it is saved.
        """
        name = request.query_params.get('name', '').strip()
        if not name:
            raise ValidationError({'name': 'This parameter is required.'})
        taken = self.scoped(Manufacturer.objects.all()).values_list('code', flat=True)
        return Response({'code': suggest_code(name, taken)})

    @extend_schema(
        summary="Preview changing a manufacturer's ID in its assets' Type IDs",
        parameters=[OpenApiParameter("new_code", str, required=True, description="The new manufacturer ID.")],
        responses={200: TypeIdChangesSerializer},
    )
    @action(detail=True, methods=['get'], pagination_class=None)
    def type_id_changes(self, request, **kwargs):
        """
        What saving this as the `code`, with `update_type_ids`, would do. Changes nothing.
        A code that could not be saved is a 400, as it would be when saving.
        """
        manufacturer = self.get_object()
        check = self.get_serializer(
            manufacturer, data={'code': request.query_params.get('new_code', '')}, partial=True
        )
        check.is_valid(raise_exception=True)
        changes, unchanged = type_id_changes(manufacturer, check.validated_data['code'])
        return Response(
            TypeIdChangesSerializer({'changes': changes, 'unchanged_count': unchanged}).data
        )


class AssetAttributeViewSet(WorkspaceContentMixin, viewsets.ModelViewSet):
    """
    Full CRUD endpoint for asset custom attribute definitions.
    Choices are nested inline for read. Manage choices via /attribute-choices/.
    """
    # Ordering comes from AssetAttribute.Meta ('name', 'id').
    queryset = AssetAttribute.objects.prefetch_related('choices').all()
    serializer_class = AssetAttributeSerializer
    filter_backends = [SearchFilter, StableOrderingFilter]
    search_fields = ['name']
    ordering_fields = ['name', 'scope', 'data_type']


class AssetAttributeChoiceViewSet(WorkspaceContentMixin, viewsets.ModelViewSet):
    """
    Full CRUD endpoint for picklist choices belonging to a 'choice'-type AssetAttribute.
    Supports filtering by attribute id: /attribute-choices/?attribute=<id>
    Supports filtering by attribute name: /attribute-choices/?attribute__name=<name>
    """
    queryset = AssetAttributeChoice.objects.select_related('attribute').all()
    serializer_class = AssetAttributeChoiceSerializer
    filter_backends = [WorkspaceFilterBackend, StableOrderingFilter]
    filterset_fields = {
        'attribute': ['exact'],
        'attribute__name': ['exact', 'icontains'],
    }
    ordering_fields = ['attribute__name', 'order', 'value']
    ordering = ['attribute__name', 'order']

    def get_serializer_context(self):
        context = super().get_serializer_context()
        # Inject the attribute object into serializer context on create
        # so validate() can check its data_type before the instance is saved.
        if self.request.method == 'POST':
            # Looked up within this workspace only. An attribute from another
            # workspace is left unset, and the serializer then answers exactly
            # as it does for an id that does not exist.
            context['attribute_id'] = self.request.data.get('attribute')
            try:
                context['attribute'] = self.scoped(AssetAttribute.objects.all()).filter(
                    pk=context['attribute_id']
                ).first()
            except (TypeError, ValueError):
                context['attribute'] = None
        return context


class AssetCategoryViewSet(WorkspaceContentMixin, viewsets.ModelViewSet):
    queryset = AssetCategory.objects.all()
    serializer_class = AssetCategorySerializer


class AssetFileViewSet(WorkspaceContentMixin, viewsets.ModelViewSet):
    queryset = AssetFile.objects.all()
    serializer_class = AssetFileSerializer


class AssetViewSet(WorkspaceContentMixin, viewsets.ModelViewSet):
    # AssetSerializer nests the manufacturer, the category, every attached
    # file, and every assembly component (which nests its own child asset's
    # manufacturer and category in turn). Without this, serializing one page
    # of 20 assets issued 118 queries.
    queryset = Asset.objects.select_related("manufacturer", "category").prefetch_related(
        "files",
        "components__child_asset__manufacturer",
        "components__child_asset__category",
    )
    serializer_class = AssetSerializer

    def get_queryset(self):
        # The summary reads only the manufacturer name, so the file and
        # assembly prefetches above would be work done and thrown away.
        if self.action == "summary":
            return self.scoped(Asset.objects.select_related("manufacturer"))
        return super().get_queryset()

    # Enable file uploads
    parser_classes = (MultiPartParser, FormParser, JSONParser)

    # Configuration for filtering, searching, and sorting
    # Added OrderingFilter here to enable the ?ordering parameter
    filter_backends = [WorkspaceFilterBackend, SearchFilter, StableOrderingFilter]

    # Fielded filtering (allows exact/partial matches on specific fields)
    filterset_fields = {
        "type_id": ["exact", "iexact"],
        "manufacturer__name": ["exact", "iexact", "icontains"],
        "model": ["exact", "iexact", "icontains"],
        "name": ["icontains", "exact"],
        "description": ["icontains", "exact"],
        "category__name": ["exact"],
    }

    # Keyword search (allows searching across these fields simultaneously)
    search_fields = [
        "name",
        "description",
        "model",
        "manufacturer__name",
    ]

    # NEW: Define which fields are allowed to be sorted
    ordering_fields = [
        'type_id',
        'name',
        'manufacturer__name', # Allows sorting by manufacturer name
        'model',
        'category__name',     # Allows sorting by category name
        'created_at',
        'updated_at'
    ]

    @extend_schema(
        summary="Aggregate view of this asset across the portfolio",
        description=(
            """Aggregates one catalog asset across every project: how many are installed,
where, and what replacing them would cost.

Answers the question a catalog cannot: a manufacturer discontinues a part, and
you need to know how many are in the field, where, and what replacing them
costs.

Counts the **latest snapshot of each project**. A project holds several
snapshots of the same physical installation - design intent, procurement,
as-built - so counting across all of them would multiply every unit by the
number of snapshots. The `totals.basis` field states this in the response.

Sites with none installed are omitted. Knowing where an asset *should* be but
is not is a question about a standard, which this endpoint has no concept of."""
        ),
        responses={200: AssetSummarySerializer},
    )
    @action(detail=True, methods=["get"])
    def summary(self, request, pk=None, **kwargs):
        """Where this catalog asset is installed, and what replacing it costs."""
        # Rendered through the serializer rather than returned raw, so the
        # response cannot disagree with the schema that documents it - money
        # in particular serializes as a string, not a lossy float.
        payload = AssetSummarySerializer(asset_summary(self.get_object())).data
        return Response(payload, status=status.HTTP_200_OK)

    @extend_schema(
        summary="List every asset category, unpaginated",
        responses={200: CategoryListSerializer(many=True)},
    )
    @action(detail=False, methods=['get'], pagination_class=None)
    def all_categories(self, request, **kwargs):
        """
        Custom action to return a non-paginated, complete list of unique
        asset categories for filter dropdowns in the frontend.
        Endpoint: /assets/all_categories/
        """
        categories = self.scoped(AssetCategory.objects.all()).order_by('name')
        serializer = CategoryListSerializer(categories, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="List every manufacturer, unpaginated",
        responses={200: ManufacturerSerializer(many=True)},
    )
    @action(detail=False, methods=['get'], pagination_class=None)
    def all_manufacturers(self, request, **kwargs):
        """
        Returns a non-paginated list of all manufacturers for filter dropdowns.
        Endpoint: /assets/all_manufacturers/
        """
        manufacturers = self.scoped(Manufacturer.objects.all()).order_by('name')
        serializer = ManufacturerSerializer(manufacturers, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class VendorViewSet(WorkspaceContentMixin, viewsets.ModelViewSet):
    # Ordering comes from Vendor.Meta ('name', 'id'). Vendor.name is not
    # unique, so ordering by it alone here would leave pagination unstable.
    queryset = Vendor.objects.all()
    serializer_class = VendorSerializer
    filter_backends = [SearchFilter, StableOrderingFilter]
    search_fields = ['name']
    ordering_fields = ['name']


class VendorProductViewSet(WorkspaceContentMixin, viewsets.ModelViewSet):
    queryset = VendorProduct.objects.select_related('asset', 'vendor').all()
    serializer_class = VendorProductSerializer
    filter_backends = [WorkspaceFilterBackend, SearchFilter, StableOrderingFilter]
    filterset_fields = ['vendor', 'asset']
    search_fields = ['asset__name', 'vendor__name', 'sku']
    ordering_fields = ['vendor__name', 'asset__name', 'cost']

class PrototypeViewSet(WorkspaceContentMixin, viewsets.ModelViewSet):
    """
    Versioned standard kits of parts.

    A row is one version. RTL-STD 2024.1 and RTL-STD 2025.1 are separate
    records with separate item lists, and a Snapshot points at whichever it was
    built to. Filter by `code` to see every revision of one standard, or by
    `is_active` to hide superseded ones.
    """
    queryset = Prototype.objects.prefetch_related("items__asset")
    serializer_class = PrototypeSerializer
    filter_backends = [WorkspaceFilterBackend, SearchFilter, StableOrderingFilter]
    filterset_fields = {
        "code": ["exact", "iexact"],
        "version": ["exact"],
        "is_active": ["exact"],
    }
    search_fields = ["code", "name", "description"]
    ordering_fields = ["code", "version", "name", "created_at"]


class PrototypeItemViewSet(WorkspaceContentMixin, viewsets.ModelViewSet):
    """
    Individual lines of a standard.

    Writes are refused once a snapshot references the parent version - see
    PrototypeItem.clean(). Editing a referenced standard rewrites history, so
    publish a new version instead.
    """
    queryset = PrototypeItem.objects.select_related("prototype", "asset")
    serializer_class = PrototypeItemSerializer
    filter_backends = [WorkspaceFilterBackend, StableOrderingFilter]
    filterset_fields = ["prototype", "asset"]
    ordering_fields = ["quantity"]


# --- Old top-level routes -----------------------------------------------------
#
# Read-only twins of the viewsets above, fixed to the open workspace. See
# LegacyOpenWorkspaceMixin for why they exist and when they can go.

LegacyManufacturerViewSet = legacy(ManufacturerViewSet)
LegacyAssetAttributeViewSet = legacy(AssetAttributeViewSet)
LegacyAssetAttributeChoiceViewSet = legacy(AssetAttributeChoiceViewSet)
LegacyAssetCategoryViewSet = legacy(AssetCategoryViewSet)
LegacyAssetFileViewSet = legacy(AssetFileViewSet)
LegacyAssetViewSet = legacy(AssetViewSet)
LegacyVendorViewSet = legacy(VendorViewSet)
LegacyVendorProductViewSet = legacy(VendorProductViewSet)
LegacyPrototypeViewSet = legacy(PrototypeViewSet)
LegacyPrototypeItemViewSet = legacy(PrototypeItemViewSet)
