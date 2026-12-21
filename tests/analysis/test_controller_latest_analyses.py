import datetime

import pytest
from django.contrib.contenttypes.models import ContentType
from topobank.analysis.models import WorkflowResult
from topobank.manager.models import Topography
from topobank.testing.factories import TopographyAnalysisFactory

from topobank_rest_api.analysis.v1.controller import AnalysisController


@pytest.mark.django_db
def test_latest_analyses(two_topos, test_workflow):
    topo1 = Topography.objects.get(name="Example 3 - ZSensor")
    topo2 = Topography.objects.get(name="Example 4 - Default")

    user = topo1.created_by

    # delete all prior analyses for these two topographies in order to have a clean state
    WorkflowResult.objects.filter(
        subject_topography__in=[topo1, topo2]
    ).delete()

    #
    # Topography 1
    #
    TopographyAnalysisFactory.create(
        user=user,
        subject_topography=topo1,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.SUCCESS,
        kwargs=test_workflow.get_default_kwargs(),
        task_start_time=datetime.datetime(2018, 1, 1, 12),
        task_end_time=datetime.datetime(2018, 1, 1, 13, 1, 1),
    )

    # save a second only, which has a later start time
    TopographyAnalysisFactory.create(
        user=user,
        subject_topography=topo1,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.SUCCESS,
        kwargs=test_workflow.get_default_kwargs(),
        task_start_time=datetime.datetime(2018, 1, 2, 12),
        task_end_time=datetime.datetime(2018, 1, 2, 13, 1, 1),
    )

    #
    # Topography 2
    #
    TopographyAnalysisFactory.create(
        user=user,
        subject_topography=topo2,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.SUCCESS,
        kwargs=test_workflow.get_default_kwargs(),
        task_start_time=datetime.datetime(2018, 1, 3, 12),
        task_end_time=datetime.datetime(2018, 1, 3, 13, 1, 1),
    )

    # save a second one, which has the latest start time
    TopographyAnalysisFactory.create(
        user=user,
        subject_topography=topo2,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.SUCCESS,
        kwargs=test_workflow.get_default_kwargs(),
        task_start_time=datetime.datetime(2018, 1, 5, 12),
        task_end_time=datetime.datetime(2018, 1, 5, 13, 1, 1),
    )

    # save a third one, which has a later start time than the first
    TopographyAnalysisFactory.create(
        user=user,
        subject_topography=topo2,
        workflow_name=test_workflow.name,
        task_state=WorkflowResult.SUCCESS,
        kwargs=test_workflow.get_default_kwargs(),
        task_start_time=datetime.datetime(2018, 1, 4, 12),
        task_end_time=datetime.datetime(2018, 1, 4, 13, 1, 1),
    )

    ContentType.objects.get_for_model(Topography)
    analyses = AnalysisController(
        user, subjects=[topo1, topo2], workflow=test_workflow
    )

    assert len(analyses) == 2  # one analysis per function and topography

    # both topographies should be in there

    (at1,) = AnalysisController(
        user, subjects=[topo1], workflow=test_workflow
    ).get()
    (at2,) = AnalysisController(
        user, subjects=[topo2], workflow=test_workflow
    ).get()

    from zoneinfo import ZoneInfo

    from django.conf import settings

    tz = ZoneInfo(settings.TIME_ZONE)

    assert at1.task_start_time == datetime.datetime(2018, 1, 2, 12, tzinfo=tz)
    assert at2.task_start_time == datetime.datetime(2018, 1, 5, 12, tzinfo=tz)
