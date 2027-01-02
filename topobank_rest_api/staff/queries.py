"""
Query construction for the staff dashboards.

The dashboards page through potentially every user and every analysis in the
instance, so all derived values have to come out of the database as
annotations. In particular the user list must *not* touch
``User.orcid_id``: on the production user model that property runs a
``SocialAccount`` lookup per user, which would turn a 25-row page into 25
extra queries.
"""

import uuid

from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import Permission
from django.db.models import (
    Case,
    CharField,
    Count,
    DateTimeField,
    F,
    FilteredRelation,
    IntegerField,
    Max,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    TextField,
    Value,
    When,
)
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.functions import Cast, Coalesce
from rest_framework.filters import search_smart_split
from topobank.manager.models import Surface, Topography
from topobank.taskapp.models import TaskStateModel

#
# Terms-of-use acceptance states
#
TERMS_ACCEPTED = "accepted"
TERMS_PARTIAL = "partial"
TERMS_NOT_ACCEPTED = "not_accepted"
TERMS_EXEMPT = "exempt"
TERMS_NOT_REQUIRED = "not_required"
TERMS_UNAVAILABLE = "unavailable"


def _count_per_user(queryset: QuerySet, user_field: str = "created_by"):
    """
    Count rows of ``queryset`` per user as a correlated subquery.

    Subqueries rather than ``Count(..., distinct=True)`` annotations: two
    multi-valued joins on the same query would build a cross product, which
    ``distinct=True`` corrects but does not make cheap.

    The ``.order_by()`` is load-bearing. Both ``Surface`` and ``Topography``
    declare a ``Meta.ordering``, and Django would otherwise carry those
    columns into the ``GROUP BY``, producing one row per object instead of
    one row per user.
    """
    return Coalesce(
        Subquery(
            queryset.filter(**{user_field: OuterRef("pk")})
            .order_by()
            .values(user_field)
            .annotate(n=Count("pk"))
            .values("n")[:1],
            output_field=IntegerField(),
        ),
        Value(0),
    )


def annotate_orcid_from_socialaccount(queryset: QuerySet) -> QuerySet:
    """
    Annotate ``orcid`` by reading the iD out of the allauth
    ``SocialAccount.extra_data`` JSON blob.

    This mirrors what the production ``User.orcid_id`` property does per
    instance, but as a single joined expression, which is what keeps the
    dashboard's query count independent of the page size and makes the column
    searchable and sortable in the database.
    """
    return queryset.annotate(
        # FilteredRelation keeps the join to the single ORCID row, so user
        # rows are not multiplied by unrelated social accounts.
        _orcid_account=FilteredRelation(
            "socialaccount", condition=Q(socialaccount__provider="orcid")
        ),
    ).annotate(
        orcid=KeyTextTransform(
            "path", KeyTransform("orcid-identifier", "_orcid_account__extra_data")
        )
    )


def annotate_orcid(queryset: QuerySet) -> QuerySet:
    """
    Add an ``orcid`` annotation to a user queryset.

    The production user model (``topobank_orcid``) exposes ``orcid_id`` only
    as a Python property, so the iD has to be dug out of the social account.
    Test and mock user models carry ``orcid_id`` as a plain field, which is
    used directly.
    """
    concrete = {
        field.name
        for field in queryset.model._meta.get_fields()
        if getattr(field, "concrete", False)
    }
    if "orcid_id" in concrete:
        return queryset.annotate(orcid=F("orcid_id"))

    if apps.is_installed("allauth.socialaccount"):
        return annotate_orcid_from_socialaccount(queryset)

    return queryset.annotate(orcid=Value(None, output_field=CharField()))


def active_terms_ids():
    """
    Return the IDs of the currently active terms, or ``None`` if the
    terms-and-conditions app is not installed in this deployment.
    """
    if not apps.is_installed("termsandconditions"):
        return None
    from termsandconditions.models import TermsAndConditions

    return list(TermsAndConditions.get_active_terms_ids())


