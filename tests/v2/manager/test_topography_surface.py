"""The dataset of a measurement is fixed after creation (#1073), also in v2."""

import pytest
from django.urls import reverse
from rest_framework import status
from topobank.manager.models import Topography
from topobank.testing.factories import SurfaceFactory, Topography1DFactory


def _surface_ref(surface, form):
    url = "http://testserver" + reverse(
        "manager:surface-v2-detail", kwargs={"pk": surface.pk}
    )
    return {
        "dict-id": {"id": surface.pk},
        "dict-url": {"url": url},
        "id": surface.pk,
        "url": url,
    }[form]


@pytest.fixture
def measurement_of_alice(user_alice):
    surface = SurfaceFactory(created_by=user_alice)
    return Topography1DFactory(surface=surface, created_by=user_alice)


@pytest.mark.django_db
@pytest.mark.parametrize("form", ["dict-id", "dict-url", "id", "url"])
@pytest.mark.parametrize("target_owner", ["alice", "bob"])
def test_cannot_move_measurement_to_another_dataset(
    api_client,
    user_alice,
    user_bob,
    measurement_of_alice,
    handle_usage_statistics,
    form,
    target_owner,
):
    topography = measurement_of_alice
    original_surface_id = topography.surface_id
    original_permissions_id = topography.permissions_id
    target = SurfaceFactory(
        created_by=user_alice if target_owner == "alice" else user_bob
    )

    api_client.force_login(user_alice)
    response = api_client.patch(
        reverse("manager:topography-v2-detail", kwargs={"pk": topography.pk}),
        {"surface": _surface_ref(target, form)},
        format="json",
    )

    # Bob's dataset is not visible to Alice, so it does not resolve at all
    assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
    assert "surface" in response.data
    topography.refresh_from_db()
    assert topography.surface_id == original_surface_id
    assert topography.permissions_id == original_permissions_id


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["patch", "put"])
def test_resending_the_same_dataset_is_accepted(
    api_client, user_alice, measurement_of_alice, handle_usage_statistics, method
):
    topography = measurement_of_alice
    url = reverse("manager:topography-v2-detail", kwargs={"pk": topography.pk})

    api_client.force_login(user_alice)
    data = {"surface": {"id": topography.surface_id}, "name": "renamed"}
    if method == "put":
        current = api_client.get(url).data
        data = {
            key: value
            for key, value in current.items()
            if key in ("description", "measurement_date", "tags")
        } | data
    response = getattr(api_client, method)(url, data, format="json")

    assert response.status_code == status.HTTP_200_OK, response.content
    topography.refresh_from_db()
    assert topography.name == "renamed"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "value",
    [
        "not a url",
        "http://testserver/nowhere/",
        True,
        1.5,
        # `urlparse` raises on these
        "http://[",
        {"url": "http://["},
        # No text where a URL is expected
        {"url": 123},
        {"url": ["http://testserver/"]},
        # A boolean would be taken as id 0 or 1
        {"id": True},
        {"id": "abc"},
        {"id": [1]},
    ],
)
def test_malformed_dataset_reference_is_a_validation_error(
    api_client, user_alice, measurement_of_alice, handle_usage_statistics, value
):
    api_client.force_login(user_alice)
    response = api_client.patch(
        reverse("manager:topography-v2-detail", kwargs={"pk": measurement_of_alice.pk}),
        {"surface": value},
        format="json",
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content


def _create(api_client, surface, manifest):
    return api_client.post(
        reverse("manager:topography-v2-list"),
        {"name": "new", "surface": {"id": surface.pk}, "datafile": {"id": manifest.pk}},
        format="json",
    )


def _upload_of(user):
    """A data file the user uploaded, i.e. holds full permission on."""
    return Topography1DFactory(surface=SurfaceFactory(created_by=user)).datafile


@pytest.mark.django_db
def test_cannot_add_measurement_to_dataset_with_view_permission_only(
    api_client, user_alice, user_bob, handle_usage_statistics
):
    surface = SurfaceFactory(created_by=user_bob)
    surface.grant_permission(user_alice, "view")
    manifest = _upload_of(user_alice)
    manifest.grant_permission(user_alice, "full")

    api_client.force_login(user_alice)
    response = _create(api_client, surface, manifest)

    assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
    assert "surface" in response.data
    assert not Topography.objects.filter(surface=surface, name="new").exists()


@pytest.mark.django_db
def test_cannot_use_a_data_file_with_view_permission_only(
    api_client, user_alice, user_bob, handle_usage_statistics
):
    surface = SurfaceFactory(created_by=user_alice)
    surface.grant_permission(user_alice, "full")
    manifest = _upload_of(user_bob)
    manifest.grant_permission(user_alice, "view")

    api_client.force_login(user_alice)
    response = _create(api_client, surface, manifest)

    assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
    assert "datafile" in response.data
    assert not Topography.objects.filter(surface=surface, name="new").exists()


@pytest.mark.django_db
@pytest.mark.parametrize("permission", ["edit", "full"])
def test_can_add_measurement_with_edit_permission(
    api_client, user_alice, user_bob, handle_usage_statistics, permission
):
    surface = SurfaceFactory(created_by=user_bob)
    surface.grant_permission(user_alice, permission)
    manifest = _upload_of(user_alice)
    manifest.grant_permission(user_alice, "full")

    api_client.force_login(user_alice)
    response = _create(api_client, surface, manifest)

    assert response.status_code == status.HTTP_201_CREATED, response.content
    created = Topography.objects.get(surface=surface, name="new")
    assert created.permissions_id == surface.permissions_id
