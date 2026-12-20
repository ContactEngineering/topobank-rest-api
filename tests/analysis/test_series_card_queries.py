"""
The series card fetches what it shows in a fixed number of queries.

A card shows a result for every measurement of a dataset, and datasets with
hundreds of measurements exist. Lookups made once per result, or once per data
series, turn into hundreds of queries there.
"""

import uuid

import pytest
from django.core.cache import caches
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from topobank.analysis.models import WorkflowResult
from topobank.files import cache as file_cache_module
from topobank.files.models import Manifest
from topobank.manager.utils import subjects_to_base64
from topobank.testing.factories import (
    SurfaceAnalysisFactory,
    SurfaceFactory,
    Topography1DFactory,
    TopographyAnalysisFactory,
    UserFactory,
)


def _card(api_client, workflow, nb_topographies):
    user = UserFactory()
    surface = SurfaceFactory(created_by=user)
    for _ in range(nb_topographies):
        topography = Topography1DFactory(surface=surface)
        TopographyAnalysisFactory(
            user=user,
            subject_topography=topography,
            workflow_name=workflow.name,
            task_state=WorkflowResult.SUCCESS,
        )
    SurfaceAnalysisFactory(
        user=user,
        subject_surface=surface,
        workflow_name=workflow.name,
        task_state=WorkflowResult.SUCCESS,
    )
    # Results read once are in the database (see `WorkflowResult.result`);
    # read them all now, so that only the card's own queries are counted.
    for result in WorkflowResult.objects.all():
        result.result

    api_client.force_login(user)
    url = (
        reverse("analysis:card-series", kwargs=dict(workflow=workflow.name))
        + "?subjects="
        + subjects_to_base64([surface])
    )
    # The first request also does what is done once per process or user, like
    # creating the anonymous user and filling the content type cache
    api_client.get(url)
    with CaptureQueriesContext(connection) as queries:
        response = api_client.get(url)
    assert response.status_code == 200, response.content
    return response.data, len(queries)


@pytest.mark.django_db
def test_series_card_queries_do_not_grow_with_results(
    api_client, test_workflow, handle_usage_statistics
):
    data, nb_queries_small = _card(api_client, test_workflow, 2)
    data_sources = data["plotConfiguration"]["dataSources"]
    # Two series for each measurement; the average of the test workflow has none
    assert len(data_sources) == 2 * 2
    assert all(source["url"] for source in data_sources)
    assert all(source["subjectNameHasParent"] for source in data_sources)

    data, nb_queries_large = _card(api_client, test_workflow, 6)
    assert len(data["plotConfiguration"]["dataSources"]) == 2 * 6

    assert nb_queries_large == nb_queries_small


@pytest.fixture
def file_cache(settings):
    """An empty cache of its own as TopoBank's file cache."""
    settings.CACHES = {
        **settings.CACHES,
        "files": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": f"files-{uuid.uuid4()}",
        },
    }
    settings.TOPOBANK_FILE_CACHE = "files"
    caches["files"].clear()
    return caches["files"]


@pytest.fixture
def storage_reads(mocker):
    """The names of the files the file cache reads from storage."""
    names = []
    read = file_cache_module._read_from_storage

    def counting(name):
        names.append(name)
        return read(name)

    mocker.patch.object(file_cache_module, "_read_from_storage", counting)
    return names


@pytest.mark.django_db
def test_series_card_sends_the_data_of_its_series(
    api_client, test_workflow, handle_usage_statistics, file_cache, storage_reads
):
    data, nb_queries_small = _card(api_client, test_workflow, 2)
    data_sources = data["plotConfiguration"]["dataSources"]
    assert len(data_sources) == 2 * 2
    for source in data_sources:
        assert source["url"]  # still sent, for clients that do not know `data`
        assert set(source["data"]) >= {"x", "y"}
    # The first request read each series from storage, the second from the cache
    nb_series = Manifest.objects.filter(filename__startswith="series-").count()
    assert len(storage_reads) == len(set(storage_reads)) == nb_series

    # ...in as many queries, whatever the number of results
    data, nb_queries_large = _card(api_client, test_workflow, 6)
    assert all(source["data"] for source in data["plotConfiguration"]["dataSources"])
    assert nb_queries_large == nb_queries_small


@pytest.mark.django_db
def test_series_card_leaves_large_series_to_the_client(
    api_client, test_workflow, handle_usage_statistics, file_cache, settings
):
    """A series too large for the file cache is not read: the client fetches
    its url."""
    settings.TOPOBANK_FILE_CACHE_MAX_BYTES = 1
    data, _ = _card(api_client, test_workflow, 2)
    for source in data["plotConfiguration"]["dataSources"]:
        assert source["url"]
        assert source["data"] is None


@pytest.mark.django_db
def test_series_card_finds_series_by_their_file(
    api_client, test_workflow, handle_usage_statistics
):
    """The entry of a series names its file (`file`); the file need not be
    called after the position of the series."""
    user = UserFactory()
    surface = SurfaceFactory(created_by=user)
    topography = Topography1DFactory(surface=surface)
    analysis = TopographyAnalysisFactory(
        user=user,
        subject_topography=topography,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.SUCCESS,
    )
    analysis.folder.save_json(
        "renamed.json", {"name": "Renamed", "x": [1, 2], "y": [3, 4]}
    )
    WorkflowResult.objects.filter(pk=analysis.pk).update(
        result_data={
            "name": "Test",
            "xunit": "m",
            "yunit": "m",
            "xlabel": "x",
            "ylabel": "y",
            "series": [{"file": "renamed.json", "name": "Renamed", "nbDataPoints": 2}],
        }
    )

    api_client.force_login(user)
    response = api_client.get(
        reverse("analysis:card-series", kwargs=dict(workflow=test_workflow.name))
        + "?subjects="
        + subjects_to_base64([topography])
    )

    assert response.status_code == 200, response.content
    (source,) = response.data["plotConfiguration"]["dataSources"]
    assert source["seriesName"] == "Renamed"
    assert source["data"] == {"name": "Renamed", "x": [1, 2], "y": [3, 4]}
