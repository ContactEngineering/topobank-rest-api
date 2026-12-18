"""
The series card fetches what it shows in a fixed number of queries.

A card shows a result for every measurement of a dataset, and datasets with
hundreds of measurements exist. Lookups made once per result, or once per data
series, turn into hundreds of queries there.
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from topobank.analysis.models import WorkflowResult
from topobank.files.models import Manifest
from topobank.manager.utils import subjects_to_base64
from topobank.testing.factories import (
    SurfaceAnalysisFactory,
    SurfaceFactory,
    Topography1DFactory,
    TopographyAnalysisFactory,
    UserFactory,
)


def _card(api_client, workflow, nb_topographies, cache_series=False):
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
    if cache_series:
        # As if the workflow had asked for a copy of its series files
        for manifest in Manifest.objects.filter(filename__startswith="series-"):
            Manifest.objects.filter(pk=manifest.pk).update(
                cached_content=manifest.read().decode("utf-8")
            )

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


@pytest.mark.django_db
def test_series_card_sends_the_data_of_series_with_a_copy(
    api_client, test_workflow, handle_usage_statistics
):
    data, _ = _card(api_client, test_workflow, 2)
    data_sources = data["plotConfiguration"]["dataSources"]
    # Without a copy in the database, the client fetches the url
    assert all(source["data"] is None for source in data_sources)

    data, nb_queries_small = _card(api_client, test_workflow, 2, cache_series=True)
    data_sources = data["plotConfiguration"]["dataSources"]
    assert len(data_sources) == 2 * 2
    for source in data_sources:
        assert source["url"]  # still sent, for clients that do not know `data`
        assert set(source["data"]) >= {"x", "y"}

    # ...in as many queries, whatever the number of results
    data, nb_queries_large = _card(api_client, test_workflow, 6, cache_series=True)
    assert all(source["data"] for source in data["plotConfiguration"]["dataSources"])
    assert nb_queries_large == nb_queries_small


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
        "renamed.json", {"name": "Renamed", "x": [1, 2], "y": [3, 4]}, cache_in_db=True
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
