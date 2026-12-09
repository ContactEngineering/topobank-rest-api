"""Listing analyses only shows results the user may see (#15)."""

import pytest
from django.urls import reverse
from rest_framework import status
from topobank.analysis.models import WorkflowResult
from topobank.testing.factories import AnalysisFactory, Topography1DFactory


@pytest.fixture
def results_of_alice_and_bob(user_alice, user_bob, test_workflow):
    def result_of(user, **kwargs):
        topography = Topography1DFactory(created_by=user)
        result = AnalysisFactory(
            subject_topography=topography,
            workflow_name=test_workflow.name,
            created_by=user,
            **kwargs,
        )
        result.permissions.grant_for_user(user, "view")
        return result

    return result_of(user_alice), result_of(user_bob)


def _ids(results):
    return {r["id"] for r in results}


@pytest.mark.django_db
def test_result_list_hides_results_of_others(
    api_client, user_bob, results_of_alice_and_bob, handle_usage_statistics
):
    alice_result, bob_result = results_of_alice_and_bob

    api_client.force_login(user_bob)
    response = api_client.get(reverse("analysis:result-v2-list"))

    assert response.status_code == status.HTTP_200_OK
    ids = _ids(response.data["results"])
    assert bob_result.id in ids
    assert alice_result.id not in ids


@pytest.mark.django_db
def test_result_list_shows_shared_results(
    api_client, user_bob, results_of_alice_and_bob, handle_usage_statistics
):
    alice_result, bob_result = results_of_alice_and_bob
    alice_result.permissions.grant_for_user(user_bob, "view")

    api_client.force_login(user_bob)
    response = api_client.get(reverse("analysis:result-v2-list"))

    assert response.status_code == status.HTTP_200_OK
    assert {alice_result.id, bob_result.id} <= _ids(response.data["results"])


@pytest.mark.django_db
def test_result_list_requires_authentication(
    api_client, results_of_alice_and_bob, handle_usage_statistics
):
    response = api_client.get(reverse("analysis:result-v2-list"))

    assert response.status_code in (
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
    )


@pytest.mark.django_db
def test_named_result_list_hides_results_of_others(
    api_client, user_bob, results_of_alice_and_bob, handle_usage_statistics
):
    alice_result, bob_result = results_of_alice_and_bob
    for result in (alice_result, bob_result):
        WorkflowResult.objects.filter(pk=result.pk).update(name=f"named {result.pk}")

    api_client.force_login(user_bob)
    response = api_client.get(reverse("analysis:named-result-list"))

    assert response.status_code == status.HTTP_200_OK
    ids = _ids(response.data)
    assert bob_result.id in ids
    assert alice_result.id not in ids


@pytest.mark.django_db
def test_pending_list_hides_results_of_others(
    api_client, user_bob, results_of_alice_and_bob, handle_usage_statistics
):
    alice_result, _ = results_of_alice_and_bob
    WorkflowResult.objects.filter(pk=alice_result.pk).update(
        task_state=WorkflowResult.PENDING
    )

    api_client.force_login(user_bob)
    response = api_client.get(reverse("analysis:pending"))

    assert response.status_code == status.HTTP_200_OK
    assert alice_result.id not in _ids(response.data)
