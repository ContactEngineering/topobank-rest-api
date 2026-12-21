"""The derived files of a measurement: its `derived` folder, and the thumbnail,
squeezed datafile and deep zoom images looked up in it by name."""

import pytest
from django.core.files.base import ContentFile
from django.db import connection
from django.shortcuts import reverse
from django.test.utils import CaptureQueriesContext
from topobank.files.models import ManifestSet
from topobank.manager.models import Topography
from topobank.testing.factories import SurfaceFactory, Topography2DFactory, UserFactory
from topobank.testing.utils import without_mock_permission_lookups

from topobank_rest_api.manager.derived import (
    deepzoom,
    derived_files,
    squeezed_datafile,
    thumbnail,
)
from topobank_rest_api.manager.v1.serializers import TopographySerializer
from topobank_rest_api.manager.v2.serializers import TopographyV2Serializer

ALL_FILES = ("squeezed.nc", "thumbnail.jpeg", "dzi.json", "dzi_files/0/0_0.jpg")


def _with_derived(topography, filenames=ALL_FILES):
    """Give `topography` a derived folder holding `filenames`."""
    folder = ManifestSet.objects.create(permissions=topography.permissions)
    for filename in filenames:
        folder.save_file(filename, "der", ContentFile(b"data"))
    # Not through `save`, which would schedule processing
    Topography.objects.filter(pk=topography.pk).update(derived=folder)
    return folder


@pytest.fixture
def measurement():
    user = UserFactory()
    surface = SurfaceFactory(created_by=user)
    topography = Topography2DFactory(surface=surface, size_x=1, size_y=1)
    return user, topography


def _url(response, name):
    return response.wsgi_request.build_absolute_uri(name)


@pytest.mark.django_db
def test_lookups(measurement):
    _, topography = measurement
    folder = _with_derived(topography)
    topography = Topography.objects.get(pk=topography.pk)
    assert set(derived_files(topography)) == {"squeezed.nc", "thumbnail.jpeg", "dzi.json"}
    assert squeezed_datafile(topography) == folder.find_file("squeezed.nc")
    assert thumbnail(topography) == folder.find_file("thumbnail.jpeg")
    assert deepzoom(topography).pk == folder.pk


@pytest.mark.django_db
def test_lookups_without_files(measurement):
    _, topography = measurement
    Topography.objects.filter(pk=topography.pk).update(derived=None)
    topography.refresh_from_db()
    assert derived_files(topography) == {}
    assert squeezed_datafile(topography) is None
    assert thumbnail(topography) is None
    assert deepzoom(topography) is None

    _with_derived(topography, ["thumbnail.png"])
    topography = Topography.objects.get(pk=topography.pk)
    assert thumbnail(topography).filename == "thumbnail.png"
    assert squeezed_datafile(topography) is None
    assert deepzoom(topography) is None


@pytest.mark.django_db
def test_lookups_follow_a_new_folder(measurement):
    _, topography = measurement
    _with_derived(topography, ["squeezed.nc"])
    topography.refresh_from_db()
    assert thumbnail(topography) is None
    _with_derived(topography, ["thumbnail.jpeg"])
    topography.refresh_from_db()
    assert thumbnail(topography).filename == "thumbnail.jpeg"
    assert squeezed_datafile(topography) is None


@pytest.mark.django_db
def test_v1_topography(api_client, measurement):
    user, topography = measurement
    folder = _with_derived(topography)
    api_client.force_login(user)
    response = api_client.get(
        reverse("manager:topography-api-detail", kwargs=dict(pk=topography.pk))
    )
    assert response.status_code == 200, response.content
    folder_url = _url(response, reverse("files:folder-api-detail", kwargs=dict(pk=folder.pk)))
    assert response.data["derived"] == folder_url
    assert response.data["deepzoom"] == folder_url
    assert response.data["squeezed_datafile"]["id"] == folder.find_file("squeezed.nc").pk
    assert response.data["squeezed_datafile"]["filename"] == "squeezed.nc"
    assert response.data["thumbnail"]["id"] == folder.find_file("thumbnail.jpeg").pk

    # The inventory of the derived folder
    response = api_client.get(folder_url)
    assert response.status_code == 200, response.content
    assert set(response.data) == set(ALL_FILES)


