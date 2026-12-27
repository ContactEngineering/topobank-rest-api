"""Tests for the statistics of a user, which the home page shows."""

import pytest
from django.urls import reverse
from topobank.testing.factories import (
    AnalysisFactory,
    SurfaceAnalysisFactory,
    SurfaceFactory,
    TagAnalysisFactory,
    TagFactory,
    Topography1DFactory,
    TopographyAnalysisFactory,
)

WORKFLOW = "topobank.testing.test"


@pytest.fixture
def datasets(user_alice, user_bob):
    """One dataset of Alice and two of Bob, of which he shares one with her."""
    own = SurfaceFactory(created_by=user_alice)
    shared = SurfaceFactory(created_by=user_bob)
    private = SurfaceFactory(created_by=user_bob)
    shared.grant_permission(user_alice, "view")
    for surface, nb_measurements in ((own, 1), (shared, 2), (private, 3)):
        for _ in range(nb_measurements):
            Topography1DFactory(surface=surface, created_by=surface.created_by)
    return own, shared, private


def counts(api_client, user):
    api_client.force_login(user)
    data = api_client.get(reverse("manager:statistics")).data
    return {key: value for key, value in data.items() if key.endswith("_user")}


def nb_analyses(api_client, user):
    api_client.force_login(user)
    return api_client.get(reverse("analysis:statistics")).data["nb_analyses_of_user"]


@pytest.mark.django_db
def test_own_and_shared_data_are_counted_apart(
    api_client, user_alice, user_bob, datasets
):
    assert counts(api_client, user_alice) == {
        "nb_surfaces_of_user": 1,
        "nb_topographies_of_user": 1,
        "nb_surfaces_shared_with_user": 1,
        "nb_topographies_shared_with_user": 2,
    }
    assert counts(api_client, user_bob) == {
        "nb_surfaces_of_user": 2,
        "nb_topographies_of_user": 5,
        "nb_surfaces_shared_with_user": 0,
        "nb_topographies_shared_with_user": 0,
    }


@pytest.mark.django_db
def test_a_measurement_counts_for_its_dataset(
    api_client, user_alice, user_bob, datasets
):
    own, *_ = datasets
    Topography1DFactory(surface=own, created_by=user_bob)

    assert counts(api_client, user_alice)["nb_topographies_of_user"] == 2
    assert counts(api_client, user_bob)["nb_topographies_of_user"] == 5


@pytest.mark.django_db
def test_deleted_datasets_do_not_count(api_client, user_alice, user_bob, datasets):
    own, shared, _ = datasets
    own.lazy_delete()
    shared.lazy_delete()

    assert set(counts(api_client, user_alice).values()) == {0}


@pytest.mark.django_db
def test_only_analyses_of_own_data_count(
    api_client, user_alice, user_bob, datasets, test_workflow
):
    for surface in datasets:
        SurfaceAnalysisFactory(subject_surface=surface, workflow_name=WORKFLOW)
        for topography in surface.topography_set.all():
            TopographyAnalysisFactory(
                subject_topography=topography, workflow_name=WORKFLOW
            )

    assert nb_analyses(api_client, user_alice) == 1 + 1
    assert nb_analyses(api_client, user_bob) == (1 + 2) + (1 + 3)


@pytest.mark.django_db
def test_an_analysis_of_several_datasets_counts_if_all_are_own(
    api_client, user_alice, user_bob, datasets, test_workflow
):
    own, shared, private = datasets
    for surfaces in ([own, shared], [shared, private]):
        analysis = AnalysisFactory(
            subject_surface=surfaces[0], workflow_name=WORKFLOW
        )
        analysis.subject_surface = None
        analysis.save(update_fields=["subject_surface"])
        analysis.surfaces.set(surfaces)

    assert nb_analyses(api_client, user_alice) == 0
    assert nb_analyses(api_client, user_bob) == 1


@pytest.mark.django_db
def test_analyses_of_tags_do_not_count(
    api_client, user_alice, datasets, test_workflow
):
    own, *_ = datasets
    tag = TagFactory(surfaces=[own])
    tag.authorize_user(user_alice, "view")
    TagAnalysisFactory(subject_tag=tag, workflow_name=WORKFLOW)

    assert nb_analyses(api_client, user_alice) == 0
