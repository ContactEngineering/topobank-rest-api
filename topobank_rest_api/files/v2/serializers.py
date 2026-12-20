from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from topobank.authorization import get_permission_model
from topobank.authorization.models import EDIT, FULL
from topobank.files.models import Manifest, ManifestSet

from topobank_rest_api.files.serializers import FilenameValidationMixin
from topobank_rest_api.supplib.mixins import StrictFieldMixin
from topobank_rest_api.supplib.serializers import ModelRelatedField, UserField
from topobank_rest_api.utils import (
    get_upload_instructions as get_upload_instructions_api,
)


class ManifestV2Serializer(
    FilenameValidationMixin, StrictFieldMixin, serializers.HyperlinkedModelSerializer
):
    """Serializer for Manifest model."""
    class Meta:
        model = Manifest
        read_only_fields = [
            "id",
            "url",
            "created_by",
            "updated_by",
            "created_at",
            "updated_at",
            "confirmed_at",
            "upload_instructions",
        ]
        fields = read_only_fields + [
            "folder",
            "filename",
            "file",
            "kind",
        ]

    #
    # Self
    #
    url = serializers.HyperlinkedIdentityField(
        view_name="files:manifest-v2-detail", read_only=True
    )

    #
    # Hyperlinked resources
    #
    folder = ModelRelatedField(
        view_name="files:folder-api-detail", read_only=True
    )
    created_by = UserField(read_only=True)
    updated_by = UserField(read_only=True)

    file = serializers.FileField(read_only=True)
    kind = serializers.ChoiceField(choices=Manifest.FILE_KIND_CHOICES, read_only=True)
    confirmed_at = serializers.DateTimeField(read_only=True)
    upload_instructions = serializers.SerializerMethodField()

    def validate_filename(self, value):
        value = super().validate_filename(value)
        # The folder cannot be written here, so the serializer does not check
        # that the name is free in it
        manifest = self.instance
        if (
            manifest is not None
            and manifest.folder_id is not None
            and value != manifest.filename
            and Manifest.objects.filter(folder=manifest.folder_id, filename=value)
            .exclude(pk=manifest.pk)
            .exists()
        ):
            raise serializers.ValidationError(
                "The folder already has a file with this name."
            )
        return value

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
        return None if obj.exists() else get_upload_instructions_api(obj)


class ManifestV2CreateSerializer(
    FilenameValidationMixin, StrictFieldMixin, serializers.HyperlinkedModelSerializer
):
    """Serializer for creating Manifest model instances."""
    class Meta:
        model = Manifest
        required_fields = [
            "filename",
        ]
        fields = required_fields + [
            "folder",
            "kind"
        ]

    # Accepts the id of the folder or the URL the API gives for it
    folder = ModelRelatedField(
        view_name="files:folder-api-detail",
        queryset=ManifestSet.objects.none(),
        # A default, which the check that the name is free in the folder needs
        # to leave the folder optional
        default=None,
        allow_null=True,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request and hasattr(request, "user"):
            # Adding a file to a folder changes the folder. Any other folder is
            # not found, whether it exists or not.
            self.fields["folder"].queryset = ManifestSet.objects.for_user(
                request.user, EDIT
            )

    def create(self, validated_data):
        # Get folder if specified
        folder = validated_data.get("folder", None)

        # UserUpdateMixin will set created_by and updated_by
        _ = validated_data.pop("owned_by")  # Ignored as Manifest doesnt have owned_by

        if folder is not None:
            # Set permissions based on folder if it exists
            validated_data['permissions'] = folder.permissions
            # Files that users add to a folder are attachments, unless the
            # request says otherwise
            if "kind" not in self.initial_data:
                validated_data["kind"] = "att"
        else:
            # Create new permissios set
            # TODO: consider allowing permissions object to be passed in request
            # so it can be tied to surface/topography
            validated_data['permissions'] = get_permission_model().objects.create()
            validated_data['permissions'].grant(
                self.context['request'].user, FULL
            )

        instance = Manifest.objects.create(
            **validated_data
        )
        return instance

    def validate_folder(self, value):
        if value is not None:
            # Check read-only status
            if value.read_only:
                raise serializers.ValidationError(
                    "Cannot create a manifest in a read-only folder."
                )
        return value

    def to_representation(self, instance):
        """Use ManifestV2Serializer for representation after creation."""
        return ManifestV2Serializer(
            instance,
            context=self.context,
        ).data
