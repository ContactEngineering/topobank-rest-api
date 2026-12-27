"""
The API decides whether a user may submit a workflow for a subject.

topobank core does not check permissions when a workflow is submitted: the
caller has to authorize the user for the subject first. These tests pin that
every API path that submits workflows refuses subjects the user may not view,
and that nothing is submitted in that case.
"""

import pytest
from django.urls import reverse
from rest_framework import status
from topobank.analysis.models import WorkflowResult
from topobank.manager.utils import subjects_to_base64
from topobank.testing.factories import (
    SurfaceFactory,
    Topography1DFactory,
    TopographyAnalysisFactory,
)

from topobank_rest_api.analysis.v1.controller import AnalysisController


@pytest.fixture
def alices_topography(user_alice):
    surface = SurfaceFactory(created_by=user_alice)
    return Topography1DFactory(surface=surface)


def _v1_list_url(workflow, subjects):
    return (
        f"{reverse('analysis:result-list')}?workflow={workflow.name}"
        f"&subjects={subjects_to_base64(subjects)}"
    )


def _v1_card_url(workflow, subjects):
    return (
        reverse("analysis:card-series", kwargs=dict(workflow=workflow.name))
        + "?subjects="
        + subjects_to_base64(subjects)
    )


#
# v1: GET on the result list and the series card submit missing analyses
#


@pytest.mark.django_db
@pytest.mark.parametrize("url", [_v1_list_url, _v1_card_url])
def test_v1_submits_for_subject_the_user_may_view(
    api_client, user_alice, alices_topography, test_workflow, url,
    handle_usage_statistics
):
    # Control for the tests below: the request does submit for a subject the
    # user may view
    api_client.force_login(user_alice)
    response = api_client.get(url(test_workflow, [alices_topography]))
    assert response.status_code == status.HTTP_200_OK, response.content
    assert WorkflowResult.objects.filter(
        subject_topography=alices_topography, created_by=user_alice
    ).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("url", [_v1_list_url, _v1_card_url])
def test_v1_submits_for_subject_shared_for_viewing(
    api_client, user_alice, user_bob, alices_topography, test_workflow, url,
    handle_usage_statistics
):
    alices_topography.surface.grant_permission(user_bob, "view")
    api_client.force_login(user_bob)
    response = api_client.get(url(test_workflow, [alices_topography]))
    assert response.status_code == status.HTTP_200_OK, response.content
    assert WorkflowResult.objects.filter(
        subject_topography=alices_topography, created_by=user_bob
    ).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("url", [_v1_list_url, _v1_card_url])
@pytest.mark.parametrize("subject", ["topography", "surface"])
def test_v1_does_not_submit_for_subject_the_user_may_not_view(
    api_client, user_bob, alices_topography, test_workflow, url, subject,
    handle_usage_statistics
):
    subjects = (
        [alices_topography]
        if subject == "topography"
        else [alices_topography.surface]
    )
    api_client.force_login(user_bob)
    response = api_client.get(url(test_workflow, subjects))
    # v1 silently leaves out subjects the user may not view
    assert response.status_code == status.HTTP_200_OK, response.content
    assert response.data["analyses"] == []
    assert not WorkflowResult.objects.exists()


@pytest.mark.django_db
def test_v1_list_by_subject_id_does_not_submit_for_subject_the_user_may_not_view(
    api_client, user_bob, alices_topography, test_workflow, handle_usage_statistics
):
    api_client.force_login(user_bob)
    response = api_client.get(
        f"{reverse('analysis:result-list')}?workflow={test_workflow.name}"
        f"&topography={alices_topography.id}"
    )
    assert response.status_code == status.HTTP_200_OK, response.content
    assert response.data["analyses"] == []
    assert not WorkflowResult.objects.exists()


@pytest.mark.django_db
def test_v1_renew_result_of_other_user(
    api_client, user_alice, user_bob, alices_topography, test_workflow,
    django_capture_on_commit_callbacks, handle_usage_statistics
):
    analysis = TopographyAnalysisFactory(
        user=user_alice,
        subject_topography=alices_topography,
        workflow_name=test_workflow.name,
    )
    api_client.force_login(user_bob)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        response = api_client.put(
            reverse("analysis:result-detail", kwargs=dict(pk=analysis.id))
        )
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert callbacks == []
    analysis.refresh_from_db()
    assert analysis.task_state == WorkflowResult.SUCCESS


#
# v2: creating a result and running it
#


@pytest.mark.django_db
@pytest.mark.parametrize("subject", ["topography", "surface"])
def test_v2_create_for_subject_the_user_may_not_view(
    api_client, user_bob, alices_topography, test_workflow, subject,
    handle_usage_statistics
):
    subject_id = (
        alices_topography.id
        if subject == "topography"
        else alices_topography.surface.id
    )
    api_client.force_login(user_bob)
    response = api_client.post(
        reverse("analysis:result-v2-list"),
        {
            "function": test_workflow.name,
            "subject": subject_id,
            "subject_type": subject,
        },
        format="json",
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not WorkflowResult.objects.exists()


@pytest.mark.django_db
def test_v2_run_result_of_other_user(
    api_client, user_alice, user_bob, alices_topography, test_workflow,
    django_capture_on_commit_callbacks, handle_usage_statistics
):
    analysis = TopographyAnalysisFactory(
        user=user_alice,
        subject_topography=alices_topography,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.NOTRUN,
    )
    api_client.force_login(user_bob)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        response = api_client.post(
            reverse("analysis:result-v2-run", kwargs=dict(pk=analysis.id))
        )
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert callbacks == []
    analysis.refresh_from_db()
    assert analysis.task_state == WorkflowResult.NOTRUN


@pytest.mark.django_db
def test_v2_run_result_shared_for_viewing(
    api_client, user_alice, user_bob, alices_topography, test_workflow,
    django_capture_on_commit_callbacks, handle_usage_statistics
):
    analysis = TopographyAnalysisFactory(
        user=user_alice,
        subject_topography=alices_topography,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.NOTRUN,
    )
    analysis.permissions.grant_for_user(user_bob, "view")
    api_client.force_login(user_bob)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        response = api_client.post(
            reverse("analysis:result-v2-run", kwargs=dict(pk=analysis.id))
        )
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert callbacks == []
    analysis.refresh_from_db()
    assert analysis.task_state == WorkflowResult.NOTRUN


@pytest.mark.django_db
@pytest.mark.parametrize("subject", ["topography", "surface"])
def test_controller_does_not_submit_for_subject_the_user_may_not_view(
    user_bob, alices_topography, test_workflow, subject
):
    subjects = (
        [alices_topography]
        if subject == "topography"
        else [alices_topography.surface]
    )
    controller = AnalysisController(user_bob, subjects=subjects, workflow=test_workflow)
    controller.trigger_missing_analyses()
    assert len(controller) == 0
    assert not WorkflowResult.objects.exists()


@pytest.mark.django_db
def test_controller_submits_for_subject_shared_for_viewing(
    user_bob, alices_topography, test_workflow
):
    alices_topography.surface.grant_permission(user_bob, "view")
    controller = AnalysisController(
        user_bob, subjects=[alices_topography], workflow=test_workflow
    )
    controller.trigger_missing_analyses()
    assert len(controller) == 1
    assert WorkflowResult.objects.get().created_by == user_bob
