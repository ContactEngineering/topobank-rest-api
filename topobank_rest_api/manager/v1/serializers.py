import logging

import pydantic
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.reverse import reverse
from tagulous.contrib.drf import TagRelatedManagerField
from topobank.manager.models import Surface, Tag, Topography
from topobank.manager.utils import to_natural_length_unit

from topobank_rest_api.supplib.mixins import StrictFieldMixin
from topobank_rest_api.utils import get_api_url

from ...files.serializers import ManifestSerializer
from ...properties.serializers import PropertiesField
from ...taskapp.serializers import TaskStateModelSerializer
from .. import derived as derived_files
from ..derived import DerivedHyperlinkedRelatedField

_log = logging.getLogger(__name__)


# Try to import publication serializers if they exist, to register the
# publication field in TagSerializer
# try:
#     import topobank_publication.serializers  # noqa: F401
# except ImportError:
#     pass


class TagSerializer(StrictFieldMixin, serializers.HyperlinkedModelSerializer):
    """Serializer for Tag model."""
    class Meta:
        model = Tag
        fields = [
            "url",
            "api",
            "id",
            "name",
            "children",
            "path",
            "label",
            "slug",
            "level",
            "count",
        ]

    url = serializers.HyperlinkedIdentityField(
        view_name="manager:tag-api-detail", lookup_field="name", read_only=True
    )
    api = serializers.SerializerMethodField()
    children = serializers.SerializerMethodField()

    @extend_schema_field(
        {
            "type": "object",
            "properties": {
                "set_permissions": {"type": "string"},
                "async_download": {"type": "string"},
            },
            "required": ["set_permissions", "async_download"],
        }
    )
    def get_api(self, obj: Tag) -> dict:
        return {
            "set_permissions": reverse(
                "manager:set-tag-permissions",
                kwargs={"name": obj.name},
                request=self.context["request"],
            ),
            "async_download": reverse(
                "manager:tag-download-v2",
                kwargs={"name": obj.name},
                request=self.context["request"],
            ),
        }

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_children(self, obj: Tag):
        request = self.context["request"]
        obj.authorize_user(request.user, "view")
        return obj.get_children()


