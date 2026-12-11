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
    # Results read once have their metadata in the database (see
    # `WorkflowResult.result_metadata`); read them all now, so that only the
    # card's own queries are counted.
    for result in WorkflowResult.objects.all():
        result.result_metadata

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
