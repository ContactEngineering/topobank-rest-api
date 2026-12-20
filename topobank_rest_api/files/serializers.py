import logging

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from topobank.files.models import Manifest, ManifestSet

from topobank_rest_api.supplib.mixins import StrictFieldMixin
from topobank_rest_api.utils import (
    get_upload_instructions as get_upload_instructions_api,
)

_log = logging.getLogger(__name__)


class ManifestSerializer(StrictFieldMixin, serializers.HyperlinkedModelSerializer):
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
    folder = serializers.HyperlinkedRelatedField(
        view_name="files:folder-api-detail", queryset=ManifestSet.objects.all()
    )
    uploaded_by = serializers.HyperlinkedRelatedField(
        source="created_by", view_name="users:user-v1-detail", read_only=True
    )

    file = serializers.FileField(read_only=True)
    kind = serializers.ChoiceField(choices=Manifest.FILE_KIND_CHOICES, read_only=True)
    size = serializers.IntegerField(source="size_bytes", read_only=True)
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

    def validate_filename(self, value):
        # A file in a folder of attachments is a name, not a path
        if "/" in value or "\\" in value:
            raise serializers.ValidationError("A file name cannot contain a slash.")
        if value.strip() in ("", ".", ".."):
            raise serializers.ValidationError("This is not a file name.")
        return value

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