class TopographySerializer(StrictFieldMixin, TaskStateModelSerializer):
    """Serializer for Topography model."""
    class Meta:
        model = Topography
        fields = [
            # Self
            "url",
            "id",
            # Auxiliary API endpoints
            "api",
            # Deprecations
            "surface",
            "creator",
            "datafile",
            "squeezed_datafile",
            "thumbnail",
            "attachments",
            "deepzoom",
            # Everything else
            "derived",
            "name",
            "datafile_format",
            "channel_names",
            "data_source",
            "description",
            "measurement_date",
            "size_editable",
            "size_x",
            "size_y",
            "unit_editable",
            "unit",
            "height_scale_editable",
            "height_scale",
            "has_undefined_data",
            "undefined_data_fraction",
            "fill_undefined_data_mode",
            "detrend_mode",
            "detrend_parameters",
            "resolution_x",
            "resolution_y",
            "bandwidth_lower",
            "bandwidth_upper",
            "short_reliability_cutoff",
            "is_periodic_editable",
            "is_periodic",
            "instrument_name",
            "instrument_type",
            "instrument_parameters",
            "data_history",
            "detected_data_history",
            "data_processing_steps",
            "is_metadata_complete",
            "creation_datetime",
            "modification_datetime",
            "task_duration",
            "task_error",
            "task_progress",
            "task_state",
            "tags",
            "permissions",
        ]

    # Self
    url = serializers.HyperlinkedIdentityField(
        view_name="manager:topography-api-detail", read_only=True
    )

    # Deprecated
    creator = serializers.HyperlinkedRelatedField(
        source="created_by", view_name="users:user-v1-detail", read_only=True
    )
    surface = serializers.HyperlinkedRelatedField(
        view_name="manager:surface-api-detail", queryset=Surface.objects.all()
    )
    datafile = ManifestSerializer(required=False)
    # Files in `derived`, by name
    squeezed_datafile = serializers.SerializerMethodField()
    thumbnail = serializers.SerializerMethodField()
    deepzoom = DerivedHyperlinkedRelatedField(
        view_name="files:folder-api-detail", lookup=derived_files.deepzoom
    )
    attachments = serializers.HyperlinkedRelatedField(
        view_name="files:folder-api-detail", read_only=True
    )

    # These fields have been renamed in the model
    creation_datetime = serializers.DateTimeField(
        source="created_at", read_only=True
    )
    modification_datetime = serializers.DateTimeField(
        source="updated_at", read_only=True
    )

    # Auxiliary API endpoints
    api = serializers.SerializerMethodField()

    # Everything else
    # All files that processing derived from the data file, `{filename: manifest}`
    derived = serializers.HyperlinkedRelatedField(
        view_name="files:folder-api-detail", read_only=True, allow_null=True
    )
    tags = TagRelatedManagerField(required=False)
    is_metadata_complete = serializers.SerializerMethodField()
    permissions = serializers.SerializerMethodField()
    # How the data was processed, as the data file says; determined by the
    # inspection of the file and not set through the API
    detected_data_history = serializers.ChoiceField(
        choices=Topography.DATA_HISTORY_CHOICES, read_only=True, allow_null=True
    )
    data_processing_steps = serializers.JSONField(read_only=True, allow_null=True)

    def validate_data_history(self, value):
        # Unknown is stored as null; an empty string (what a form sends for
        # "not specified") means the same
        return value or None

    def validate(self, data: dict) -> dict:
        read_only_fields = []
        if self.instance is not None:
            if not self.instance.size_editable:
                if "size_x" in data:
                    read_only_fields += ["size_x"]
                if "size_y" in data:
                    read_only_fields += ["size_y"]
            if not self.instance.unit_editable:
                if "unit" in data:
                    read_only_fields += ["unit"]
            if not self.instance.height_scale_editable:
                if "unit" in data:
                    read_only_fields += ["height_scale"]
            if not self.instance.is_periodic_editable:
                if "is_periodic" in data:
                    read_only_fields += ["is_periodic"]
            if len(read_only_fields) > 0:
                s = ", ".join([f"`{name}`" for name in read_only_fields])
                raise serializers.ValidationError(
                    f"{s} is given by the data file and cannot be set"
                )
        return super().validate(data)

    def to_representation(self, instance):
        # Present the physical size in the most natural length unit (fewest
        # digits). This is the single point where size unit conversion happens;
        # the raw file values are left untouched in the database.
        data = super().to_representation(instance)
        size_x, size_y, unit = to_natural_length_unit(
            data.get("size_x"), data.get("size_y"), data.get("unit")
        )
        data["size_x"] = size_x
        data["size_y"] = size_y
        data["unit"] = unit
        return data

    @extend_schema_field(
        {
            "type": "object",
            "properties": {
                "force_inspect": {"type": "string"},
            },
            "required": ["force_inspect"],
        }
    )
    def get_api(self, obj: Topography) -> dict:
        return {
            "force_inspect": reverse(
                "manager:force-inspect",
                kwargs={"pk": obj.id},
                request=self.context["request"],
            ),
        }

    def _manifest(self, manifest):
        if manifest is None:
            return None
        return ManifestSerializer(manifest, context=self.context).data

    @extend_schema_field(ManifestSerializer(allow_null=True))
    def get_squeezed_datafile(self, obj: Topography) -> dict | None:
        return self._manifest(derived_files.squeezed_datafile(obj))

    @extend_schema_field(ManifestSerializer(allow_null=True))
    def get_thumbnail(self, obj: Topography) -> dict | None:
        return self._manifest(derived_files.thumbnail(obj))

    def get_is_metadata_complete(self, obj: Topography) -> bool:
        return obj.is_metadata_complete

    @extend_schema_field(
        {
            "type": "object",
            "properties": {
                "current_user": {
                    "type": "object",
                    "properties": {
                        "user": {"type": "string", "format": "uri"},
                        "permission": {"type": "string"},
                    },
                },
                "other_users": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "user": {"type": "string", "format": "uri"},
                            "permission": {"type": "string"},
                        },
                    },
                },
            },
        }
    )
    def get_permissions(self, obj: Topography) -> dict:
        request = self.context["request"]
        current_user = request.user
        user_permissions = obj.permissions.user_permissions.all()
        return {
            "current_user": {
                "user": get_api_url(current_user, request),
                "permission": obj.get_permission(current_user),
            },
            "other_users": [
                {
                    "user": get_api_url(perm.user, request),
                    "permission": perm.allow,
                }
                for perm in user_permissions
                if perm.user != current_user
            ],
        }

    def update(self, instance: Topography, validated_data: dict):
        if "surface" in validated_data:
            raise serializers.ValidationError(
                {"message": "You cannot change the `surface` of a topography"}
            )
        try:
            return super().update(instance, validated_data)
        except pydantic.ValidationError as exc:
            # The kwargs that were provided do not match the function
            raise serializers.ValidationError({"message": str(exc)})


