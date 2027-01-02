"""Tests for the staff task dashboard endpoint."""

import datetime
import uuid

import pytest
from django.utils import timezone
from rest_framework.reverse import reverse
from topobank.analysis.models import WorkflowResult
from topobank.analysis.zip_model import ResultZipContainer
from topobank.manager.models import Topography
from topobank.manager.zip_model import ZipContainer
from topobank.taskapp.models import TaskStateModel
from topobank.testing.factories import (
    SurfaceAnalysisFactory,
    SurfaceFactory,
    Topography1DFactory,
    TopographyAnalysisFactory,
)
from topobank.testing.mock_auth.authorization.models import PermissionSet


def _download(model, user):
    """A ZIP container as a download request of `user` creates it."""
    permissions = PermissionSet.objects.create()
    permissions.grant(user, "full")
    return model.objects.create(permissions=permissions)


def _set_state(analysis, state, started=None, ended=None, submitted=None):
    analysis.task_state = state
    analysis.task_start_time = started
    analysis.task_end_time = ended
    analysis.task_submission_time = submitted or timezone.now()
    analysis.save(
        update_fields=[
            "task_state",
            "task_start_time",
            "task_end_time",
            "task_submission_time",
        ]
    )
    return analysis


@pytest.fixture
def analyses(db, user_alice, test_workflow):
    """One analysis in each of the interesting task states."""
    now = timezone.now()
    surface = SurfaceFactory(created_by=user_alice)
    topographies = [
        Topography1DFactory(surface=surface, created_by=user_alice) for _ in range(4)
    ]

    succeeded = _set_state(
        TopographyAnalysisFactory(subject_topography=topographies[0]),
        TaskStateModel.SUCCESS,
        started=now - datetime.timedelta(minutes=30),
        ended=now - datetime.timedelta(minutes=29),
    )
    running = _set_state(
        TopographyAnalysisFactory(subject_topography=topographies[1]),
        TaskStateModel.STARTED,
        started=now - datetime.timedelta(minutes=5),
    )
    pending = _set_state(
        TopographyAnalysisFactory(subject_topography=topographies[2]),
        TaskStateModel.PENDING,
        submitted=now - datetime.timedelta(minutes=1),
    )
    failed = _set_state(
        TopographyAnalysisFactory(subject_topography=topographies[3]),
        TaskStateModel.FAILURE,
        started=now - datetime.timedelta(minutes=10),
        ended=now - datetime.timedelta(minutes=9),
    )
    failed.task_error = "Something went wrong"
    failed.save(update_fields=["task_error"])

    return {
        "succeeded": succeeded,
        "running": running,
        "pending": pending,
        "failed": failed,
        "surface": surface,
    }


@pytest.mark.django_db
def test_requires_staff(api_client, user_alice, user_staff):
    url = reverse("staff:task-list")

    assert api_client.get(url).status_code == 403

    api_client.force_authenticate(user_alice)
    assert api_client.get(url).status_code == 403

    api_client.force_authenticate(user_staff)
    assert api_client.get(url).status_code == 200


@pytest.mark.django_db
def test_summary_requires_staff(api_client, user_alice, user_staff):
    url = reverse("staff:task-summary")

    api_client.force_authenticate(user_alice)
    assert api_client.get(url).status_code == 403

    api_client.force_authenticate(user_staff)
    assert api_client.get(url).status_code == 200


@pytest.mark.django_db
def test_running_tasks_come_first(api_client, user_staff, analyses):
    api_client.force_authenticate(user_staff)
    response = api_client.get(reverse("staff:task-list"))
    assert response.status_code == 200

    states = [row["task_state"] for row in response.data["results"]]
    # Running, then queued, then everything terminal.
    assert states[0] == TaskStateModel.STARTED
    assert states[1] == TaskStateModel.PENDING
    assert set(states[2:]) == {TaskStateModel.SUCCESS, TaskStateModel.FAILURE}

    assert response.data["results"][0]["is_running"] is True
    assert response.data["results"][1]["is_running"] is False


