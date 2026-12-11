"""The recycle bin (topobank#1024): listing and restoring deleted datasets and
measurements. Only users with full permission, who may delete, see and restore
them."""

import pytest
from django.urls import reverse
from rest_framework import status
from topobank.manager.models import Surface, Topography
from topobank.testing.factories import SurfaceFactory, Topography1DFactory


def _deleted_surface(owner, nb_measurements=2):
    surface = SurfaceFactory(created_by=owner)
    for i in range(nb_measurements):
        Topography1DFactory(surface=surface, name=f"m{i}", created_by=owner)
    surface.lazy_delete(deleted_by=owner)
    return Surface.all_objects.get(pk=surface.pk)


def _deleted_measurement(owner):
    surface = SurfaceFactory(created_by=owner)
    topo = Topography1DFactory(surface=surface, created_by=owner)
    topo.lazy_delete(deleted_by=owner)
    return Topography.all_objects.get(pk=topo.pk)


def _results(response):
    data = response.data
    return data["results"] if isinstance(data, dict) and "results" in data else data


@pytest.mark.django_db
def test_list_deleted_datasets(api_client, user_alice, user_bob, settings):
    mine = _deleted_surface(user_alice)
    _deleted_surface(user_bob)  # not Alice's
    SurfaceFactory(created_by=user_alice)  # not deleted

    api_client.force_login(user_alice)
    response = api_client.get(reverse("manager:deleted-surface-v2-list"))

    assert response.status_code == status.HTTP_200_OK
    results = _results(response)
    assert [r["id"] for r in results] == [mine.id]
    (entry,) = results
    assert entry["name"] == mine.name
    assert entry["nb_measurements"] == 2
    assert entry["deleted_by"]["id"] == user_alice.id
    assert entry["permanently_deleted_at"] is not None
    assert entry["restore_url"].endswith(
        reverse("manager:deleted-surface-v2-restore", kwargs={"pk": mine.id})
    )


@pytest.mark.django_db
def test_list_deleted_measurements_leaves_out_those_of_deleted_datasets(
    api_client, user_alice
):
    single = _deleted_measurement(user_alice)
    _deleted_surface(user_alice)  # its measurements are restored with it

    api_client.force_login(user_alice)
    response = api_client.get(reverse("manager:deleted-topography-v2-list"))

    assert response.status_code == status.HTTP_200_OK
    results = _results(response)
    assert [r["id"] for r in results] == [single.id]
    assert results[0]["surface_name"] == single.surface.name


