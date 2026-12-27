"""What a client is told about uploading a file, and the limits on it."""

import io
from unittest.mock import patch

import pytest
from rest_framework.reverse import reverse
from topobank.files.models import Manifest, ManifestSet
from topobank.files.upload import MEASUREMENT_CONTENT_TYPE
from topobank.settings import defaults
from topobank.testing.mock_auth.authorization.models import (
    PermissionSet,
    UserPermission,
)

from topobank_rest_api.utils import get_upload_instructions


def make_manifest(user, kind="raw", filename="heights.txt"):
    permissions = PermissionSet.objects.create()
    UserPermission.objects.create(parent=permissions, user=user, allow="full")
    return Manifest.objects.create(
        filename=filename,
        permissions=permissions,
        folder=ManifestSet.objects.create(permissions=permissions),
        created_by=user,
        kind=kind,
    )


@pytest.fixture
def object_store(settings, monkeypatch):
    """An object store that presigns, as far as this package and topobank ask."""
    settings.AWS_STORAGE_BUCKET_NAME = "test-bucket"
    monkeypatch.setattr("topobank_rest_api.utils.storage_is_object_store", lambda: True)
    with patch("topobank.files.upload.default_storage") as core_storage, patch(
        "topobank_rest_api.utils.default_storage"
    ) as storage:
        for mock in (core_storage, storage):
            mock._normalize_name.side_effect = lambda path: f"media/{path}"
        client = core_storage.bucket.meta.client
        client.generate_presigned_post.return_value = {
            "url": "https://s3.example.com/test-bucket",
            "fields": {"key": "media/x"},
        }
        storage.bucket.meta.client.generate_presigned_url.return_value = (
            "https://s3.example.com/test-bucket/media/x?signature"
        )
        yield core_storage, storage


@pytest.mark.django_db
def test_a_post_to_an_object_store_carries_the_size_ceiling(
    user_alice, object_store, settings
):
    settings.TOPOBANK_MAX_MEASUREMENT_UPLOAD_BYTES = 1234
    core_storage, _ = object_store

    instructions = get_upload_instructions(make_manifest(user_alice), method="POST")

    assert instructions["method"] == "POST"
    policy = core_storage.bucket.meta.client.generate_presigned_post.call_args.kwargs
    assert ["content-length-range", 1, 1234] in policy["Conditions"]
    # ...and the type it is stored with, which the client does not choose
    assert {"Content-Type": MEASUREMENT_CONTENT_TYPE} in policy["Conditions"]
    assert policy["Fields"] == {"Content-Type": MEASUREMENT_CONTENT_TYPE}


@pytest.mark.django_db
def test_an_attachment_has_the_ceiling_of_attachments(
    user_alice, object_store, settings
):
    settings.TOPOBANK_MAX_ATTACHMENT_UPLOAD_BYTES = 99
    core_storage, _ = object_store

    get_upload_instructions(
        make_manifest(user_alice, kind="att", filename="notes.html"), method="POST"
    )

    policy = core_storage.bucket.meta.client.generate_presigned_post.call_args.kwargs
    assert ["content-length-range", 1, 99] in policy["Conditions"]
    # Stored with the opaque type, in the policy and in the form: not one a
    # browser would render, whatever the name of the file says
    opaque = defaults.TOPOBANK_OPAQUE_CONTENT_TYPE
    assert opaque != "text/html"
    assert {"Content-Type": opaque} in policy["Conditions"]
    assert policy["Fields"] == {"Content-Type": opaque}


@pytest.mark.django_db
def test_an_attachment_that_may_be_shown_has_its_own_fixed_type(
    user_alice, object_store
):
    core_storage, _ = object_store

    get_upload_instructions(
        make_manifest(user_alice, kind="att", filename="photo.png"), method="POST"
    )

    policy = core_storage.bucket.meta.client.generate_presigned_post.call_args.kwargs
    assert {"Content-Type": "image/png"} in policy["Conditions"]
    assert policy["Fields"] == {"Content-Type": "image/png"}


@pytest.mark.django_db
def test_a_put_pins_the_content_type(user_alice, object_store):
    _, storage = object_store

    instructions = get_upload_instructions(make_manifest(user_alice), method="PUT")

    assert instructions["method"] == "PUT"
    kwargs = storage.bucket.meta.client.generate_presigned_url.call_args.kwargs
    assert kwargs["Params"]["ContentType"] == "binary/octet-stream"
    assert kwargs["Params"]["Key"].startswith("media/")


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_files_the_system_writes_get_no_instructions(user_alice, object_store, method):
    manifest = make_manifest(user_alice, kind="der", filename="thumbnail.png")

    assert get_upload_instructions(manifest, method=method) is None


@pytest.mark.django_db
def test_files_the_system_writes_get_no_instructions_without_an_object_store(
    user_alice,
):
    manifest = make_manifest(user_alice, kind="der", filename="thumbnail.png")

    assert get_upload_instructions(manifest, method="POST") is None


@pytest.mark.django_db
def test_an_upload_through_the_app_over_the_ceiling_is_refused(
    api_client, user_alice, settings
):
    settings.TOPOBANK_MAX_MEASUREMENT_UPLOAD_BYTES = 4
    manifest = make_manifest(user_alice)
    api_client.force_login(user_alice)

    response = api_client.post(
        reverse("files:upload-direct-local", kwargs={"manifest_id": manifest.id}),
        {"file": io.BytesIO(b"1 2 3\n")},
        format="multipart",
    )

    assert response.status_code == 413
    assert "more than" in response.data["message"]
    manifest.refresh_from_db()
    assert not manifest.file


@pytest.mark.django_db
def test_an_upload_through_the_app_at_the_ceiling_is_stored(
    api_client, user_alice, settings
):
    settings.TOPOBANK_MAX_MEASUREMENT_UPLOAD_BYTES = 6
    manifest = make_manifest(user_alice)
    api_client.force_login(user_alice)

    response = api_client.post(
        reverse("files:upload-direct-local", kwargs={"manifest_id": manifest.id}),
        {"file": io.BytesIO(b"1 2 3\n")},
        format="multipart",
    )

    assert response.status_code == 204
    manifest.refresh_from_db()
    assert manifest.file


@pytest.mark.django_db
def test_a_file_the_system_writes_cannot_be_uploaded_through_the_app(
    api_client, user_alice
):
    manifest = make_manifest(user_alice, kind="der", filename="thumbnail.png")
    api_client.force_login(user_alice)

    response = api_client.post(
        reverse("files:upload-direct-local", kwargs={"manifest_id": manifest.id}),
        {"file": io.BytesIO(b"png")},
        format="multipart",
    )

    assert response.status_code == 400
    manifest.refresh_from_db()
    assert not manifest.file