@pytest.mark.django_db
def test_v1_topography_with_missing_files(api_client, measurement):
    user, topography = measurement
    Topography.objects.filter(pk=topography.pk).update(derived=None)
    api_client.force_login(user)
    url = reverse("manager:topography-api-detail", kwargs=dict(pk=topography.pk))
    response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert response.data["derived"] is None
    assert response.data["deepzoom"] is None
    assert response.data["squeezed_datafile"] is None
    assert response.data["thumbnail"] is None

    folder = _with_derived(topography, ["squeezed.nc"])
    response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert response.data["derived"] == _url(
        response, reverse("files:folder-api-detail", kwargs=dict(pk=folder.pk))
    )
    assert response.data["deepzoom"] is None
    assert response.data["squeezed_datafile"]["id"] == folder.find_file("squeezed.nc").pk
    assert response.data["thumbnail"] is None


@pytest.mark.django_db
def test_v2_topography(api_client, measurement):
    user, topography = measurement
    folder = _with_derived(topography)
    api_client.force_login(user)
    response = api_client.get(
        reverse("manager:topography-v2-detail", kwargs=dict(pk=topography.pk))
    )
    assert response.status_code == 200, response.content
    folder_url = _url(response, reverse("files:folder-api-detail", kwargs=dict(pk=folder.pk)))
    assert response.data["derived"] == {"id": folder.pk, "url": folder_url}
    assert response.data["deepzoom"] == {"id": folder.pk, "url": folder_url}
    assert response.data["squeezed_datafile"]["id"] == folder.find_file("squeezed.nc").pk
    assert response.data["thumbnail"]["id"] == folder.find_file("thumbnail.jpeg").pk


@pytest.mark.django_db
def test_v2_topography_with_missing_files(api_client, measurement):
    user, topography = measurement
    folder = _with_derived(topography, ["thumbnail.jpeg"])
    api_client.force_login(user)
    response = api_client.get(
        reverse("manager:topography-v2-detail", kwargs=dict(pk=topography.pk))
    )
    assert response.status_code == 200, response.content
    assert response.data["derived"]["id"] == folder.pk
    assert response.data["deepzoom"] is None
    assert response.data["squeezed_datafile"] is None
    assert response.data["thumbnail"]["id"] == folder.find_file("thumbnail.jpeg").pk


def _file_queries(context):
    """The queries for folders and files among those `context` captured."""
    return [q["sql"] for q in context.captured_queries if '"files_manifest' in q["sql"]]


def _surface_with_measurements(user, nb_measurements):
    surface = SurfaceFactory(created_by=user)
    for i in range(nb_measurements):
        topography = Topography2DFactory(surface=surface, size_x=1, size_y=1)
        # Every other measurement lacks a thumbnail
        _with_derived(topography, ALL_FILES if i % 2 == 0 else ["squeezed.nc"])
    return surface


@pytest.mark.django_db
def test_v2_surface_list_thumbnails(api_client):
    user = UserFactory()
    surface = _surface_with_measurements(user, 2)
    api_client.force_login(user)
    response = api_client.get(reverse("manager:surface-v2-list"))
    assert response.status_code == 200, response.content
    (data,) = [s for s in response.data["results"] if s["id"] == surface.pk]
    summaries = sorted(data["topographies"], key=lambda t: t["id"])
    assert summaries[0]["thumbnail_url"] is not None
    assert "thumbnail" in summaries[0]["thumbnail_url"]
    assert summaries[1]["thumbnail_url"] is None


@pytest.mark.django_db
def test_v2_surface_list_query_count(api_client):
    """Listing datasets costs the same number of queries for files, however
    many measurements (and derived files) they have."""
    user = UserFactory()
    _surface_with_measurements(user, 1)
    api_client.force_login(user)
    url = reverse("manager:surface-v2-list")

    api_client.get(url)  # warm-up: session, user, caches
    with CaptureQueriesContext(connection) as baseline:
        response = api_client.get(url)
    assert response.status_code == 200, response.content

    for _ in range(3):
        _surface_with_measurements(user, 3)
    with CaptureQueriesContext(connection) as more:
        response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert len(response.data["results"]) == 4
    assert len(_file_queries(more)) == len(_file_queries(baseline))