class SurfaceSerializer(StrictFieldMixin, serializers.HyperlinkedModelSerializer):
    """Serializer for Surface model."""
    class Meta:
        model = Surface
        fields = [
            # Self
            "url",
            "id",
            # Auxiliary API endpoints
            "api",
            # Deprecations
            "creator",
            "topography_set",
            "attachments",
            "topographies",
            # Everything else
            "name",
            "category",
            "description",
            "tags",
            "creation_datetime",
            "modification_datetime",
            "permissions",
            "properties",
        ]

    # Self
    url = serializers.HyperlinkedIdentityField(
        view_name="manager:surface-api-detail", read_only=True
    )

    # Auxiliary API endpoints
    api = serializers.SerializerMethodField()

    # Deprecations
    creator = serializers.HyperlinkedRelatedField(
        source="created_by", view_name="users:user-v1-detail", read_only=True
    )
    topography_set = TopographySerializer(many=True, read_only=True)
    attachments = serializers.HyperlinkedRelatedField(
        view_name="files:folder-api-detail", read_only=True
    )
    topographies = serializers.SerializerMethodField()

    # Everything else
    properties = PropertiesField(required=False)
    tags = TagRelatedManagerField(required=False)
    permissions = serializers.SerializerMethodField()

    # These fields have been renamed in the model
    creation_datetime = serializers.DateTimeField(
        source="created_at", read_only=True
    )
    modification_datetime = serializers.DateTimeField(
        source="updated_at", read_only=True
    )

    @extend_schema_field(
        {
            "type": "object",
            "properties": {
                "set_permissions": {"type": "string"},
                "download": {"type": "string"},
                "async_download": {"type": "string"},
            },
            "required": ["set_permissions", "download", "async_download"],
        }
    )
    def get_api(self, obj: Surface) -> dict:
        return {
            "set_permissions": reverse(
                "manager:set-surface-permissions",
                kwargs={"pk": obj.id},
                request=self.context["request"],
            ),
            "download": reverse(
                "manager:surface-download",
                kwargs={"surface_ids": obj.id},
                request=self.context["request"],
            ),
            "async_download": reverse(
                "manager:surface-download-v2",
                kwargs={"surface_ids": obj.id},
                request=self.context["request"],
            ),
        }

    @extend_schema_field(
        {
            "type": "object",
            "properties": {
                "current_user": {
                    "type": "object",
                    "properties": {
                        "user": {"type": "string", "format": "uri"},
                        "permission": {"type": "string"},
                    },
                },
                "other_users": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "user": {"type": "string", "format": "uri"},
                            "permission": {"type": "string"},
                        },
                    },
                },
            },
        }
    )
    def get_permissions(self, obj):
        request = self.context["request"]
        current_user = request.user
        user_permissions = obj.permissions.user_permissions.all()
        return {
            "current_user": {
                "user": get_api_url(current_user, request),
                "permission": obj.get_permission(current_user),
            },
            "other_users": [
                {
                    "user": get_api_url(perm.user, request),
                    "permission": perm.allow,
                }
                for perm in user_permissions
                if perm.user != current_user
            ],
        }

    @extend_schema_field(serializers.URLField())
    def get_topographies(self, obj):
        request = self.context["request"]
        return (
            f"{reverse('manager:topography-api-list', request=request)}"
            f"?surface={obj.id}"
        )

    # def get_topographies_url(self, obj):
    #     request = self.context["request"]
    #     return (
    #         f"{reverse('manager:topography-api-list', request=request)}"
    #         f"?surface={obj.id}"
    #     )
