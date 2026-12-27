import logging

from django.db import IntegrityError, transaction
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from topobank.authorization.models import VIEW
from topobank.files.models import Manifest, ManifestSet

from topobank_rest_api.supplib.mixins import StrictFieldMixin
from topobank_rest_api.utils import (
    get_upload_instructions as get_upload_instructions_api,
)

_log = logging.getLogger(__name__)


class FilenameValidationMixin:
    """Validates the `filename` of a manifest, when it is set or changed.

    Shared by the serializers of both API versions, which write the same
    manifests.
    """

    def validate_filename(self, value):
        manifest = getattr(self, "instance", None)
        if manifest is not None and value == manifest.filename:
            # Not a rename: a name from before these checks stays as it is
            return value
        # A file in a folder of attachments is a name, not a path
        if "/" in value or "\\" in value:
            raise serializers.ValidationError("A file name cannot contain a slash.")
        if value.strip() in ("", ".", ".."):
            raise serializers.ValidationError("This is not a file name.")
        return value

    def update(self, instance, validated_data):
        # An upload is looked for in storage under the name of its manifest. A
        # file that has arrived is recorded before that name changes; one that
        # has not would never be found under the new name. Done here, once the
        # request is valid and authorized, because it writes.
        if (
            validated_data.get("filename", instance.filename) != instance.filename
            and not instance.confirm_upload()
        ):
            raise serializers.ValidationError(
                {
                    "filename": [
                        "This file cannot be renamed before its upload has finished."
                    ]
                }
            )
        return super().update(instance, validated_data)

    def save(self, **kwargs):
        # The name is checked to be free in the folder before it is saved; a
        # request that takes it in between makes the database refuse this one
        try:
            with transaction.atomic():
                return super().save(**kwargs)
        except IntegrityError:
            manifest = self.instance
            folder = kwargs.get(
                "folder",
                self.validated_data.get("folder", getattr(manifest, "folder", None)),
            )
            filename = self.validated_data.get(
                "filename", getattr(manifest, "filename", None)
            )
            taken = Manifest.objects.filter(folder=folder, filename=filename)
            if manifest is not None and manifest.pk is not None:
                taken = taken.exclude(pk=manifest.pk)
            if folder is not None and taken.exists():
                raise serializers.ValidationError(
                    {"filename": ["The folder already has a file with this name."]}
                )
            raise


class _VisibleFolderField(serializers.HyperlinkedRelatedField):
    """A folder, of those the requesting user can see.

    A folder the user cannot see is not found, whatever it holds: the check that
    the name is free in the folder runs before the view asks for write access to
    it. The folders are only looked up when a request names one, not whenever a
    manifest is serialized -- building the visible set can mean fetching the ids
    of every folder the user can see, and a list of measurements serializes
    several manifests each (see #53).
    """

    def get_queryset(self):
        request = self.context.get("request")
        if request is None or not hasattr(request, "user"):
            return super().get_queryset()
        return ManifestSet.objects.for_user(request.user, VIEW)


class ManifestSerializer(
    FilenameValidationMixin, StrictFieldMixin, serializers.HyperlinkedModelSerializer
):
    """Serializer for Manifest model."""
    class Meta:
        model = Manifest
        fields = [
            # Self
            "url",
            "id",
            # Hyperlinked resources
            "folder",  # should become folder_url in v2
            "uploaded_by",  # should become created_by in v2
            # Model fields
            "filename",
            "file",
            "kind",
            "size",
            "note",
            "created",  # should become created_at in v2
            "updated",  # should become updated_at in v2
            "upload_confirmed",  # should become upload_confirmation_time in v2
            "upload_instructions",
        ]

    #
    # Self
    #
    url = serializers.HyperlinkedIdentityField(
        view_name="files:manifest-api-detail", read_only=True
    )

    #
    # Hyperlinked resources
    #
    folder = _VisibleFolderField(
        view_name="files:folder-api-detail", queryset=ManifestSet.objects.none()
    )
    uploaded_by = serializers.HyperlinkedRelatedField(
        source="created_by", view_name="users:user-v1-detail", read_only=True
    )

    file = serializers.FileField(read_only=True)
    kind = serializers.ChoiceField(choices=Manifest.FILE_KIND_CHOICES, read_only=True)
    size = serializers.IntegerField(
        source="size_bytes", read_only=True, allow_null=True
    )
    note = serializers.CharField(required=False, allow_blank=True, max_length=10000)
    created = serializers.DateTimeField(source="created_at", read_only=True)
    updated = serializers.DateTimeField(source="updated_at", read_only=True)
    upload_confirmed = serializers.DateTimeField(source="confirmed_at", read_only=True)
    upload_instructions = serializers.SerializerMethodField()

    def to_representation(self, instance):
        # Records an upload that has arrived, before any field is read: a
        # manifest created ahead of a direct-to-storage upload has no file until
        # someone looks for it in storage, and the API is where clients ask. A
        # manifest that has its file costs nothing here. Done here and not in
        # `__init__`, which sees no instance when the manifest is nested in
        # another serializer or part of a list.
        instance.confirm_upload()
        return super().to_representation(instance)

    @extend_schema_field(
        {
            "type": "object",
            "properties": {
                "method": {"type": "string"},
                "url": {"type": "string"},
                "fields": {"type": "object"},
            },
            "required": ["method", "url"],
        }
    )
    def get_upload_instructions(self, obj: Manifest) -> dict | None:
        if obj.exists():
            return None
        try:
            return get_upload_instructions_api(obj)
        except RuntimeError:
            return None