@pytest.mark.django_db
def test_ignores_object_permissions(api_client, user_staff, analyses):
    """
    Staff must see every task, including analyses they have no permission on.
    """
    api_client.force_authenticate(user_staff)
    response = api_client.get(reverse("staff:task-list"))
    assert response.data["count"] == (
        WorkflowResult.objects.count() + Topography.objects.count()
    )
    kinds = [row["kind"] for row in response.data["results"]]
    assert kinds.count("analysis") == kinds.count("measurement") == 4


@pytest.mark.django_db
def test_row_contents(api_client, user_staff, user_alice, analyses):
    api_client.force_authenticate(user_staff)
    response = api_client.get(reverse("staff:task-list"))
    rows = {
        row["id"]: row
        for row in response.data["results"]
        if row["kind"] == "analysis"
    }

    running = rows[analyses["running"].id]
    assert running["workflow_name"] == "topobank.testing.test"
    assert running["label"] == "topobank.testing.test"
    assert running["task_state_display"] == "started"
    assert running["created_by"]["username"] == user_alice.username
    assert running["subject"]["type"] == "measurement"
    assert running["subject"]["name"] == analyses["running"].subject_topography.name
    assert running["queue"] == "analysis"
    # A running task reports elapsed time rather than nothing.
    assert running["duration"] > 0

    succeeded = rows[analyses["succeeded"].id]
    assert succeeded["duration"] == pytest.approx(60, abs=5)

    pending = rows[analyses["pending"].id]
    assert pending["duration"] is None

    failed = rows[analyses["failed"].id]
    assert failed["task_error"] == "Something went wrong"


@pytest.mark.django_db
def test_surface_subject(api_client, user_staff, user_alice, test_workflow):
    surface = SurfaceFactory(created_by=user_alice)
    analysis = SurfaceAnalysisFactory(subject_surface=surface)

    api_client.force_authenticate(user_staff)
    response = api_client.get(reverse("staff:task-list"))
    row = {(r["kind"], r["id"]): r for r in response.data["results"]}[
        ("analysis", analysis.id)
    ]

    assert row["subject"]["type"] == "dataset"
    assert row["subject"]["name"] == surface.name


@pytest.mark.django_db
def test_state_filter(api_client, user_staff, analyses):
    api_client.force_authenticate(user_staff)
    url = reverse("staff:task-list")

    response = api_client.get(url, {"state": TaskStateModel.STARTED})
    assert response.data["count"] == 1
    assert response.data["results"][0]["id"] == analyses["running"].id

    # Repeated parameter is a union
    response = api_client.get(
        url, {"state": [TaskStateModel.STARTED, TaskStateModel.PENDING]}
    )
    assert response.data["count"] == 2

    # An unknown state is ignored rather than erroring
    response = api_client.get(url, {"state": "not-a-state"})
    assert response.data["count"] == 8


@pytest.mark.django_db
def test_created_by_filter(api_client, user_staff, user_alice, analyses):
    api_client.force_authenticate(user_staff)
    url = reverse("staff:task-list")

    assert api_client.get(url, {"created_by": user_alice.id}).data["count"] == 8
    assert api_client.get(url, {"created_by": user_staff.id}).data["count"] == 0
    assert api_client.get(url, {"created_by": "alice"}).status_code == 400
    # No user has the id 0, which is a filter all the same
    assert api_client.get(url, {"created_by": 0}).data["count"] == 0
    assert api_client.get(url, {"created_by": ""}).data["count"] == 8
    # Digits that are no number
    assert api_client.get(url, {"created_by": "\u00b2"}).status_code == 400
    assert api_client.get(url, {"created_by": "\u2460"}).status_code == 400


@pytest.mark.django_db
@pytest.mark.parametrize("parameter", ["search", "workflow_name"])
def test_null_characters_are_refused(api_client, user_staff, analyses, parameter):
    api_client.force_authenticate(user_staff)
    response = api_client.get(reverse("staff:task-list"), {parameter: "a\x00b"})
    assert response.status_code == 400
    assert parameter in response.data


