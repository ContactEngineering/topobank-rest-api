"""
What a request to the v1 result list and the analysis cards may cost.

These are GET requests that start analyses, open to users who are not signed
in. The request names the subjects, so it decides how much there is to look
up, serialize and compute. These tests pin the bounds on that: subjects are
required and counted, a request starts a limited number of analyses, and only
a signed-in user chooses the parameters of an analysis.
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from topobank.analysis.models import WorkflowResult
from topobank.authorization import get_anonymous_user
from topobank.manager.utils import dict_to_base64, subjects_to_base64
from topobank.testing.factories import SurfaceFactory, Topography1DFactory

from topobank_rest_api.analysis.v1.controller import AnalysisController


def _list_url(workflow, query):
    return f"{reverse('analysis:result-list')}?workflow={workflow.name}{query}"


def _card_url(workflow, query):
    card = reverse("analysis:card-series", kwargs=dict(workflow=workflow.name))
    # The first parameter of the card is the first of the query
    return f"{card}?{query[1:]}" if query else card


def _subjects(subjects):
    return f"&subjects={subjects_to_base64(subjects)}"


@pytest.fixture
def dataset(user_alice):
    """A dataset of Alice with four measurements."""
    surface = SurfaceFactory(created_by=user_alice)
    for _ in range(4):
        Topography1DFactory(surface=surface)
    return surface


@pytest.fixture
def public_dataset(dataset):
    """A dataset that users who are not signed in may view."""
    dataset.grant_permission(get_anonymous_user(), "view")
    return dataset


#
# Subjects are required, well-formed and counted
#


@pytest.mark.django_db
@pytest.mark.parametrize("url", [_list_url, _card_url])
@pytest.mark.parametrize(
    "query",
    [
        "",  # no subjects
        f"&subjects={dict_to_base64(dict(surface=[]))}",  # none, in so many words
        f"&kwargs={dict_to_base64(dict(a=2))}",  # every result with these kwargs
        "&subjects=not-base64",
        f"&subjects={dict_to_base64([1, 2])}",  # not a dictionary
        f"&subjects={dict_to_base64(dict(surface=1))}",  # not a list
        "&surface=abc",  # not an id
        "&unknown=1",
    ],
)
def test_request_without_usable_subjects_is_refused(
    api_client, user_alice, dataset, test_workflow, url, query,
    handle_usage_statistics
):
    api_client.force_login(user_alice)
    response = api_client.get(url(test_workflow, query))
    assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
    assert WorkflowResult.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("url", [_list_url, _card_url])
def test_too_many_subjects_are_refused(
    api_client, user_alice, dataset, test_workflow, url, monkeypatch,
    handle_usage_statistics
):
    api_client.force_login(user_alice)
    measurements = list(dataset.topography_set.all())

    # Three measurements are fine
    monkeypatch.setattr(AnalysisController, "max_nb_subjects", 3)
    response = api_client.get(url(test_workflow, _subjects(measurements[:3])))
    assert response.status_code == status.HTTP_200_OK, response.content
    assert WorkflowResult.objects.count() == 3

    # Four are not
    response = api_client.get(url(test_workflow, _subjects(measurements)))
    assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
    assert b"Too many subjects" in response.content

    # Nor is one dataset, which stands for itself and its four measurements
    response = api_client.get(url(test_workflow, _subjects([dataset])))
    assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
    assert WorkflowResult.objects.count() == 3


@pytest.mark.django_db
def test_subjects_of_others_are_dropped(
    api_client, user_bob, dataset, test_workflow, handle_usage_statistics
):
    api_client.force_login(user_bob)
    response = api_client.get(_list_url(test_workflow, _subjects([dataset])))
    assert response.status_code == status.HTTP_200_OK, response.content
    assert response.data["analyses"] == []
    assert WorkflowResult.objects.count() == 0


@pytest.mark.django_db
def test_looking_up_subjects_does_not_cost_a_query_each(
    user_alice, dataset, test_workflow
):
    """Authorizing subjects and adding the measurements of datasets takes the
    same number of queries, however many subjects there are."""
    other = SurfaceFactory(created_by=user_alice)
    Topography1DFactory(surface=other)

    def nb_queries(subjects):
        with CaptureQueriesContext(connection) as context:
            controller = AnalysisController(
                user_alice, subjects=subjects, workflow_name=test_workflow.name
            )
            nb_subjects = len(controller.subjects)
        return len(context.captured_queries), nb_subjects

    nb_queries(dict(surface=[other.id]))  # warm-up: content types
    few, nb_few = nb_queries(dict(surface=[other.id]))
    many, nb_many = nb_queries(dict(surface=[other.id, dataset.id]))
    assert (nb_few, nb_many) == (2, 7)
    assert many == few


#
# A request starts a limited number of analyses
#


@pytest.mark.django_db
@pytest.mark.parametrize("url", [_list_url, _card_url])
def test_request_starts_limited_number_of_analyses(
    api_client, user_alice, dataset, test_workflow, url, monkeypatch,
    handle_usage_statistics
):
    monkeypatch.setattr(AnalysisController, "max_nb_triggered", 2)
    api_client.force_login(user_alice)

    # The dataset and its four measurements: five analyses, two per request
    for nb_results in (2, 4, 5, 5):
        response = api_client.get(url(test_workflow, _subjects([dataset])))
        assert response.status_code == status.HTTP_200_OK, response.content
        assert WorkflowResult.objects.count() == nb_results
        assert len(response.data["analyses"]) == nb_results


#
# Only a signed-in user chooses the parameters of an analysis
#


@pytest.mark.django_db
@pytest.mark.parametrize("url", [_list_url, _card_url])
def test_anonymous_request_starts_analyses_with_default_parameters(
    api_client, public_dataset, test_workflow, url, handle_usage_statistics
):
    defaults = test_workflow.clean_kwargs(None)

    response = api_client.get(url(test_workflow, _subjects([public_dataset])))
    assert response.status_code == status.HTTP_200_OK, response.content
    assert WorkflowResult.objects.count() == 5
    assert all(r.kwargs == defaults for r in WorkflowResult.objects.all())

    # The cards send the parameters of the results they got back with every
    # refresh; naming the defaults is not choosing parameters
    response = api_client.get(
        url(
            test_workflow,
            _subjects([public_dataset]) + f"&kwargs={dict_to_base64(defaults)}",
        )
    )
    assert response.status_code == status.HTTP_200_OK, response.content
    assert len(response.data["analyses"]) == 5
    assert WorkflowResult.objects.count() == 5


@pytest.mark.django_db
@pytest.mark.parametrize("url", [_list_url, _card_url])
def test_anonymous_request_cannot_choose_parameters(
    api_client, user_alice, public_dataset, test_workflow, url,
    handle_usage_statistics
):
    query = _subjects([public_dataset]) + f"&kwargs={dict_to_base64(dict(a=2))}"

    # Not signed in: the request is answered, but starts nothing
    response = api_client.get(url(test_workflow, query))
    assert response.status_code == status.HTTP_200_OK, response.content
    assert response.data["analyses"] == []
    assert WorkflowResult.objects.count() == 0

    # Signed in, the same request starts the analyses
    api_client.force_login(user_alice)
    response = api_client.get(url(test_workflow, query))
    assert response.status_code == status.HTTP_200_OK, response.content
    assert WorkflowResult.objects.count() == 5
    assert all(r.kwargs["a"] == 2 for r in WorkflowResult.objects.all())
    assert all(r.created_by == user_alice for r in WorkflowResult.objects.all())