def annotate_terms(queryset: QuerySet, terms_ids) -> QuerySet:
    """
    Annotate how many of the active terms each user has accepted, and when
    they last accepted one.
    """
    if not terms_ids:
        return queryset.annotate(
            num_accepted_terms=Value(0, output_field=IntegerField()),
            terms_accepted_on=Value(None, output_field=DateTimeField()),
        )

    user_terms = apps.get_model("termsandconditions", "UserTermsAndConditions")
    accepted = user_terms.objects.filter(
        user=OuterRef("pk"), terms_id__in=terms_ids
    ).order_by()

    return queryset.annotate(
        num_accepted_terms=Coalesce(
            Subquery(
                accepted.values("user").annotate(n=Count("pk")).values("n")[:1],
                output_field=IntegerField(),
            ),
            Value(0),
        ),
        terms_accepted_on=Subquery(
            accepted.values("user").annotate(m=Max("date_accepted")).values("m")[:1],
            output_field=DateTimeField(),
        ),
    )


def terms_exempt_user_ids(user_ids) -> set:
    """
    Return which of ``user_ids`` are exempt from accepting the terms.

    Mirrors the logic in ``TermsAndConditions.get_active_terms_not_agreed_to``:
    holding ``TERMS_EXCLUDE_USERS_WITH_PERM`` exempts a user, but superusers
    are deliberately *not* exempted by that route (``has_perm`` returns True
    for them regardless), only by ``TERMS_EXCLUDE_SUPERUSERS``.

    Resolved in bulk for a whole page rather than by calling ``has_perm()``
    per row, which would issue two queries per user.
    """
    from django.contrib.auth import get_user_model

    user_ids = list(user_ids)
    if not user_ids:
        return set()

    users = get_user_model().objects.filter(pk__in=user_ids)
    exempt = set()

    if getattr(settings, "TERMS_EXCLUDE_SUPERUSERS", False):
        exempt |= set(users.filter(is_superuser=True).values_list("pk", flat=True))

    perm_label = getattr(settings, "TERMS_EXCLUDE_USERS_WITH_PERM", None)
    if perm_label and "." in perm_label:
        app_label, codename = perm_label.split(".", 1)
        permissions = Permission.objects.filter(
            content_type__app_label=app_label, codename=codename
        )
        exempt |= set(
            users.filter(
                Q(user_permissions__in=permissions)
                | Q(groups__permissions__in=permissions)
            )
            .exclude(is_superuser=True)
            .values_list("pk", flat=True)
        )

    return exempt


def user_dashboard_queryset(terms_ids) -> QuerySet:
    """
    Build the annotated user queryset backing the user dashboard.

    Counts are of objects the user *created*, excluding soft-deleted ones.
    """
    from django.contrib.auth import get_user_model
    from topobank.authorization import get_anonymous_user

    queryset = get_user_model().objects.all()

    anonymous = get_anonymous_user()
    if anonymous is not None:
        queryset = queryset.exclude(pk=anonymous.pk)

    queryset = annotate_orcid(queryset)
    queryset = annotate_terms(queryset, terms_ids)

    return queryset.annotate(
        num_surfaces=_count_per_user(
            Surface.all_objects.filter(deleted_at__isnull=True)
        ),
        num_topographies=_count_per_user(
            Topography.all_objects.filter(deleted_at__isnull=True)
        ),
    )


#
# Task dashboard
#

#: Sort key that puts the tasks currently loading the system at the top.
TASK_STATE_RANK = Case(
    When(task_state=TaskStateModel.STARTED, then=Value(0)),
    When(
        task_state__in=[
            TaskStateModel.PENDING,
            TaskStateModel.PENDING_DEPENDENCIES,
        ],
        then=Value(1),
    ),
    When(task_state=TaskStateModel.RETRY, then=Value(2)),
    When(task_state=TaskStateModel.FAILURE, then=Value(3)),
    When(task_state=TaskStateModel.SUCCESS, then=Value(4)),
    default=Value(5),
    output_field=IntegerField(),
)


#: Columns of a task row: what the list is filtered, ordered and paginated
#: on. The rows of a page are then looked up in the tables of their kinds.
#: `task_kind` and `task_label` are named so as not to collide with a field of
#: any of the models.
TASK_ROW_COLUMNS = (
    "task_kind",
    "pk",
    "state_rank",
    "activity_time",
    "task_state",
    "task_label",
    "task_submission_time",
    "task_start_time",
    "task_end_time",
    "task_memory",
    "created_at",
)


