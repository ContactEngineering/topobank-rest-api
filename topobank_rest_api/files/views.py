import logging

from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated, IsAuthenticatedOrReadOnly
from rest_framework.response import Response
from topobank.authorization.models import EDIT, VIEW
from topobank.files.models import Manifest, ManifestSet
from topobank.files.upload import format_bytes_binary, max_upload_bytes
from topobank.files.utils import USER_UPLOAD_KINDS

from topobank_rest_api.files.permissions import ManifestPermission
from topobank_rest_api.utils import storage_is_object_store

from .serializers import ManifestSerializer

_log = logging.getLogger(__name__)


class FileManifestViewSet(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    queryset = Manifest.objects.all()
    serializer_class = ManifestSerializer
    permission_classes = [IsAuthenticatedOrReadOnly, ManifestPermission]

    @transaction.atomic
    def perform_create(self, serializer):
        if "folder" in serializer.validated_data:
            folder = serializer.validated_data["folder"]
            if folder.read_only:
                self.permission_denied(
                    self.request,
                    message="This folder is read-only.",
                )
            if not folder.has_permission(self.request.user, EDIT):
                self.permission_denied(
                    self.request,
                    message="The user does not have write access to this folder.",
                )
            # Files that users add to a folder are attachments; everything
            # else in a folder is written by the system
            serializer.save(permissions=folder.permissions, folder=folder,
                            created_by=self.request.user, kind="att")
        else:
            self.permission_denied(
                self.request,
                message="A new file manifest cannot be created without specifying a "
                        "folder.",
            )

    @transaction.atomic
    def perform_update(self, serializer):
        if "folder" in serializer.validated_data:
            folder = serializer.validated_data["folder"]
            if folder.read_only:
                self.permission_denied(
                    self.request,
                    message="You are trying to move a file to a folder which is "
                            "read-only.",
                )
            if not folder.has_permission(self.request.user, EDIT):
                self.permission_denied(
                    self.request,
                    message="You are trying to move a file. The user does not have "
                            "write access to the target folder.",
                )
        serializer.save()


@transaction.non_atomic_requests
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def upload_local(request, manifest_id: int):
    # Clients upload to an object store directly
    if storage_is_object_store():
        raise Http404
    # Get manifest instance and authorize
    manifest = get_object_or_404(Manifest.objects.for_user(request.user, VIEW), id=manifest_id)
    # 404 if not found or no view permission
    # 403 if no edit permission
    manifest.authorize_user(request.user, EDIT)

    # Check if there already is a file
    if manifest.file:
        return HttpResponseBadRequest(
            f"A file already exists for manifest {manifest}. Cannot accept upload."
        )

    # Only files that users upload, and no larger than an object store would
    # accept for a file of that kind
    if manifest.kind not in USER_UPLOAD_KINDS:
        return HttpResponseBadRequest(
            f"The file of manifest {manifest} is not uploaded by users."
        )
    max_bytes = max_upload_bytes(manifest.kind)

    _log.debug(f"Receiving uploaded files for {manifest}...")
    nb_files = 0
    for key, file in request.FILES.items():
        nb_files += 1
        if nb_files > 1:
            return HttpResponseBadRequest("Upload can only accept single files.")
        if file.size > max_bytes:
            return Response(
                {
                    "message": f"The file has {format_bytes_binary(file.size)}, "
                    f"more than the {format_bytes_binary(max_bytes)} allowed."
                },
                status=413,
            )
        with transaction.atomic():
            manifest.finish_upload(file)

    return Response({}, status=204)


@extend_schema(
    description="List all manifests in a folder",
    parameters=[
        OpenApiParameter(
            name="pk",
            type=int,
            location=OpenApiParameter.PATH,
            description="Folder ID",
        ),
    ],
    request=None,
    responses=OpenApiTypes.OBJECT,
)
@api_view(["GET"])
@transaction.non_atomic_requests
def list_manifests(request, pk=None):
    """List all manifests in a folder"""
    obj = get_object_or_404(ManifestSet.objects.for_user(request.user, VIEW), pk=pk)
    return Response({
        manifest.filename: ManifestSerializer(manifest,
                                              context={"request": request}).data
        for manifest in obj
    })