@pytest.mark.django_db
def test_v1_surface_list_query_count_measurements(api_client):
    """Listing a dataset with its measurements embedded costs the same number of
    queries, however many measurements it has (#53)."""
    user = UserFactory()
    surface = _surface_with_measurements(user, 1)
    api_client.force_login(user)
    url = reverse("manager:surface-api-list")

    api_client.get(url)  # warm-up: session, user, caches
    with CaptureQueriesContext(connection) as baseline:
        response = api_client.get(url)
    assert response.status_code == 200, response.content

    for _ in range(6):
        topography = Topography2DFactory(surface=surface, size_x=1, size_y=1)
        _with_derived(topography)
    with CaptureQueriesContext(connection) as more:
        response = api_client.get(url)
    assert response.status_code == 200, response.content
    (data,) = response.data["results"]
    assert len(data["topography_set"]) == 7
    assert len(more.captured_queries) == len(baseline.captured_queries), "\n".join(
        q["sql"] for q in more.captured_queries
    )


@pytest.mark.django_db
def test_v1_surface_list_query_count_datasets(api_client):
    """Listing datasets costs the same number of queries, however many datasets
    there are, apart from the test permission backend's lookups (#53)."""
    user = UserFactory()
    _surface_with_measurements(user, 1)
    api_client.force_login(user)
    url = reverse("manager:surface-api-list")

    api_client.get(url)  # warm-up: session, user, caches
    with CaptureQueriesContext(connection) as baseline:
        response = api_client.get(url)
    assert response.status_code == 200, response.content

    for _ in range(3):
        _surface_with_measurements(user, 3)
    with CaptureQueriesContext(connection) as more:
        response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert len(response.data["results"]) == 4
    assert sum(len(s["topography_set"]) for s in response.data["results"]) == 10
    baseline_queries = without_mock_permission_lookups(baseline)
    more_queries = without_mock_permission_lookups(more)
    assert len(more_queries) == len(baseline_queries), "\n".join(more_queries)


@pytest.mark.django_db
def test_v1_surface_list_is_paginated(api_client, monkeypatch):
    """The list is bounded even when the request does not ask for a page (#53)."""
    from topobank_rest_api.supplib.pagination import TopobankPaginator

    user = UserFactory()
    for _ in range(3):
        SurfaceFactory(created_by=user)
    api_client.force_login(user)
    url = reverse("manager:surface-api-list")

    response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert response.data["count"] == 3
    assert len(response.data["results"]) == 3

    response = api_client.get(f"{url}?limit=2")
    assert len(response.data["results"]) == 2
    assert response.data["next"] is not None

    # The page size is capped, and so is the default
    monkeypatch.setattr(TopobankPaginator, "max_limit", 2)
    monkeypatch.setattr(TopobankPaginator, "default_limit", 1)
    response = api_client.get(f"{url}?limit=100000")
    assert response.status_code == 200, response.content
    assert len(response.data["results"]) == 2
    response = api_client.get(url)
    assert len(response.data["results"]) == 1


@pytest.mark.parametrize("version", ["v1", "v2"])
@pytest.mark.django_db
def test_topography_list_query_count(api_client, version):
    """Listing the measurements of a dataset costs the same number of queries
    for files, however many measurements it has."""
    user = UserFactory()
    surface = _surface_with_measurements(user, 1)
    api_client.force_login(user)
    view = "manager:topography-api-list" if version == "v1" else "manager:topography-v2-list"
    url = f"{reverse(view)}?surface={surface.pk}"

    api_client.get(url)  # warm-up: session, user, caches
    with CaptureQueriesContext(connection) as baseline:
        response = api_client.get(url)
    assert response.status_code == 200, response.content

    for _ in range(4):
        topography = Topography2DFactory(surface=surface, size_x=1, size_y=1)
        _with_derived(topography)
    with CaptureQueriesContext(connection) as more:
        response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert len(_file_queries(more)) == len(_file_queries(baseline))


@pytest.mark.parametrize(
    "serializer,field",
    [
        (TopographySerializer, "derived"),
        (TopographySerializer, "deepzoom"),
        (TopographyV2Serializer, "derived"),
        (TopographyV2Serializer, "squeezed_datafile"),
        (TopographyV2Serializer, "thumbnail"),
        (TopographyV2Serializer, "deepzoom"),
    ],
)
def test_derived_fields_are_nullable(serializer, field):
    # Each of these is None when the file or folder is missing (see the
    # `*_with_missing_files` tests), so the schema must say so: generated
    # clients reject a null the schema does not allow.
    assert serializer._declared_fields[field].allow_null
