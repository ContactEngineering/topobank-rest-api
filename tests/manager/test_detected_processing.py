"""How a measurement's data was processed, as its data file says
(`detected_data_history`, `data_processing_steps`; topobank#998), through the
v1 and v2 APIs: read-only, as the inspection of the file determines them."""

import pytest
from django.urls import reverse
from rest_framework import status
from topobank.manager.models import Topography

ROUTES = ["manager:topography-api-detail", "manager:topography-v2-detail"]

STEPS = [
    {
        "name": "plane fit",
        "applied_by": "software",
        "software": "Gwyddion",
        "parameters": {"order": 1},
    },
    {"name": "line leveling", "applied_by": "instrument"},
]


@pytest.fixture
def editable_topography(user_alice, one_line_scan):
    one_line_scan.created_by = user_alice
    one_line_scan.save()
    one_line_scan.grant_permission(user_alice, "edit")
    return one_line_scan


@pytest.mark.django_db
@pytest.mark.parametrize("route", ROUTES)
def test_detected_processing_is_unknown_by_default(
    api_client, user_alice, editable_topography, route
):
    api_client.force_login(user_alice)
    response = api_client.get(reverse(route, kwargs={"pk": editable_topography.id}))
    assert response.status_code == status.HTTP_200_OK
    assert response.data["detected_data_history"] is None
    assert response.data["data_processing_steps"] is None


@pytest.mark.django_db
@pytest.mark.parametrize("route", ROUTES)
def test_detected_processing_is_shown(
    api_client, user_alice, editable_topography, route
):
    Topography.objects.filter(pk=editable_topography.pk).update(
        detected_data_history=Topography.DATA_HISTORY_INSTRUMENT_PROCESSED,
        data_processing_steps=STEPS,
    )
    api_client.force_login(user_alice)
    response = api_client.get(reverse(route, kwargs={"pk": editable_topography.id}))
    assert response.status_code == status.HTTP_200_OK
    assert response.data["detected_data_history"] == "instrument-processed"
    assert response.data["data_processing_steps"] == STEPS
    # The user's own is separate
    assert response.data["data_history"] is None


@pytest.mark.django_db
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    "data",
    [
        {"detected_data_history": "raw"},
        {"data_processing_steps": [{"name": "plane fit"}]},
        {"data_history": "raw", "detected_data_history": "raw"},
    ],
)
def test_detected_processing_cannot_be_set(
    api_client, user_alice, editable_topography, route, data
):
    """Like every field the API does not take, a patch of them is refused
    (`StrictFieldMixin`) and changes nothing."""
    api_client.force_login(user_alice)
    url = reverse(route, kwargs={"pk": editable_topography.id})
    response = api_client.patch(url, data, format="json")
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert set(response.data) & {"detected_data_history", "data_processing_steps"}

    editable_topography.refresh_from_db()
    assert editable_topography.detected_data_history is None
    assert editable_topography.data_processing_steps is None
    assert editable_topography.data_history is None
