"""The analysis cards name the papers behind the DOIs that their analyses
record, so that the bibliography can cite them in full."""

import pytest
from django.urls import reverse
from topobank.analysis.models import WorkflowResult
from topobank.manager.utils import subjects_to_base64
from topobank.testing.factories import (
    SurfaceFactory,
    Topography1DFactory,
    TopographyAnalysisFactory,
    UserFactory,
)

JACOBS_2017 = "10.1088/2051-672X/aa51f8"


@pytest.mark.django_db
def test_card_cites_the_papers_of_its_analyses(
    api_client, test_workflow, handle_usage_statistics
):
    user = UserFactory()
    surface = SurfaceFactory(created_by=user)
    topography = Topography1DFactory(surface=surface)
    TopographyAnalysisFactory(
        user=user,
        subject_topography=topography,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.SUCCESS,
        dois=[JACOBS_2017, "10.1000/xyz"],
    )

    api_client.force_login(user)
    response = api_client.get(
        reverse("analysis:card-series", kwargs=dict(workflow=test_workflow.name))
        + "?subjects="
        + subjects_to_base64([surface])
    )
    assert response.status_code == 200, response.content

    references = {reference["doi"]: reference for reference in response.data["references"]}
    assert set(references) == set(response.data["dois"]) == {JACOBS_2017, "10.1000/xyz"}
    assert references[JACOBS_2017]["url"] == f"https://doi.org/{JACOBS_2017}"
    # The citation comes in segments, the journal in italics and the volume in bold
    assert references[JACOBS_2017]["citation"] == [
        {"text": "T. D. B. Jacobs, T. Junge, L. Pastewka, ", "style": None},
        {"text": "Surf. Topogr.: Metrol. Prop.", "style": "italic"},
        {"text": " ", "style": None},
        {"text": "5", "style": "bold"},
        {"text": ", 013001 (2017)", "style": None},
    ]
    # A work that is not known is cited by its link only
    assert references["10.1000/xyz"]["url"] == "https://doi.org/10.1000/xyz"
    assert references["10.1000/xyz"]["citation"] is None