class TaskKind:
    """
    One kind of task on the dashboard: a model that keeps a task state.

    The workers run tasks of all of these, so the dashboard lists them all;
    otherwise a worker shows as busy with nothing in the list to account
    for it.
    """

    #: Identifier in the API (`kind`)
    name = None
    #: What a task of this kind is called; `None` if each row has its own
    label = None
    #: Fields a text search looks at
    search_fields = ("task_error",)
    #: Field holding the user who owns the task, if the model has one
    user_field = None

    def model(self):
        raise NotImplementedError

    def queryset(self) -> QuerySet:
        """All tasks of this kind, whoever owns them."""
        return self.model().objects.all()

    def label_expression(self):
        return Value(self.label, output_field=TextField())

    def filter_queues(self, queryset: QuerySet, queues) -> QuerySet:
        """Restrict to the tasks that run on one of `queues`."""
        return queryset if self.model().celery_queue in queues else queryset.none()

    def queues(self) -> set:
        return {self.model().celery_queue}

    def hydrate(self, pks) -> QuerySet:
        """The tasks with these keys, with all a row of the list shows."""
        return self.queryset().filter(pk__in=pks)


def workflow_queues() -> dict:
    """The queue of every registered workflow, by workflow name."""
    from topobank.analysis.models import WorkflowResult
    from topobank.analysis.registry import get_workflow_names

    queues = {}
    for name in get_workflow_names():
        try:
            queues[name] = WorkflowResult(workflow_name=name).get_celery_queue()
        except Exception:
            # A workflow that cannot be resolved has the default queue below
            pass
    return queues


def default_analysis_queue() -> str:
    queue = settings.TOPOBANK_ANALYSIS_QUEUE
    return getattr(settings, "CELERY_LOGICAL_QUEUE_MAP", {}).get(queue, queue)


class AnalysisTasks(TaskKind):
    name = "analysis"
    search_fields = (
        "workflow_name",
        "name",
        "task_error",
        "subject_topography__name",
        "subject_surface__name",
        "subject_tag__name",
        "created_by__name",
        "created_by__username",
    )
    user_field = "created_by"

    def model(self):
        from topobank.analysis.models import WorkflowResult

        return WorkflowResult

    def label_expression(self):
        return Cast("workflow_name", TextField())

    def filter_queues(self, queryset, queues):
        # The queue is a property of the workflow, not a column. Results of
        # a workflow without a queue of its own, or one no longer registered,
        # are on the default queue.
        by_workflow = workflow_queues()
        if default_analysis_queue() in queues:
            elsewhere = [n for n, q in by_workflow.items() if q not in queues]
            return queryset.exclude(workflow_name__in=elsewhere)
        here = [n for n, q in by_workflow.items() if q in queues]
        return queryset.filter(workflow_name__in=here)

    def queues(self):
        return {default_analysis_queue(), *workflow_queues().values()}

    def hydrate(self, pks):
        return (
            self.queryset()
            .filter(pk__in=pks)
            .select_related(
                "created_by", "subject_topography", "subject_surface", "subject_tag"
            )
            # Surface-set analyses carry their subjects in an M2M;
            # prefetching keeps that at one extra query for the whole page.
            .prefetch_related("surfaces")
        )


class MeasurementTasks(TaskKind):
    name = "measurement"
    label = "Measurement processing"
    search_fields = (
        "name",
        "task_error",
        "surface__name",
        "created_by__name",
        "created_by__username",
    )
    user_field = "created_by"

    def model(self):
        return Topography

    def hydrate(self, pks):
        return self.queryset().filter(pk__in=pks).select_related("created_by", "surface")


class _DownloadTasks(TaskKind):
    def hydrate(self, pks):
        # A container has no owner field: it belongs to the one user its
        # permission set names
        return (
            self.queryset()
            .filter(pk__in=pks)
            .select_related("permissions")
            .prefetch_related("permissions__user_permissions__user")
        )


class DatasetZipTasks(_DownloadTasks):
    """Archives of datasets: a container is a download being written or an
    upload being imported, and its file says which (see `is_dataset_upload`)."""

    name = "dataset-zip"
    label = "Dataset download (ZIP)"
    upload_label = "Dataset upload (ZIP)"

    def model(self):
        from topobank.manager.zip_model import ZipContainer

        return ZipContainer

    def label_expression(self):
        return Case(
            When(manifest__kind="raw", then=Value(self.upload_label)),
            default=Value(self.label),
            output_field=TextField(),
        )

    def hydrate(self, pks):
        return super().hydrate(pks).select_related("manifest")


def is_dataset_upload(container) -> bool:
    """Whether a dataset archive was uploaded to be imported: its file is one
    a user sent ("raw"), not one that was derived from the datasets."""
    manifest = container.manifest
    return manifest is not None and manifest.kind == "raw"


