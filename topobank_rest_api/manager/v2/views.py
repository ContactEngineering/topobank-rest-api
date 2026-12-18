from collections import defaultdict

from django.db import transaction
from django.db.models import Prefetch, Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import backends
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from notifications.signals import notify
from rest_framework import mixins, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated, IsAuthenticatedOrReadOnly
from rest_framework.request import Request
from rest_framework.response import Response
from topobank.authorization import get_permission_model
from topobank.manager.models import Surface, Topography
from topobank.manager.zip_model import ZipContainer
from topobank.taskapp.utils import run_task

from topobank_rest_api.authorization.permissions import (
    ObjectPermission,
    PermissionFilterBackend,
)
from topobank_rest_api.manager.derived import prefetch_derived_files
from topobank_rest_api.manager.v2.filters import (
    SurfaceViewFilterSet,
    TopographyViewFilterSet,
)
from topobank_rest_api.supplib.mixins import UserUpdateMixin
from topobank_rest_api.supplib.pagination import TopobankPaginator

from .serializers import (
    MeasurementOrderSerializer,
    SurfaceV2Serializer,
    TopographyV2CreateSerializer,
    TopographyV2Serializer,
    ZipContainerV2Serializer,
)


class SurfaceViewSet(UserUpdateMixin, viewsets.ModelViewSet):
    serializer_class = SurfaceV2Serializer
    permission_classes = [IsAuthenticatedOrReadOnly, ObjectPermission]
    pagination_class = TopobankPaginator
    filter_backends = [PermissionFilterBackend, backends.DjangoFilterBackend]
    filterset_class = SurfaceViewFilterSet

    def _notify(self, instance, verb):
        user = self.request.user
        other_users = instance.permissions.user_permissions.filter(~Q(user__id=user.id))
        for u in other_users:
            notify.send(
                sender=user,
                verb=verb,
                recipient=u.user,
                description=f"User '{user.name}' {verb}d digital surface twin '{instance.name}'.",
            )

    def get_queryset(self):
        if self.action == "measurement_order":
            # Reordering reads nothing of the dataset but its permissions; the
            # permission filter and check still run on this (`get_object`)
            return Surface.objects.select_related("permissions")
        # PermissionFilterBackend handles permission filtering with two-step optimization
        # We just apply business logic filters and optimizations here
        qs = Surface.objects.select_related(
            'permissions',
            'created_by',
            'updated_by',
            'owned_by',
            'attachments',
        ).prefetch_related(
            # The measurement summaries: the thumbnail is looked up in the
            # derived folder, so load folders and thumbnails with them
            Prefetch('topography_set', queryset=Topography.objects.select_related('derived')),
            prefetch_derived_files('topography_set__derived'),
            'properties',
            'tags',
            'permissions__user_permissions',
            'permissions__user_permissions__user',
        ).order_by('name')
        if hasattr(Surface, 'publication'):
            # Only present when the publication plugin is installed; the
            # serializer's `sharing_status` (and the plugin-patched
            # `publication` field) read it per surface.
            qs = qs.select_related('publication')
        return qs

    def list(self, request, *args, **kwargs):
        """Override list to build the per-request permission cache."""
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)

        # Compute permissions once per unique PermissionSet instead of once per
        # serialized object; `PermissionsField` reads this from the context.
        permission_cache = {}
        if request.user.is_authenticated:
            objects_to_cache = page if page is not None else queryset
            for obj in objects_to_cache:
                if obj.permissions_id not in permission_cache:
                    permission_cache[obj.permissions_id] = obj.permissions.get_for_user(request.user)

        context = {'permission_cache': permission_cache, 'request': request}
        if page is not None:
            serializer = self.get_serializer(page, many=True, context=context)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True, context=context)
        return Response(serializer.data)

    @transaction.atomic
    def perform_destroy(self, instance):
        """Perform soft delete by setting deleted_at instead of hard delete."""
        self._notify(instance, verb="delete")
        instance.lazy_delete(
            deleted_by=self.request.user if self.request.user.is_authenticated else None
        )

    @transaction.atomic
    def perform_update(self, serializer):
        return super().perform_update(serializer)

    @extend_schema(
        description="Set the order of the measurements of this dataset, in "
                    "which they are listed, exported and plotted. Requires "
                    "edit permission on the dataset.",
        request=MeasurementOrderSerializer,
        responses={200: MeasurementOrderSerializer},
    )
    @action(
        detail=True,
        methods=["POST"],
        url_path="measurement-order",
        url_name="measurement-order",
        # So that validation and the metadata of the route (OPTIONS) describe
        # the order, not the dataset
        serializer_class=MeasurementOrderSerializer,
        # The URL identifies the dataset, so the filters of the dataset list do
        # not apply. Some of them join measurements and could return the
        # dataset twice, which `get_object` would refuse with a server error.
        # Only the permission filter stays.
        filter_backends=[PermissionFilterBackend],
    )
    def measurement_order(self, request, pk=None):
        # `ObjectPermission` requires edit permission for a POST
        surface = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        measurements = serializer.validated_data["measurements"]
        try:
            surface.set_measurement_order(measurements)
        except ValueError as exc:
            raise ValidationError({"measurements": [str(exc)]})
        # The order this request stored, which the setter took exactly as given.
        # Reading it back could return the order of another request that
        # stored one meanwhile.
        return Response({"measurements": measurements})

    @transaction.atomic
    def perform_create(self, serializer):
        instance = super().perform_create(serializer)
        # A dataset can be created without a name (the UI creates first, lets
        # the user rename later); give it a recognizable one, like v1 does.
        if instance is not None and not instance.name:
            instance.name = f"Digital surface twin #{instance.id}"
            instance.save(update_fields=["name"])
        return instance


