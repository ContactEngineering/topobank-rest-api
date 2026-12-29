"""
The controller treats results computed before a measurement changed as missing,
and recomputes them with the parameters chosen for them (#1265 and the review
of #1428 in topobank).

Changing e.g. the instrument parameters of a measurement increments its data
version and its dataset's, which outdates every related WorkflowResult: they
were computed for another version (topobank#1469). The controller then counts
the subject as missing and recomputes it with the parameters of the outdated
result, not with the defaults of the workflow.
"""

import pytest
from django.db.models import F
from django.utils import timezone
from topobank.analysis.models import WorkflowResult
from topobank.manager.models import Surface, Topography
from topobank.testing.factories import SurfaceFactory, Topography2DFactory

from topobank_rest_api.analysis.v1.controller import AnalysisController


def _measurement_changed(topography):
    """What an edit of the measurement, or a run that finds its data changed,
    does: a new data version of the measurement and of its dataset."""
    Topography.objects.filter(pk=topography.pk).update(
        data_version=F("data_version") + 1, data_changed_at=timezone.now()
    )
    Surface.bump_data_version(topography.surface_id)


def _current(**kwargs):
    return WorkflowResult.objects.filter(WorkflowResult.current_q(), **kwargs)


@pytest.fixture
def topography(user_alice):
    return Topography2DFactory(surface=SurfaceFactory(created_by=user_alice))


@pytest.fixture
def successful_result(test_workflow, user_alice, topography):
    wr = WorkflowResult.objects.create(
        workflow_name=test_workflow.name,
        subject_topography=topography,
        kwargs=test_workflow.clean_kwargs(None),
        created_by=user_alice,
        task_state=WorkflowResult.SUCCESS,
        task_start_time=timezone.now(),
    )
    wr.permissions.grant_for_user(user_alice, "edit")
    return wr


@pytest.mark.django_db
def test_controller_treats_deprecated_result_as_missing(
    test_workflow, user_alice, topography, successful_result
):
    controller = AnalysisController(
        user_alice, subjects=[topography], workflow=test_workflow
    )
    assert [a.pk for a in controller.get()] == [successful_result.pk]
    assert controller.subjects_without_analysis_results == []

    _measurement_changed(topography)

    controller = AnalysisController(
        user_alice, subjects=[topography], workflow=test_workflow
    )
    assert list(controller.get()) == []
    assert controller.subjects_without_analysis_results == [topography]


@pytest.mark.django_db
def test_invalidated_result_is_recomputed_with_its_parameters(
    test_workflow, user_alice, topography
):
    """Recomputing after invalidation keeps the parameters the user chose."""
    chosen = {"a": 7, "b": "bar"}
    assert chosen != test_workflow.clean_kwargs(None)
    result = WorkflowResult.objects.create(
        workflow_name=test_workflow.name,
        subject_topography=topography,
        kwargs=chosen,
        created_by=user_alice,
        task_state=WorkflowResult.SUCCESS,
        task_start_time=timezone.now(),
    )
    result.permissions.grant_for_user(user_alice, "edit")
    _measurement_changed(topography)

    controller = AnalysisController(
        user_alice, subjects=[topography], workflow=test_workflow
    )
    assert controller.unique_kwargs == chosen
    controller.trigger_missing_analyses()

    recomputed = _current(subject_topography=topography).get()
    assert recomputed.kwargs == chosen