@pytest.mark.django_db
def test_search(api_client, user_staff, user_alice, analyses):
    api_client.force_authenticate(user_staff)
    url = reverse("staff:task-list")

    # By workflow name
    assert api_client.get(url, {"search": "topobank.testing"}).data["count"] == 4

    # By creator
    assert api_client.get(url, {"search": "Wonderland"}).data["count"] == 8

    # By error message
    response = api_client.get(url, {"search": "went wrong"})
    assert response.data["count"] == 1
    assert response.data["results"][0]["id"] == analyses["failed"].id

    # A quoted phrase, and terms separated by a comma, as DRF's search
    assert api_client.get(url, {"search": '"went wrong"'}).data["count"] == 1
    assert api_client.get(url, {"search": "went,wrong"}).data["count"] == 1
    assert api_client.get(url, {"search": '"wrong went"'}).data["count"] == 0

    # By subject name
    name = analyses["running"].subject_topography.name
    response = api_client.get(url, {"search": name})
    assert ("analysis", analyses["running"].id) in {
        (r["kind"], r["id"]) for r in response.data["results"]
    }

    assert api_client.get(url, {"search": "no-such-thing"}).data["count"] == 0


@pytest.mark.django_db
def test_search_by_task_id(api_client, user_staff, analyses):
    task_id = uuid.uuid4()
    running = analyses["running"]
    running.task_id = task_id
    running.save(update_fields=["task_id"])

    api_client.force_authenticate(user_staff)
    response = api_client.get(reverse("staff:task-list"), {"search": str(task_id)})

    assert response.data["count"] == 1
    assert response.data["results"][0]["id"] == running.id


@pytest.mark.django_db
def test_ordering_and_pagination(api_client, user_staff, analyses):
    api_client.force_authenticate(user_staff)
    url = reverse("staff:task-list")

    # Explicit ordering overrides the running-first default
    response = api_client.get(url, {"ordering": "task_start_time"})
    starts = [
        row["task_start_time"]
        for row in response.data["results"]
        if row["task_start_time"] is not None
    ]
    assert starts == sorted(starts)
    # The queued task has no start time and sorts last, not first
    assert response.data["results"][-1]["task_start_time"] is None

    response = api_client.get(url, {"limit": 2})
    assert len(response.data["results"]) == 2
    assert response.data["count"] == 8
    assert response.data["next"] is not None


@pytest.mark.django_db
def test_summary(api_client, user_staff, analyses):
    api_client.force_authenticate(user_staff)
    response = api_client.get(reverse("staff:task-summary"))

    assert response.data["total"] == 8
    assert response.data["running"] == 1
    assert response.data["pending"] == 1
    # One analysis and the four measurements, whose files were processed
    assert response.data["by_state"][TaskStateModel.SUCCESS] == 5
    assert response.data["failed_last_24h"] == 1
    assert response.data["finished_last_24h"] == 1
    assert response.data["queues"] == ["analysis", "manager"]


@pytest.mark.django_db
def test_summary_ignores_list_filters(api_client, user_staff, analyses):
    """
    The summary is the system-load headline; narrowing the table below it must
    not change the totals above it.
    """
    api_client.force_authenticate(user_staff)
    response = api_client.get(
        reverse("staff:task-summary"), {"state": TaskStateModel.STARTED}
    )
    assert response.data["total"] == 8


#
# The other kinds of tasks
#


@pytest.fixture
def all_kinds(analyses, user_alice):
    """A task of every kind: next to the analyses, a measurement whose file is
    being processed, a dataset download and a download of results."""
    now = timezone.now()
    measurement = _set_state(
        analyses["running"].subject_topography,
        TaskStateModel.STARTED,
        started=now - datetime.timedelta(minutes=2),
    )
    downloads = []
    for model, state in (
        (ZipContainer, TaskStateModel.PENDING),
        (ResultZipContainer, TaskStateModel.FAILURE),
    ):
        downloads.append(_set_state(_download(model, user_alice), state, submitted=now))
    return {
        **analyses,
        "measurement": measurement,
        "dataset-zip": downloads[0],
        "result-download": downloads[1],
    }