@extend_schema_view(
    retrieve=extend_schema(
        description="Retrieve a specific Topography by its ID.",
    ),
    list=extend_schema(
        description="List all topographies accessible to the authenticated user. "
                    "Optionally filter by surface ID or tags.",
        parameters=[
            OpenApiParameter(
                name="link_file",
                type=bool,
                description="If set to true, the response will include the direct URL to the file (thumbnail).",
                required=False,
            ),
        ],
        request=None,
        responses={200: TopographyV2Serializer},
    )
)
class TopographyViewSet(UserUpdateMixin, viewsets.ModelViewSet):
    serializer_class = TopographyV2Serializer
    permission_classes = [IsAuthenticatedOrReadOnly, ObjectPermission]
    pagination_class = TopobankPaginator
    filter_backends = [PermissionFilterBackend, backends.DjangoFilterBackend]
    filterset_class = TopographyViewFilterSet

    def get_queryset(self):
        # PermissionFilterBackend handles permission filtering with two-step optimization
        # We just apply business logic filters and optimizations here
        return Topography.objects.select_related(
            'surface',
            'permissions',
            'created_by',
            'updated_by',
            'owned_by',
            'attachments',
            'datafile',
            'derived',
        ).prefetch_related(
            prefetch_derived_files(),
            'tags',
            'permissions__user_permissions',
            'permissions__user_permissions__user',
        )  # The default ordering lists each dataset's measurements in their order

    def get_serializer_class(self):
        if self.action == 'create':
            return TopographyV2CreateSerializer
        return super().get_serializer_class()

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        # Kick off processing of a measurement that was never inspected. This
        # used to happen in the serializer's to_representation, which meant a
        # task dispatch and a database write per object inside *list* GETs;
        # inspecting a single object is the only place it belongs.
        if instance.task_state == "no":
            instance.ensure_task_started()
        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    def list(self, request, *args, **kwargs):
        """Override list to build the per-request permission cache."""
        # Get the filtered queryset and paginate it
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)

        # Build permission cache for the objects we'll serialize to avoid repeated get_for_user() calls
        # This is the critical optimization: compute permissions once per unique PermissionSet
        permission_cache = {}
        if request.user.is_authenticated:
            # Use the page if available, otherwise the full queryset
            objects_to_cache = page if page is not None else queryset
            for obj in objects_to_cache:
                # Only compute if we haven't seen this PermissionSet before
                if obj.permissions_id not in permission_cache:
                    permission_cache[obj.permissions_id] = obj.permissions.get_for_user(request.user)

        # Serialize with the permission cache in context
        context = {'permission_cache': permission_cache, 'request': request}
        if page is not None:
            serializer = self.get_serializer(page, many=True, context=context)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True, context=context)
        return Response(serializer.data)

    @transaction.atomic
    def perform_destroy(self, instance):
        """Perform soft delete by setting deleted_at instead of hard delete."""
        instance.lazy_delete(
            deleted_by=self.request.user if self.request.user.is_authenticated else None
        )

    @transaction.atomic
    def perform_update(self, serializer):
        return super().perform_update(serializer)

    @transaction.atomic
    def perform_create(self, serializer):
        return super().perform_create(serializer)