@pytest.mark.django_db
def test_invalidated_results_keep_parameters_that_differ_between_subjects(
    test_workflow, user_alice
):
    """Each invalidated subject is recomputed with its own parameters, even if
    the selected subjects disagree on them."""
    surface = SurfaceFactory(created_by=user_alice)
    topo1 = Topography2DFactory(surface=surface, name="topo1")
    topo2 = Topography2DFactory(surface=surface, name="topo2")
    chosen = {topo1: {"a": 7, "b": "bar"}, topo2: {"a": 9, "b": "bar"}}
    for topography, kwargs in chosen.items():
        result = WorkflowResult.objects.create(
            workflow_name=test_workflow.name,
            subject_topography=topography,
            kwargs=kwargs,
            created_by=user_alice,
            task_state=WorkflowResult.SUCCESS,
            task_start_time=timezone.now(),
        )
        result.permissions.grant_for_user(user_alice, "edit")
    _measurement_changed(topo1)

    controller = AnalysisController(
        user_alice, subjects=[topo1, topo2], workflow=test_workflow
    )
    assert controller.subjects_without_analysis_results == [topo1]
    assert controller.unique_kwargs == {"b": "bar"}
    controller.trigger_missing_analyses()

    recomputed = _current(subject_topography=topo1).get()
    assert recomputed.kwargs == chosen[topo1]


@pytest.mark.django_db
def test_controller_kwargs_override_parameters_of_invalidated_result(
    test_workflow, user_alice, topography
):
    """Explicitly requested parameters win over those of the invalidated
    result."""
    result = WorkflowResult.objects.create(
        workflow_name=test_workflow.name,
        subject_topography=topography,
        kwargs={"a": 7, "b": "bar"},
        created_by=user_alice,
        task_state=WorkflowResult.SUCCESS,
        task_start_time=timezone.now(),
    )
    result.permissions.grant_for_user(user_alice, "edit")
    _measurement_changed(topography)

    requested = {"a": 3, "b": "bar"}
    controller = AnalysisController(
        user_alice, subjects=[topography], workflow=test_workflow, kwargs=requested
    )
    controller.trigger_missing_analyses()

    recomputed = _current(subject_topography=topography).get()
    assert recomputed.kwargs == requested


def _result(workflow, user, topography, kwargs, submitted, started, state):
    result = WorkflowResult.objects.create(
        workflow_name=workflow.name,
        subject_topography=topography,
        kwargs=kwargs,
        created_by=user,
        task_state=state,
        task_submission_time=submitted,
        task_start_time=started,
    )
    result.permissions.grant_for_user(user, "edit")
    return result


@pytest.mark.django_db
def test_parameters_come_from_newest_submission_not_from_never_run_result(
    test_workflow, user_alice, topography
):
    """An older result that never started (no start time, which PostgreSQL
    sorts first in descending order) must not override the parameters of a
    newer result."""
    earlier = timezone.now() - timezone.timedelta(hours=1)
    later = timezone.now()
    old = _result(
        test_workflow, user_alice, topography, {"a": 5, "b": "bar"},
        submitted=earlier, started=None, state=WorkflowResult.NOTRUN,
    )
    # Computed for a version of the data before the current one
    WorkflowResult.objects.filter(pk=old.pk).update(subject_data_version=0)
    _result(
        test_workflow, user_alice, topography, {"a": 7, "b": "bar"},
        submitted=later, started=later, state=WorkflowResult.SUCCESS,
    )

    controller = AnalysisController(
        user_alice, subjects=[topography], workflow=test_workflow
    )
    assert controller.unique_kwargs == {"a": 7, "b": "bar"}


@pytest.mark.django_db
def test_invalidated_subject_is_recomputed_with_newest_parameters(
    test_workflow, user_alice, topography
):
    """Of several invalidated results, the one submitted last provides the
    parameters for the recomputation, even if an older one never started."""
    earlier = timezone.now() - timezone.timedelta(hours=1)
    later = timezone.now()
    _result(
        test_workflow, user_alice, topography, {"a": 5, "b": "bar"},
        submitted=earlier, started=None, state=WorkflowResult.NOTRUN,
    )
    _result(
        test_workflow, user_alice, topography, {"a": 7, "b": "bar"},
        submitted=later, started=later, state=WorkflowResult.SUCCESS,
    )
    _measurement_changed(topography)

    controller = AnalysisController(
        user_alice, subjects=[topography], workflow=test_workflow
    )
    controller.trigger_missing_analyses()

    recomputed = _current(subject_topography=topography).get()
    assert recomputed.kwargs == {"a": 7, "b": "bar"}
