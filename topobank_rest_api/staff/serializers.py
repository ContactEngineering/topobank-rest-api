from typing import Optional

from django.contrib.auth import get_user_model
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from topobank.analysis.models import WorkflowResult
from topobank.taskapp.models import TaskStateModel

from . import queries

#: Truncation length for error messages in the list view. The full traceback
#: stays available on the regular analysis detail endpoint.
MAX_ERROR_LENGTH = 300


class StaffUserSerializer(serializers.ModelSerializer):
    """
    One row of the staff user dashboard.

    Every derived value is read off an annotation set up in
    :mod:`topobank_rest_api.staff.queries`; nothing here may touch a related
    manager, or the list view degenerates into an N+1.
    """

    class Meta:
        model = get_user_model()
        fields = [
            "id",
            "name",
            "username",
            "email",
            "orcid",
            "terms_status",
            "terms_accepted_on",
            "date_joined",
            "last_login",
            "num_surfaces",
            "num_topographies",
            "is_active",
            "is_staff",
            "admin_url",
        ]
        read_only_fields = fields

    orcid = serializers.CharField(read_only=True, allow_null=True)
    num_surfaces = serializers.IntegerField(read_only=True)
    num_topographies = serializers.IntegerField(read_only=True)
    terms_accepted_on = serializers.DateTimeField(read_only=True, allow_null=True)
    terms_status = serializers.SerializerMethodField()
    admin_url = serializers.SerializerMethodField()

    def get_terms_status(self, obj) -> str:
        num_active = self.context.get("num_active_terms")
        if num_active is None:
            # The terms-and-conditions app is not installed here.
            return queries.TERMS_UNAVAILABLE
        if obj.pk in self.context.get("terms_exempt_ids", set()):
            return queries.TERMS_EXEMPT
        if num_active == 0:
            return queries.TERMS_NOT_REQUIRED
        accepted = getattr(obj, "num_accepted_terms", 0) or 0
        if accepted >= num_active:
            return queries.TERMS_ACCEPTED
        if accepted > 0:
            return queries.TERMS_PARTIAL
        return queries.TERMS_NOT_ACCEPTED

    def get_admin_url(self, obj) -> str:
        meta = obj._meta
        try:
            return reverse(
                f"admin:{meta.app_label}_{meta.model_name}_change", args=[obj.pk]
            )
        except NoReverseMatch:
            # The user model is not registered with the admin in this
            # deployment (or the admin is not installed at all).
            return None


def _user_summary(user) -> dict:
    if user is None:
        return None
    username = user.get_username()
    # `name` is not a reliable label. It is a plain non-blank-validated
    # CharField, and the production user model fills it from first/last
    # name, which yields a whitespace-only string for accounts that have
    # neither (the anonymous user, for one). Fall back to the username so
    # that clients never receive an empty label, which renders as "this
    # task has no user".
    name = (getattr(user, "name", "") or "").strip()
    return {"id": user.id, "name": name or username, "username": username}


class StaffTaskSerializer(serializers.Serializer):
    """
    One row of the staff task dashboard.

    The tasks are of several kinds (`queries.TASK_KINDS`), each a model of
    its own. This class holds what they share, through `TaskStateModel`; a
    subclass per kind says what the task is called, what it works on, whose
    it is and on which queue it runs. Keys are unique within a kind only:
    `kind` and `id` together identify a row.
    """

    kind = serializers.SerializerMethodField()
    id = serializers.IntegerField(read_only=True)
    label = serializers.SerializerMethodField()
    name = serializers.SerializerMethodField()
    workflow_name = serializers.SerializerMethodField()
    # Read the stored state rather than TaskStateModel.get_task_state(), which
    # would query the Celery result backend once per row.
    task_state = serializers.CharField(read_only=True)
    task_state_display = serializers.SerializerMethodField()
    is_running = serializers.SerializerMethodField()
    subject = serializers.SerializerMethodField()
    created_by = serializers.SerializerMethodField()
    queue = serializers.SerializerMethodField()
    task_id = serializers.UUIDField(read_only=True, allow_null=True)
    task_submission_time = serializers.DateTimeField(read_only=True, allow_null=True)
    task_start_time = serializers.DateTimeField(read_only=True, allow_null=True)
    task_end_time = serializers.DateTimeField(read_only=True, allow_null=True)
    duration = serializers.SerializerMethodField()
    task_memory = serializers.IntegerField(read_only=True, allow_null=True)
    task_error = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField(read_only=True, allow_null=True)

    #: The kind this class serializes, a key of `queries.TASK_KINDS`
    kind_name = None

    def get_kind(self, obj) -> str:
        return self.kind_name

    def get_label(self, obj) -> str:
        """What the task does, for the reader of the list."""
        return queries.TASK_KINDS[self.kind_name].label

    def get_name(self, obj) -> Optional[str]:
        return None

    def get_workflow_name(self, obj) -> Optional[str]:
        return None

    def get_task_state_display(self, obj) -> str:
        return dict(TaskStateModel.TASK_STATE_CHOICES).get(
            obj.task_state, obj.task_state
        )

    def get_is_running(self, obj) -> bool:
        return obj.task_state == TaskStateModel.STARTED

    @extend_schema_field(
        {
            "type": "object",
            "nullable": True,
            "properties": {
                "type": {"type": "string"},
                "id": {"type": "integer", "nullable": True},
                "name": {"type": "string"},
                "count": {"type": "integer"},
            },
        }
    )
    def get_subject(self, obj) -> dict:
        return None

    def get_user(self, obj):
        """The user whose task this is, or `None`."""
        return None

    @extend_schema_field(
        {
            "type": "object",
            "nullable": True,
            "properties": {
                "id": {"type": "integer"},
                "name": {"type": "string"},
                "username": {"type": "string"},
            },
        }
    )
    def get_created_by(self, obj) -> dict:
        return _user_summary(self.get_user(obj))

    def get_queue(self, obj) -> str:
        return obj.celery_queue

    def get_duration(self, obj) -> Optional[float]:
        if obj.task_start_time is None:
            return None
        if obj.task_end_time is not None:
            return (obj.task_end_time - obj.task_start_time).total_seconds()
        if obj.task_state == TaskStateModel.STARTED:
            # Still running: report elapsed time so the dashboard can show a
            # task that has been going for an hour as such.
            return (timezone.now() - obj.task_start_time).total_seconds()
        return None

    def get_task_error(self, obj) -> str:
        error = obj.task_error or ""
        if len(error) > MAX_ERROR_LENGTH:
            return error[:MAX_ERROR_LENGTH] + "…"
        return error