def _keys(response):
    assert response.status_code == 200, response.data
    return [(row["kind"], row["id"]) for row in response.data["results"]]


@pytest.mark.django_db
def test_every_busy_slot_has_a_row(api_client, user_staff, all_kinds):
    """The workers run tasks of all kinds; the running ones come first,
    whatever their kind, the latest start first."""
    api_client.force_authenticate(user_staff)
    keys = _keys(api_client.get(reverse("staff:task-list")))
    assert keys[:2] == [
        ("measurement", all_kinds["measurement"].id),
        ("analysis", all_kinds["running"].id),
    ]
    assert {kind for kind, _ in keys} == {
        "analysis",
        "measurement",
        "dataset-zip",
        "result-download",
    }
    # A key is unique within its kind only; the two identify a row
    assert len(set(keys)) == len(keys) == 10


@pytest.mark.django_db
def test_measurement_row(api_client, user_staff, user_alice, all_kinds):
    api_client.force_authenticate(user_staff)
    (row,) = api_client.get(
        reverse("staff:task-list"), {"kind": "measurement", "state": "st"}
    ).data["results"]
    measurement = all_kinds["measurement"]
    assert row["label"] == "Measurement processing"
    assert row["workflow_name"] is None
    assert row["subject"] == {
        "type": "measurement",
        "id": measurement.id,
        "name": measurement.name,
        "surface_id": measurement.surface_id,
        "count": 1,
    }
    assert row["created_by"]["username"] == user_alice.username
    assert row["queue"] == "manager"
    assert row["is_running"] is True
    assert row["duration"] == pytest.approx(120, abs=10)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "kind,queue,state",
    [("dataset-zip", "manager", "pe"), ("result-download", "analysis", "fa")],
)
def test_download_row(api_client, user_staff, user_alice, all_kinds, kind, queue, state):
    api_client.force_authenticate(user_staff)
    (row,) = api_client.get(reverse("staff:task-list"), {"kind": kind}).data["results"]
    assert row["id"] == all_kinds[kind].id
    assert row["task_state"] == state
    assert row["queue"] == queue
    assert "download" in row["label"]
    assert row["subject"] is None
    # The user the container was made for
    assert row["created_by"]["username"] == user_alice.username


@pytest.mark.django_db
def test_queue_filter(api_client, user_staff, all_kinds):
    api_client.force_authenticate(user_staff)
    url = reverse("staff:task-list")

    def kinds(**params):
        return {kind for kind, _ in _keys(api_client.get(url, params))}

    assert kinds(queue="analysis") == {"analysis", "result-download"}
    assert kinds(queue="manager") == {"measurement", "dataset-zip"}
    assert len(kinds(queue=["analysis", "manager"])) == 4
    assert kinds(queue="no-such-queue") == set()
    # Every row is on the queue asked for
    for queue in ("analysis", "manager"):
        rows = api_client.get(url, {"queue": queue}).data["results"]
        assert {row["queue"] for row in rows} == {queue}


@pytest.mark.django_db
def test_queue_filter_follows_the_workflow(api_client, user_staff, analyses, mocker):
    """The queue of an analysis is a property of its workflow, not a column."""
    api_client.force_authenticate(user_staff)
    url = reverse("staff:task-list")
    mocker.patch(
        "topobank_rest_api.staff.queries.workflow_queues",
        return_value={"topobank.testing.test": "special"},
    )
    params = {"kind": "analysis"}
    assert api_client.get(url, {**params, "queue": "special"}).data["count"] == 4
    assert api_client.get(url, {**params, "queue": "analysis"}).data["count"] == 0
    # A workflow that is no longer registered is on the default queue
    WorkflowResult.objects.filter(pk=analyses["failed"].pk).update(
        workflow_name="removed.workflow"
    )
    assert api_client.get(url, {**params, "queue": "special"}).data["count"] == 3
    assert api_client.get(url, {**params, "queue": "analysis"}).data["count"] == 1
    # ... and its row says so, as the filter that found it does
    (row,) = api_client.get(url, {**params, "queue": "analysis"}).data["results"]
    assert row["queue"] == "analysis"


