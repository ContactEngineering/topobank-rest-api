"""The series card names a dataset's curve after how it summarizes the
measurements (ContactEngineering/topobank#1203)."""

import pytest
from django.urls import reverse
from topobank.analysis.workflows import wrap_series
from topobank.analysis.models import WorkflowResult
from topobank.manager.utils import subjects_to_base64
from topobank.testing.factories import (
    SurfaceAnalysisFactory,
    SurfaceFactory,
    Topography1DFactory,
    TopographyAnalysisFactory,
    UserFactory,
)


def _result(aggregate=None):
    result = {
        "name": "Test",
        "xunit": "m",
        "yunit": "m",
        "xlabel": "x",
        "ylabel": "y",
        "series": wrap_series([dict(name="Series", x=[1.0, 2.0], y=[3.0, 4.0])]),
    }
    if aggregate is not None:
        result["aggregate"] = aggregate
    return result


@pytest.mark.django_db
@pytest.mark.parametrize(
    "aggregate,expected", [(None, "Average"), ("median", "Median")]
)
def test_dataset_curve_is_named_after_its_aggregate(
    api_client, test_workflow, handle_usage_statistics, aggregate, expected
):
    user = UserFactory()
    surface = SurfaceFactory(created_by=user, name="Dataset")
    # A dataset's curve is shown next to those of more than one measurement
    for _ in range(2):
        TopographyAnalysisFactory(
            user=user,
            subject_topography=Topography1DFactory(surface=surface),
            workflow_name=test_workflow.name,
            task_state=WorkflowResult.SUCCESS,
        )
    SurfaceAnalysisFactory(
        user=user,
        subject_surface=surface,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.SUCCESS,
        result=_result(aggregate),
    )
    api_client.force_login(user)

    response = api_client.get(
        reverse("analysis:card-series", kwargs=dict(workflow=test_workflow.name))
        + "?subjects="
        + subjects_to_base64([surface])
    )

    assert response.status_code == 200, response.content
    names = {
        source["subjectName"]
        for source in response.data["plotConfiguration"]["dataSources"]
    }
    assert f"{expected} of »Dataset«" in names
