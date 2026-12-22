"""Changing the order of the measurements of a dataset (ce-ui#304)."""

import pytest
from django.urls import reverse
from rest_framework import status
from topobank.testing.factories import SurfaceFactory, Topography1DFactory, UserFactory


@pytest.fixture
def dataset():
    owner = UserFactory()
    surface = SurfaceFactory(created_by=owner)
    topos = [Topography1DFactory(surface=surface, name=n) for n in "312"]
    return owner, surface, topos


def _order_url(surface):
    return reverse("manager:surface-v2-measurement-order", kwargs={"pk": surface.pk})


def _names(api_client, surface):
    response = api_client.get(
        reverse("manager:topography-v2-list"), {"surface": surface.pk}
    )
    assert response.status_code == status.HTTP_200_OK
    return [t["name"] for t in response.data["results"]]


@pytest.mark.django_db
def test_reorder_measurements(api_client, dataset):
    owner, surface, (t3, t1, t2) = dataset
    api_client.force_login(owner)
    assert _names(api_client, surface) == ["3", "1", "2"]

    response = api_client.post(
        _order_url(surface), {"measurements": [t1.pk, t2.pk, t3.pk]}, format="json"
    )

    assert response.status_code == status.HTTP_200_OK, response.data
    assert response.data == {"measurements": [t1.pk, t2.pk, t3.pk]}
    assert _names(api_client, surface) == ["1", "2", "3"]
    # The position is part of the measurement
    response = api_client.get(
        reverse("manager:topography-v2-detail", kwargs={"pk": t3.pk})
    )
    assert response.data["position"] == 2
    # ...and the dataset's summary lists them in that order
    response = api_client.get(
        reverse("manager:surface-v2-detail", kwargs={"pk": surface.pk})
    )
    assert [t["name"] for t in response.data["topographies"]] == ["1", "2", "3"]
    # So does v1, which the dataset page reads
    response = api_client.get(
        reverse("manager:topography-api-list"), {"surface": surface.pk}
    )
    assert [t["name"] for t in response.data["results"]] == ["1", "2", "3"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "measurements",
    [
        lambda t: [t[0].pk, t[1].pk],  # incomplete
        lambda t: [t[0].pk, t[1].pk, t[1].pk, t[2].pk],  # duplicate
        # A measurement of another dataset in place of one of this dataset, so
        # that the length matches
        lambda t: [t[0].pk, t[1].pk, Topography1DFactory().pk],
        lambda t: "not a list",
    ],
)
def test_reorder_rejects_invalid_lists(api_client, dataset, measurements):
    owner, surface, topos = dataset
    api_client.force_login(owner)

    response = api_client.post(
        _order_url(surface), {"measurements": measurements(topos)}, format="json"
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _names(api_client, surface) == ["3", "1", "2"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "access, expected",
    [
        (None, status.HTTP_404_NOT_FOUND),
        ("view", status.HTTP_403_FORBIDDEN),
        ("edit", status.HTTP_200_OK),
    ],
)
def test_reorder_requires_edit_permission(api_client, dataset, access, expected):
    owner, surface, (t3, t1, t2) = dataset
    other = UserFactory()
    if access is not None:
        surface.grant_permission(other, access)
    api_client.force_login(other)

    response = api_client.post(
        _order_url(surface), {"measurements": [t1.pk, t2.pk, t3.pk]}, format="json"
    )

    assert response.status_code == expected
    api_client.force_login(owner)
    assert _names(api_client, surface) == (
        ["1", "2", "3"] if expected == status.HTTP_200_OK else ["3", "1", "2"]
    )


@pytest.mark.django_db
def test_reorder_requires_login(api_client, dataset):
    owner, surface, (t3, t1, t2) = dataset

    response = api_client.post(
        _order_url(surface), {"measurements": [t1.pk, t2.pk, t3.pk]}, format="json"
    )

    assert response.status_code in (
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
    )


@pytest.mark.django_db
def test_reorder_rejects_a_deleted_measurement(api_client, dataset):
    """A measurement marked for deletion is not part of the order; listing it
    in place of a live one is refused, and listing the live ones succeeds."""
    owner, surface, (t3, t1, t2) = dataset
    api_client.force_login(owner)
    response = api_client.delete(
        reverse("manager:topography-v2-detail", kwargs={"pk": t2.pk})
    )
    assert response.status_code == status.HTTP_204_NO_CONTENT
    assert _names(api_client, surface) == ["3", "1"]

    response = api_client.post(
        _order_url(surface), {"measurements": [t1.pk, t2.pk]}, format="json"
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _names(api_client, surface) == ["3", "1"]

    response = api_client.post(
        _order_url(surface), {"measurements": [t1.pk, t3.pk]}, format="json"
    )
    assert response.status_code == status.HTTP_200_OK, response.data
    assert response.data == {"measurements": [t1.pk, t3.pk]}
    assert _names(api_client, surface) == ["1", "3"]


@pytest.mark.django_db
def test_options_describe_the_order(api_client, dataset):
    owner, surface, _ = dataset
    api_client.force_login(owner)

    response = api_client.options(_order_url(surface))

    assert response.status_code == status.HTTP_200_OK
    fields = response.data["actions"]["POST"]
    assert set(fields) == {"measurements"}


@pytest.mark.django_db
def test_reorder_ignores_list_filters(api_client, dataset):
    """The filters of the dataset list do not apply to this route. The
    `topography` filter joins measurements and would return the dataset once
    per match."""
    owner, surface, (t3, t1, t2) = dataset
    api_client.force_login(owner)

    response = api_client.post(
        f"{_order_url(surface)}?topography={t1.pk},{t2.pk}",
        {"measurements": [t1.pk, t2.pk, t3.pk]},
        format="json",
    )

    assert response.status_code == status.HTTP_200_OK, response.data
    assert _names(api_client, surface) == ["1", "2", "3"]