class ZipContainerViewSet(mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    queryset = ZipContainer.objects.all()
    serializer_class = ZipContainerV2Serializer
    permission_classes = [IsAuthenticatedOrReadOnly, ObjectPermission]


@extend_schema(
    request=None,
    parameters=[
        OpenApiParameter(
            name="tag",
            type=str,
            description="Optional root tag to use as the starting point for the tree. "
                        "Only this tag and its descendants will be included. "
                        "Example: 'material' or 'material/steel'",
            required=False,
        ),
    ],
    responses={200: {
        "type": "object",
        "description": "A nested tree structure of all tags accessible to the user",
        "example": {
            "material": {
                "surface_count": 3,
                "children": {
                    "material/steel": {
                        "surface_count": 0,
                        "children": {
                            "material/steel/stainless": {
                                "surface_count": 5,
                                "children": {}
                            },
                            "material/steel/carbon": {
                                "surface_count": 5,
                                "children": {}
                            }
                        }
                    },
                    "material/aluminum": {
                        "surface_count": 7,
                        "children": {}
                    }
                }
            }
        }
    }},
    description="Returns the complete hierarchical tag tree for all tags accessible to the user. "
                "Each node includes 'surface_count' (number of surfaces with this exact tag, not descendants) "
                "and 'children' (nested child tags). Optionally filter by a root tag using ?tag=tag_name"
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@transaction.non_atomic_requests
def tag_tree(request: Request):
    """
    Returns the full hierarchical tag tree structure with surface counts.

    The response is a nested dictionary representing the complete tag hierarchy
    where each node contains 'surface_count' (surfaces with this exact tag) and
    'children' (nested child tags).

    Query parameters:
    - tag (optional): Root tag name to filter the tree. Only this tag and its
                      descendants will be included.

    Example response:
    {
        "material": {
            "surface_count": 3,
            "children": {
                "material/steel": {
                    "surface_count": 0,
                    "children": {
                        "material/steel/stainless": {
                            "surface_count": 5,
                            "children": {}
                        }
                    }
                }
            }
        }
    }
    """

    root_tag = request.query_params.get("tag")

    # Build query for surface-tag pairs with optional root filter
    # We only consider surfaces accessible to the user and not deleted
    query = (
        Surface.objects.for_user(request.user)
        .filter(tags__name__isnull=False)
        .values_list("id", "tags__name")
    )

    if root_tag:
        query = query.filter(
            Q(tags__name=root_tag) | Q(tags__name__startswith=f"{root_tag}/")
        )

    surface_tags = query.distinct()

    # Count unique surfaces per tag using defaultdict
    tag_to_surfaces = defaultdict(set)
    for surface_id, tag_name in surface_tags:
        tag_to_surfaces[tag_name].add(surface_id)

    # Convert to counts
    tag_counts = {tag: len(surfaces) for tag, surfaces in tag_to_surfaces.items()}

    if not tag_counts:
        return Response({})

    # Build tree structure
    if root_tag:
        # When root_tag is specified, build only the subtree
        # by stripping the root prefix from all paths
        root_prefix_len = len(root_tag)

        # Start with the root node
        tree = {
            root_tag: {
                "surface_count": tag_counts.get(root_tag, 0),
                "children": {}
            }
        }

        # Build only descendants
        for tag_name in sorted(tag_counts.keys()):
            if tag_name == root_tag:
                continue

            # For descendants, navigate relative to root
            if tag_name.startswith(f"{root_tag}/"):
                # Get the relative path after the root
                relative_path = tag_name[root_prefix_len + 1:]  # +1 for the "/"
                parts = relative_path.split("/")

                # Start from the root's children
                current = tree[root_tag]["children"]

                # Build path progressively from root
                for i, part in enumerate(parts):
                    full_path = f"{root_tag}/{'/'.join(relative_path.split('/')[:i + 1])}"

                    if full_path not in current:
                        current[full_path] = {
                            "surface_count": tag_counts.get(full_path, 0),
                            "children": {}
                        }
                    current = current[full_path]["children"]
    else:
        # Build full tree when no root specified
        tree = {}
        for tag_name in sorted(tag_counts.keys()):
            parts = tag_name.split("/")
            current = tree

            # Build path progressively
            for i, part in enumerate(parts):
                full_path = "/".join(parts[:i + 1])

                if full_path not in current:
                    current[full_path] = {
                        "surface_count": tag_counts.get(full_path, 0),
                        "children": {}
                    }
                current = current[full_path]["children"]

    return Response(tree)


@extend_schema(request=None,
               responses=ZipContainerV2Serializer)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@transaction.non_atomic_requests
def download_surface(request: Request, surface_ids: str):
    # `surface_ids` is a comma-separated list of surface IDs as a string,
    # e.g. "1,2,3", we need to parse it
    try:
        surface_ids = [int(surface_id) for surface_id in surface_ids.split(",")]
    except ValueError:
        return HttpResponseBadRequest("Invalid surface ID(s).")

    # We need to check that the user has access to the requested surfaces
    surface_qs = Surface.objects.for_user(request.user).filter(
        id__in=surface_ids
    )
    if surface_qs.count() != len(surface_ids):
        invalid_ids = set(surface_ids) - set(surface_qs.values_list('id', flat=True))
        return HttpResponseBadRequest(f"One or more surfaces do not exist or are inaccessible: {invalid_ids}")

    # Create ZIP container and dispatch task within transaction
    with transaction.atomic():
        zip_container = ZipContainer.objects.create(
            permissions=get_permission_model().objects.create(user=request.user, allow="view")
        )
        run_task(zip_container, surface_ids=surface_ids)
        zip_container.save()

    # Return status
    return Response(
        ZipContainerV2Serializer(zip_container, context={"request": request}).data
    )


@extend_schema(request=None,
               responses=ZipContainerV2Serializer)
@api_view(["POST"])
@transaction.non_atomic_requests
def download_tag(request: Request, name: str):
    # Create ZIP container and dispatch task within transaction
    with transaction.atomic():
        zip_container = ZipContainer.objects.create(
            permissions=get_permission_model().objects.create(user=request.user, allow="view")
        )
        run_task(zip_container, tag_name=name)
        zip_container.save()

    # Return status
    return Response(
        ZipContainerV2Serializer(zip_container, context={"request": request}).data
    )


@extend_schema(request=None,
               responses=ZipContainerV2Serializer)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@transaction.non_atomic_requests
def upload_zip_start(request: Request):
    # Create a ZIP container object within transaction
    with transaction.atomic():
        zip_container = ZipContainer.objects.create(
            permissions=get_permission_model().objects.create(user=request.user, allow="full")
        )

        # Create an empty manifest
        zip_container.create_empty_manifest()

    # Return status
    return Response(
        ZipContainerV2Serializer(zip_container, context={"request": request}).data
    )


@extend_schema(
    request=None,
    responses=ZipContainerV2Serializer)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@transaction.non_atomic_requests
def upload_zip_finish(request: Request, pk: int):
    # Get ZIP container
    zip_container = get_object_or_404(ZipContainer, pk=pk)
    zip_container.authorize_user(request.user)

    # Dispatch task after transaction commits
    with transaction.atomic():
        run_task(zip_container)
        zip_container.save()

    return Response(
        ZipContainerV2Serializer(zip_container, context={"request": request}).data
    )
