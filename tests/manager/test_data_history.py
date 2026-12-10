"""The data history of a measurement (raw or post-processed) through the v1
and v2 APIs (topobank#998)"""

import pytest
from django.urls import reverse
from rest_framework import status
from topobank.manager.models import Topography

ROUTES = ["manager:topography-api-detail", "manager:topography-v2-detail"]


@pytest.fixture
def editable_topography(user_alice, one_line_scan):
    one_line_scan.created_by = user_alice
    one_line_scan.save()
    one_line_scan.grant_permission(user_alice, "edit")
    return one_line_scan


@pytest.mark.django_db
@pytest.mark.parametrize("route", ROUTES)
def test_data_history_is_unknown_by_default(
    api_client, user_alice, editable_topography, route
):
    api_client.force_login(user_alice)
    response = api_client.get(reverse(route, kwargs={"pk": editable_topography.id}))
    assert response.status_code == status.HTTP_200_OK
    assert response.data["data_history"] is None


@pytest.mark.django_db
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    "value",
    [
        Topography.DATA_HISTORY_RAW,
        Topography.DATA_HISTORY_INSTRUMENT_PROCESSED,
        Topography.DATA_HISTORY_MANUALLY_PROCESSED,
    ],
)
def test_patch_data_history(
    api_client, user_alice, editable_topography, route, value
):
    api_client.force_login(user_alice)
    url = reverse(route, kwargs={"pk": editable_topography.id})
    response = api_client.patch(url, {"data_history": value}, format="json")
    assert response.status_code == status.HTTP_200_OK, response.data
    assert response.data["data_history"] == value

    editable_topography.refresh_from_db()
    assert editable_topography.data_history == value

    response = api_client.get(url)
    assert response.data["data_history"] == value

    # ...and back to unknown
    response = api_client.patch(url, {"data_history": None}, format="json")
    assert response.status_code == status.HTTP_200_OK, response.data
    editable_topography.refresh_from_db()
    assert editable_topography.data_history is None


@pytest.mark.django_db
@pytest.mark.parametrize("route", ROUTES)
def test_patch_empty_data_history_is_unknown(
    api_client, user_alice, editable_topography, route
):
    """A form's "not specified" (an empty string) is stored as unknown (null)."""
    editable_topography.data_history = Topography.DATA_HISTORY_RAW
    editable_topography.save()
    api_client.force_login(user_alice)
    url = reverse(route, kwargs={"pk": editable_topography.id})
    response = api_client.patch(url, {"data_history": ""}, format="json")
    assert response.status_code == status.HTTP_200_OK, response.data
    assert response.data["data_history"] is None
    editable_topography.refresh_from_db()
    assert editable_topography.data_history is None


@pytest.mark.django_db
@pytest.mark.parametrize("route", ROUTES)
def test_patch_invalid_data_history(
    api_client, user_alice, editable_topography, route
):
    api_client.force_login(user_alice)
    url = reverse(route, kwargs={"pk": editable_topography.id})
    response = api_client.patch(url, {"data_history": "cooked"}, format="json")
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "data_history" in response.data

    editable_topography.refresh_from_db()
    assert editable_topography.data_history is None


@pytest.mark.django_db
@pytest.mark.parametrize("route", ROUTES)
def test_patch_data_history_needs_edit_permission(
    api_client, user_alice, user_bob, editable_topography, route
):
    editable_topography.grant_permission(user_bob, "view")
    api_client.force_login(user_bob)
    url = reverse(route, kwargs={"pk": editable_topography.id})
    response = api_client.patch(
        url, {"data_history": Topography.DATA_HISTORY_RAW}, format="json"
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN

    editable_topography.refresh_from_db()
    assert editable_topography.data_history is None