class ResultDownloadTasks(_DownloadTasks):
    name = "result-download"
    label = "Analysis result download (ZIP)"

    def model(self):
        from topobank.analysis.zip_model import ResultZipContainer

        return ResultZipContainer


TASK_KINDS = {
    kind.name: kind
    for kind in (
        AnalysisTasks(),
        MeasurementTasks(),
        DatasetZipTasks(),
        ResultDownloadTasks(),
    )
}


def task_queues() -> list:
    """The queues the tasks on the dashboard run on."""
    queues = set()
    for kind in TASK_KINDS.values():
        queues |= kind.queues()
    return sorted(queues)


def _search(kind: TaskKind, queryset: QuerySet, search: str) -> QuerySet:
    try:
        task_uuid = uuid.UUID(search)
    except ValueError:
        pass
    else:
        # `task_id` is a UUID column and takes no part in a text search. A
        # full UUID is how an operator coming from a log line searches.
        return queryset.filter(Q(task_id=task_uuid) | Q(launcher_task_id=task_uuid))
    # As the search of DRF's `SearchFilter` reads it: terms are separated by
    # whitespace or commas, and quotes keep a phrase together
    for term in search_smart_split(search):
        matches = Q()
        for field in kind.search_fields:
            matches |= Q(**{f"{field}__icontains": term})
        queryset = queryset.filter(matches)
    return queryset


def task_dashboard_rows(
    kinds=None,
    states=None,
    queues=None,
    workflow_name=None,
    created_by=None,
    search=None,
) -> QuerySet:
    """
    The tasks of all kinds as one list of rows (`TASK_ROW_COLUMNS`).

    The kinds live in tables of their own, so this is a union: every filter
    is applied to each kind before the rows are joined, and the result can
    only be ordered and sliced. A filter that a kind has nothing to offer
    for (the workflow of a download, say) leaves that kind out.

    ``activity_time`` collapses the three timestamps into one sortable
    column: a queued task has no start time but does have a submission time,
    and a never-run task has neither.
    """
    parts = []
    for kind in TASK_KINDS.values():
        if kinds and kind.name not in kinds:
            continue
        if workflow_name and kind.name != AnalysisTasks.name:
            continue
        # `None` is no filter; user 0 is one, though no user has that id
        if created_by is not None and kind.user_field is None:
            continue
        queryset = kind.queryset()
        if states:
            queryset = queryset.filter(task_state__in=states)
        if queues:
            queryset = kind.filter_queues(queryset, queues)
        if workflow_name:
            queryset = queryset.filter(workflow_name=workflow_name)
        if created_by is not None:
            queryset = queryset.filter(**{f"{kind.user_field}_id": created_by})
        if search:
            queryset = _search(kind, queryset, search)
        parts.append(
            # `order_by()` drops a default ordering of the model, which a
            # part of a union may not have
            queryset.order_by()
            .annotate(
                task_kind=Value(kind.name, output_field=TextField()),
                state_rank=TASK_STATE_RANK,
                activity_time=Coalesce(
                    "task_start_time", "task_submission_time", "created_at"
                ),
                task_label=kind.label_expression(),
            )
            .values(*TASK_ROW_COLUMNS)
        )
    if not parts:
        from topobank.analysis.models import WorkflowResult

        return WorkflowResult.objects.none().values("pk")
    if len(parts) == 1:
        return parts[0]
    return parts[0].union(*parts[1:], all=True)


def hydrate_tasks(rows) -> list:
    """
    The model instances behind a page of rows, in the order of the rows.

    One query per kind on the page (plus its prefetches), whatever the
    length of the page. A task deleted since the rows were read is left out.
    """
    pks = {}
    for row in rows:
        pks.setdefault(row["task_kind"], []).append(row["pk"])
    found = {}
    for name, kind_pks in pks.items():
        for instance in TASK_KINDS[name].hydrate(kind_pks):
            found[(name, instance.pk)] = instance
    return [
        (row["task_kind"], found[(row["task_kind"], row["pk"])])
        for row in rows
        if (row["task_kind"], row["pk"]) in found
    ]


def task_state_counts(since=None) -> dict:
    """Number of tasks of all kinds by state; those that ended since `since`."""
    counts = {}
    for kind in TASK_KINDS.values():
        queryset = kind.queryset()
        if since is not None:
            queryset = queryset.filter(task_end_time__gte=since)
        for state, n in (
            queryset.values_list("task_state").order_by().annotate(n=Count("pk"))
        ):
            counts[state] = counts.get(state, 0) + n
    return counts
