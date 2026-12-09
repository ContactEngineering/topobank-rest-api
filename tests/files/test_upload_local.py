"""Uploads through this app, for storage that clients cannot upload to
directly."""

import importlib
import io

import pytest
from django.test import override_settings
from rest_framework.reverse import reverse
from topobank.files.models import Manifest, ManifestSet
from topobank.testing.mock_auth.authorization.models import (
    PermissionSet,
    UserPermission,
)

import topobank_rest_api.files.urls
import topobank_rest_api.utils
from topobank_rest_api.utils import get_upload_instructions


def test_urls_do_not_need_use_s3_storage():
    # topobank no longer has the setting; the route is always there
    with override_settings():
        from django.conf import settings

        if hasattr(settings, "USE_S3_STORAGE"):
            del settings.USE_S3_STORAGE
        module = importlib.reload(topobank_rest_api.files.urls)
    assert "upload-direct-local" in {p.name for p in module.urlpatterns}


@pytest.fixture
def manifest(user_alice):
    permissions = PermissionSet.objects.create()
    UserPermission.objects.create(parent=permissions, user=user_alice, allow="full")
    return Manifest.objects.create(
        filename="heights.txt",
        permissions=permissions,
        folder=ManifestSet.objects.create(permissions=permissions),
        created_by=user_alice,
        kind="raw",
    )


@pytest.mark.django_db
def test_filesystem_storage_uploads_through_the_app(api_client, user_alice, manifest):
    instructions = get_upload_instructions(manifest, method="POST")
    assert instructions["url"] == reverse(
        "files:upload-direct-local", kwargs={"manifest_id": manifest.id}
    )

    api_client.force_login(user_alice)
    response = api_client.post(
        instructions["url"],
        {"file": io.BytesIO(b"1 2 3\n")},
        format="multipart",
    )
    assert response.status_code == 204
    manifest.refresh_from_db()
    assert manifest.file


@pytest.mark.django_db
def test_object_store_refuses_uploads_through_the_app(
    api_client, user_alice, manifest, monkeypatch
):
    monkeypatch.setattr(
        "topobank_rest_api.files.views.storage_is_object_store", lambda: True
    )
    api_client.force_login(user_alice)
    response = api_client.post(
        reverse("files:upload-direct-local", kwargs={"manifest_id": manifest.id}),
        {"file": io.BytesIO(b"1 2 3\n")},
        format="multipart",
    )
    assert response.status_code == 404
    manifest.refresh_from_db()
    assert not manifest.file


def test_filesystem_storage_is_not_an_object_store():
    assert not topobank_rest_api.utils.storage_is_object_store()