@pytest.mark.django_db
def test_filters_that_a_kind_has_nothing_for(api_client, user_staff, user_alice, all_kinds):
    api_client.force_authenticate(user_staff)
    url = reverse("staff:task-list")
    keys = _keys(api_client.get(url, {"workflow_name": "topobank.testing.test"}))
    assert len(keys) == 4 and {kind for kind, _ in keys} == {"analysis"}
    # No kind is left
    response = api_client.get(url, {"kind": "measurement", "workflow_name": "x"})
    assert _keys(response) == []
    assert response.data["count"] == 0
    # An unknown kind is ignored, as an unknown state is
    assert api_client.get(url, {"kind": "no-such-kind"}).data["count"] == 10


@pytest.mark.django_db
def test_search_measurement_by_task_id(api_client, user_staff, all_kinds):
    task_id = uuid.uuid4()
    Topography.objects.filter(pk=all_kinds["measurement"].pk).update(task_id=task_id)
    api_client.force_authenticate(user_staff)
    response = api_client.get(reverse("staff:task-list"), {"search": str(task_id)})
    assert _keys(response) == [("measurement", all_kinds["measurement"].id)]


@pytest.mark.django_db
@pytest.mark.parametrize("ordering", [None, "label", "-task_start_time", "task_memory"])
def test_pages_do_not_overlap(api_client, user_staff, all_kinds, ordering):
    api_client.force_authenticate(user_staff)
    url = reverse("staff:task-list")
    params = {} if ordering is None else {"ordering": ordering}
    whole = _keys(api_client.get(url, params))
    pages = [
        key
        for offset in range(0, 10, 3)
        for key in _keys(api_client.get(url, {**params, "limit": 3, "offset": offset}))
    ]
    assert pages == whole and len(whole) == 10


@pytest.mark.django_db
def test_number_of_queries_does_not_grow_with_the_page(
    api_client, user_staff, user_alice, all_kinds, django_assert_max_num_queries
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    api_client.force_authenticate(user_staff)
    url = reverse("staff:task-list")
    with CaptureQueriesContext(connection) as few:
        api_client.get(url)
    for _ in range(3):
        for model in (ZipContainer, ResultZipContainer):
            _download(model, user_alice)
        TopographyAnalysisFactory(
            subject_topography=Topography1DFactory(
                surface=all_kinds["surface"], created_by=user_alice
            )
        )
    with django_assert_max_num_queries(len(few)):
        assert api_client.get(url).data["count"] == 22


@pytest.mark.django_db
def test_dataset_upload_is_not_called_a_download(api_client, user_staff, user_alice):
    """A dataset archive is a download being written or an upload being
    imported; both are the same model."""
    api_client.force_authenticate(user_staff)
    download = _download(ZipContainer, user_alice)
    upload = _download(ZipContainer, user_alice)
    upload.create_empty_manifest()

    response = api_client.get(reverse("staff:task-list"), {"kind": "dataset-zip"})
    labels = {r["id"]: r["label"] for r in response.data["results"]}
    assert labels == {
        download.id: "Dataset download (ZIP)",
        upload.id: "Dataset upload (ZIP)",
    }
    # Sorted and searched by the same label
    response = api_client.get(
        reverse("staff:task-list"), {"kind": "dataset-zip", "ordering": "-label"}
    )
    assert [r["id"] for r in response.data["results"]] == [upload.id, download.id]


def test_schema_says_which_fields_of_a_task_can_be_null():
    from typing import get_type_hints

    from topobank_rest_api.staff.serializers import StaffTaskSerializer

    for getter in ("get_name", "get_workflow_name", "get_duration"):
        hints = get_type_hints(getattr(StaffTaskSerializer, getter))
        assert type(None) in getattr(hints["return"], "__args__", ())
