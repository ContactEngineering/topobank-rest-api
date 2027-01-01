from datetime import timedelta

from django.db.models import F
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import filters, mixins, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from topobank.taskapp.models import TaskStateModel

from topobank_rest_api.supplib.pagination import TopobankPaginator

from . import queries
from .celery_inspect import get_worker_state
from .filters import NullsLastOrderingFilter
from .permissions import IsStaffUser
from .serializers import (
    TASK_SERIALIZERS,
    StaffTaskSerializer,
    StaffUserSerializer,
    WorkerStateSerializer,
)

VALID_TASK_STATES = {state for state, _ in TaskStateModel.TASK_STATE_CHOICES}


class StaffUserView(viewsets.GenericViewSet, mixins.ListModelMixin):
    """
    Instance-wide list of users, for staff.

    Unlike the regular user endpoint this is not restricted to users you share
    a group with, and it carries the per-user object counts and terms-of-use
    acceptance state that the dashboard displays.
    """

    serializer_class = StaffUserSerializer
    permission_classes = [IsStaffUser]
    pagination_class = TopobankPaginator
    filter_backends = [filters.SearchFilter, NullsLastOrderingFilter]
    search_fields = ["name", "username", "email", "orcid"]
    ordering_fields = [
        "name",
        "username",
        "email",
        "date_joined",
        "last_login",
        "num_surfaces",
        "num_topographies",
        "num_accepted_terms",
        "terms_accepted_on",
        "orcid",
        "is_staff",
        "is_active",
    ]
    ordering = ("-date_joined",)

    def get_terms_ids(self):
        if not hasattr(self, "_terms_ids"):
            self._terms_ids = queries.active_terms_ids()
        return self._terms_ids

    def get_queryset(self):
        return queries.user_dashboard_queryset(self.get_terms_ids())

    def get_serializer_context(self):
        context = super().get_serializer_context()
        terms_ids = self.get_terms_ids()
        context["num_active_terms"] = None if terms_ids is None else len(terms_ids)
        context["terms_exempt_ids"] = getattr(self, "_terms_exempt_ids", set())
        return context

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "search",
                str,
                description="Match against name, username, email or ORCID iD.",
            ),
            OpenApiParameter(
                "ordering",
                str,
                description="Field to order by; prefix with '-' to reverse.",
            ),
        ]
    )
    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        users = page if page is not None else list(queryset)

        # Terms exemptions are permission lookups, so they are resolved once
        # for the whole page instead of via has_perm() per row.
        self._terms_exempt_ids = queries.terms_exempt_user_ids(
            [user.pk for user in users]
        )

        serializer = self.get_serializer(users, many=True)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)