class AnalysisTaskSerializer(StaffTaskSerializer):
    kind_name = "analysis"

    def get_label(self, obj: WorkflowResult) -> str:
        return obj.workflow_name

    def get_name(self, obj: WorkflowResult) -> str:
        return obj.name

    def get_workflow_name(self, obj: WorkflowResult) -> str:
        return obj.workflow_name

    def get_subject(self, obj: WorkflowResult) -> dict:
        if obj.subject_topography_id is not None:
            topography = obj.subject_topography
            return {
                "type": "measurement",
                "id": topography.id,
                "name": topography.name,
                "surface_id": topography.surface_id,
                "count": 1,
            }
        if obj.subject_surface_id is not None:
            surface = obj.subject_surface
            return {
                "type": "dataset",
                "id": surface.id,
                "name": surface.name,
                "count": 1,
            }
        if obj.subject_tag_id is not None:
            tag = obj.subject_tag
            return {"type": "tag", "id": tag.id, "name": tag.name, "count": 1}

        # Surface-set analyses: `surfaces` is prefetched by the dashboard
        # queryset, so this does not hit the database.
        surfaces = list(obj.surfaces.all())
        if len(surfaces) == 1:
            return {
                "type": "dataset",
                "id": surfaces[0].id,
                "name": surfaces[0].name,
                "count": 1,
            }
        if surfaces:
            return {
                "type": "datasets",
                "id": None,
                "name": f"{len(surfaces)} datasets",
                "count": len(surfaces),
            }
        return None

    def get_user(self, obj: WorkflowResult):
        return obj.created_by

    def get_queue(self, obj: WorkflowResult) -> str:
        try:
            return obj.get_celery_queue()
        except Exception:
            # Resolving the queue goes through the workflow registry, which
            # has nothing to offer for results of a workflow that has since
            # been unregistered (e.g. a removed plugin). Those rows should
            # still be listed, on the queue the queue filter finds them on.
            return queries.default_analysis_queue()


class MeasurementTaskSerializer(StaffTaskSerializer):
    kind_name = "measurement"

    def get_subject(self, obj) -> dict:
        return {
            "type": "measurement",
            "id": obj.id,
            "name": obj.name,
            "surface_id": obj.surface_id,
            "count": 1,
        }

    def get_user(self, obj):
        return obj.created_by


class DownloadTaskSerializer(StaffTaskSerializer):
    """A ZIP container, which belongs to the one user of its permission set."""

    def get_user(self, obj):
        if obj.permissions is None:
            return None
        # Prefetched by the dashboard query, hence `all()` and not `first()`
        user_permissions = list(obj.permissions.user_permissions.all())
        return user_permissions[0].user if user_permissions else None


class DatasetDownloadTaskSerializer(DownloadTaskSerializer):
    kind_name = "dataset-zip"

    def get_label(self, obj) -> str:
        kind = queries.TASK_KINDS[self.kind_name]
        return kind.upload_label if queries.is_dataset_upload(obj) else kind.label


class ResultDownloadTaskSerializer(DownloadTaskSerializer):
    kind_name = "result-download"


TASK_SERIALIZERS = {
    serializer.kind_name: serializer
    for serializer in (
        AnalysisTaskSerializer,
        MeasurementTaskSerializer,
        DatasetDownloadTaskSerializer,
        ResultDownloadTaskSerializer,
    )
}


class WorkerSerializer(serializers.Serializer):
    """A single Celery worker as reported by ``app.control.inspect``."""

    nodename = serializers.CharField(read_only=True)
    hostname = serializers.CharField(read_only=True)
    concurrency = serializers.IntegerField(read_only=True)
    min_concurrency = serializers.IntegerField(read_only=True, allow_null=True)
    pool = serializers.CharField(read_only=True, allow_null=True)
    pid = serializers.IntegerField(read_only=True, allow_null=True)
    uptime = serializers.IntegerField(read_only=True, allow_null=True)
    processed = serializers.IntegerField(read_only=True)
    software = serializers.CharField(read_only=True, allow_null=True)
    queues = serializers.ListField(child=serializers.CharField(), read_only=True)
    active_tasks = serializers.IntegerField(read_only=True)
    reserved_tasks = serializers.IntegerField(read_only=True)


class WorkerStateSerializer(serializers.Serializer):
    """The worker fleet as a whole."""

    available = serializers.BooleanField(read_only=True)
    reason = serializers.CharField(read_only=True, allow_null=True)
    workers = WorkerSerializer(many=True, read_only=True)
    num_workers = serializers.IntegerField(read_only=True)
    total_concurrency = serializers.IntegerField(read_only=True)
    active_tasks = serializers.IntegerField(read_only=True)
    reserved_tasks = serializers.IntegerField(read_only=True)
    free_slots = serializers.IntegerField(read_only=True)
    queues = serializers.ListField(child=serializers.CharField(), read_only=True)