@pytest.mark.django_db
def test_restore_dataset(api_client, user_alice):
    surface = _deleted_surface(user_alice)

    api_client.force_login(user_alice)
    response = api_client.post(
        reverse("manager:deleted-surface-v2-restore", kwargs={"pk": surface.id})
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.data["id"] == surface.id
    assert Surface.objects.filter(pk=surface.pk).exists()
    assert Topography.objects.filter(surface=surface).count() == 2
    # Gone from the recycle bin
    response = api_client.get(reverse("manager:deleted-surface-v2-list"))
    assert _results(response) == []


@pytest.mark.django_db
def test_measurement_deleted_before_its_dataset_stays_in_the_recycle_bin(
    api_client, user_alice
):
    surface = SurfaceFactory(created_by=user_alice)
    early = Topography1DFactory(surface=surface, name="early", created_by=user_alice)
    late = Topography1DFactory(surface=surface, name="late", created_by=user_alice)
    early.lazy_delete(deleted_by=user_alice)
    Surface.objects.get(pk=surface.pk).lazy_delete(deleted_by=user_alice)

    api_client.force_login(user_alice)
    (entry,) = _results(api_client.get(reverse("manager:deleted-surface-v2-list")))
    assert entry["id"] == surface.id
    # Only the measurement deleted with the dataset is counted
    assert entry["nb_measurements"] == 1

    response = api_client.post(
        reverse("manager:deleted-surface-v2-restore", kwargs={"pk": surface.id})
    )
    assert response.status_code == status.HTTP_200_OK
    assert Topography.objects.filter(pk=late.pk).exists()
    assert not Topography.objects.filter(pk=early.pk).exists()
    # The measurement deleted on its own is now listed in the recycle bin
    results = _results(api_client.get(reverse("manager:deleted-topography-v2-list")))
    assert [r["id"] for r in results] == [early.id]


@pytest.mark.django_db
def test_restore_measurement(api_client, user_alice):
    topo = _deleted_measurement(user_alice)

    api_client.force_login(user_alice)
    response = api_client.post(
        reverse("manager:deleted-topography-v2-restore", kwargs={"pk": topo.id})
    )

    assert response.status_code == status.HTTP_200_OK
    assert Topography.objects.filter(pk=topo.pk).exists()


@pytest.mark.django_db
def test_measurement_of_deleted_dataset_cannot_be_restored(api_client, user_alice):
    surface = _deleted_surface(user_alice, nb_measurements=1)
    topo = Topography.all_objects.get(surface=surface)

    api_client.force_login(user_alice)
    # It is not listed, and restoring it directly is not found
    response = api_client.post(
        reverse("manager:deleted-topography-v2-restore", kwargs={"pk": topo.id})
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert Topography.all_objects.get(pk=topo.pk).deleted_at is not None


@pytest.mark.django_db
def test_other_users_cannot_list_or_restore(api_client, user_alice, user_bob):
    surface = _deleted_surface(user_alice)
    topo = _deleted_measurement(user_alice)

    api_client.force_login(user_bob)
    assert _results(api_client.get(reverse("manager:deleted-surface-v2-list"))) == []
    assert (
        _results(api_client.get(reverse("manager:deleted-topography-v2-list"))) == []
    )
    for name, obj in (
        ("deleted-surface-v2-restore", surface),
        ("deleted-topography-v2-restore", topo),
    ):
        response = api_client.post(reverse(f"manager:{name}", kwargs={"pk": obj.id}))
        assert response.status_code == status.HTTP_404_NOT_FOUND
    assert Surface.all_objects.get(pk=surface.pk).deleted_at is not None
    assert Topography.all_objects.get(pk=topo.pk).deleted_at is not None


@pytest.mark.django_db
@pytest.mark.parametrize("level", ["view", "edit"])
def test_users_without_full_permission_cannot_restore(
    api_client, user_alice, user_bob, level
):
    surface = _deleted_surface(user_alice)
    topo = _deleted_measurement(user_alice)
    surface.grant_permission(user_bob, level)
    topo.grant_permission(user_bob, level)

    api_client.force_login(user_bob)
    assert _results(api_client.get(reverse("manager:deleted-surface-v2-list"))) == []
    for name, obj in (
        ("deleted-surface-v2-restore", surface),
        ("deleted-topography-v2-restore", topo),
    ):
        response = api_client.post(reverse(f"manager:{name}", kwargs={"pk": obj.id}))
        assert response.status_code == status.HTTP_404_NOT_FOUND
    assert Surface.all_objects.get(pk=surface.pk).deleted_at is not None
    assert Topography.all_objects.get(pk=topo.pk).deleted_at is not None


@pytest.mark.django_db
def test_user_with_full_permission_can_restore(api_client, user_alice, user_bob):
    surface = _deleted_surface(user_alice)
    surface.grant_permission(user_bob, "full")

    api_client.force_login(user_bob)
    response = api_client.post(
        reverse("manager:deleted-surface-v2-restore", kwargs={"pk": surface.id})
    )

    assert response.status_code == status.HTTP_200_OK
    assert Surface.objects.filter(pk=surface.pk).exists()


@pytest.mark.django_db
def test_recycle_bin_requires_login(api_client, user_alice):
    surface = _deleted_surface(user_alice)

    assert (
        api_client.get(reverse("manager:deleted-surface-v2-list")).status_code
        in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN)
    )
    response = api_client.post(
        reverse("manager:deleted-surface-v2-restore", kwargs={"pk": surface.id})
    )
    assert response.status_code in (
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
    )
    assert Surface.all_objects.get(pk=surface.pk).deleted_at is not None