class StaffTaskView(viewsets.GenericViewSet):
    """
    Instance-wide list of tasks, for staff.

    Lists the tasks of every kind the workers run (analyses, the processing
    of measurements, ZIP downloads), so that each busy slot of a worker has
    a row here. Ordered so that the tasks currently occupying workers come
    first, which is what makes the list readable as a picture of the current
    system load.
    """

    serializer_class = StaffTaskSerializer
    permission_classes = [IsStaffUser]
    pagination_class = TopobankPaginator
    #: Columns the list can be ordered by, and the row column behind each
    ordering_fields = {
        "label": "task_label",
        "workflow_name": "task_label",
        "task_state": "task_state",
        "task_submission_time": "task_submission_time",
        "task_start_time": "task_start_time",
        "task_end_time": "task_end_time",
        "task_memory": "task_memory",
        "activity_time": "activity_time",
        "created_at": "created_at",
    }
    #: Running first, then queued, then everything finished; most recent
    #: activity first within each group.
    ordering = ("state_rank", "-activity_time")

    def get_queryset(self):
        params = self.request.query_params
        created_by = params.get("created_by") or None
        if created_by is not None:
            # Not `isdigit`, which takes digits such as "²" that are no number
            try:
                created_by = int(created_by)
            except ValueError:
                raise ValidationError({"created_by": "Must be a user ID."})
            if created_by < 0:
                raise ValidationError({"created_by": "Must be a user ID."})
        for name in ("search", "workflow_name"):
            # PostgreSQL has no NUL characters in text and refuses the query
            if "\x00" in params.get(name, ""):
                raise ValidationError({name: "Null characters are not allowed."})
        return queries.task_dashboard_rows(
            kinds=[k for k in params.getlist("kind") if k in queries.TASK_KINDS],
            states=[s for s in params.getlist("state") if s in VALID_TASK_STATES],
            queues=[q for q in params.getlist("queue") if q],
            workflow_name=params.get("workflow_name"),
            created_by=created_by,
            search=params.get("search", "").strip(),
        )

    def get_ordering(self):
        """
        The requested ordering as expressions on the row columns.

        NULLs always sort last: PostgreSQL defaults to NULLS FIRST on a
        descending sort, which would put every task that never started at the
        top of a list sorted by start time. The kind and the key make the
        order total, so that pages do not overlap.
        """
        requested = [
            term.strip()
            for term in self.request.query_params.get("ordering", "").split(",")
        ]
        fields = [
            ("-" if term.startswith("-") else "")
            + self.ordering_fields[term.lstrip("-")]
            for term in requested
            if term.lstrip("-") in self.ordering_fields
        ] or list(self.ordering)
        terms = [
            F(field[1:]).desc(nulls_last=True)
            if field.startswith("-")
            else F(field).asc(nulls_last=True)
            for field in fields
        ]
        return terms + [F("task_kind").asc(), F("pk").desc()]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "kind",
                str,
                description=(
                    "Kind of task to list; may be repeated. One of: "
                    + ", ".join(queries.TASK_KINDS)
                ),
            ),
            OpenApiParameter(
                "state",
                str,
                description=(
                    "Task state to filter by; may be repeated. One of: "
                    + ", ".join(sorted(VALID_TASK_STATES))
                ),
            ),
            OpenApiParameter(
                "queue",
                str,
                description=(
                    "Celery queue the task runs on; may be repeated. The "
                    "queues in use are in the summary."
                ),
            ),
            OpenApiParameter(
                "workflow_name", str, description="Lists analyses only."
            ),
            OpenApiParameter("created_by", int, description="User ID."),
            OpenApiParameter(
                "search",
                str,
                description=(
                    "Match against workflow name, result or measurement name, "
                    "error message, subject name or creator. A full task UUID "
                    "matches the Celery task ID exactly."
                ),
            ),
            OpenApiParameter(
                "ordering",
                str,
                description=(
                    "Comma-separated columns, `-` for descending. One of: "
                    + ", ".join(sorted(ordering_fields))
                ),
            ),
        ],
        responses={200: StaffTaskSerializer(many=True)},
    )
    def list(self, request, *args, **kwargs):
        rows = self.get_queryset().order_by(*self.get_ordering())
        page = self.paginate_queryset(rows)
        data = [
            TASK_SERIALIZERS[kind](instance, context=self.get_serializer_context()).data
            for kind, instance in queries.hydrate_tasks(
                page if page is not None else list(rows)
            )
        ]
        if page is not None:
            return self.get_paginated_response(data)
        return Response(data)

    @extend_schema(
        responses={
            200: {
                "type": "object",
                "properties": {
                    "total": {"type": "integer"},
                    "by_state": {"type": "object"},
                    "running": {"type": "integer"},
                    "pending": {"type": "integer"},
                    "failed_last_24h": {"type": "integer"},
                    "finished_last_24h": {"type": "integer"},
                    "queues": {"type": "array", "items": {"type": "string"}},
                },
            }
        }
    )
    @action(detail=False, methods=["get"])
    def summary(self, request):
        """
        Instance-wide task counts, over the tasks of all kinds.

        Deliberately computed over *all* tasks rather than the currently
        filtered list: this is the system-load headline, and it should not
        change when the operator narrows the table below it. `queues` lists
        the queues the tasks run on, for the queue filter.
        """
        by_state = queries.task_state_counts()
        recent = queries.task_state_counts(
            since=timezone.now() - timedelta(hours=24)
        )

        pending = sum(
            by_state.get(state, 0)
            for state in (
                TaskStateModel.PENDING,
                TaskStateModel.PENDING_DEPENDENCIES,
                TaskStateModel.RETRY,
            )
        )

        return Response(
            {
                "total": sum(by_state.values()),
                "by_state": by_state,
                "running": by_state.get(TaskStateModel.STARTED, 0),
                "pending": pending,
                "failed_last_24h": recent.get(TaskStateModel.FAILURE, 0),
                "finished_last_24h": recent.get(TaskStateModel.SUCCESS, 0),
                "queues": queries.task_queues(),
            }
        )


@extend_schema(
    description=(
        "State of the Celery worker fleet: how many workers are registered, "
        "which machines they run on, and how many tasks can run in parallel. "
        "Returns `available: false` (with HTTP 200) when the broker cannot be "
        "reached or no worker replies."
    ),
    responses={200: WorkerStateSerializer},
)
@api_view(["GET"])
@permission_classes([IsStaffUser])
def workers(request):
    # `refresh` bypasses the short-lived cache, for when an operator has just
    # started or stopped a worker and wants to see it immediately.
    use_cache = request.query_params.get("refresh") not in ("1", "true", "yes")
    return Response(WorkerStateSerializer(get_worker_state(use_cache=use_cache)).data)
