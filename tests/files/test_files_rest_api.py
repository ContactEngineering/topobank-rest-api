from pathlib import Path

import pytest
from django.core.files import File
from rest_framework.reverse import reverse
from topobank.files.models import Manifest, ManifestSet
from topobank.files.utils import file_storage_path
from topobank.testing.data import FIXTURE_DATA_DIR
from topobank.testing.factories import ManifestFactory, ManifestSetFactory
from topobank.testing.mock_auth.authorization.models import (
    PermissionSet,
    UserPermission,
)
from topobank.testing.utils import assert_dict_equal

from tests.utils import upload_file
from topobank_rest_api.utils import get_api_url


@pytest.mark.django_db
def test_upload_file(api_client, user_alice, user_bob):
    name = "example3.di"
    input_file_path = Path(f"{FIXTURE_DATA_DIR}/{name}")

    permissions = PermissionSet.objects.create()
    UserPermission.objects.create(parent=permissions, user=user_alice, allow="full")
    folder = ManifestSet.objects.create(permissions=permissions)
    manifest = Manifest.objects.create(
        filename=name,
        permissions=permissions,
        folder=folder,
        created_by=user_alice,
        kind="raw",
    )

    # File belongs to alice, log in as bob
    api_client.force_login(user_bob)

    # Bob should not be able to get upload instructions
    response = api_client.get(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest.id})
    )
    # Return 404 when user should not know about the existence of the file
    assert response.status_code == 404, response.content

    # Share with bob editable
    manifest.permissions.grant_for_user(user_bob, "edit")

    # Bob is now able to get upload instructions and upload the file
    response = api_client.get(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest.id})
    )
    assert response.status_code == 200, response.content
    upload_instructions = response.data["upload_instructions"]
    assert upload_instructions is not None

    # Upload file
    upload_file(api_client, upload_instructions, input_file_path)

    # Confirm file upload
    response = api_client.get(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest.id})
    )
    assert response.status_code == 200, response.content
    assert response.data["file"] is not None

    manifest = Manifest.objects.get(id=manifest.id)
    assert manifest.file
    assert manifest.filename == name
    # Every file is stored in a folder of its own below the path of the manifest
    stored, path = Path(manifest.file.name), Path(file_storage_path(manifest, name))
    assert stored.name == path.name
    assert stored.parent.parent == path.parent


@pytest.mark.django_db
@pytest.mark.parametrize("read_only", [True, False])
def test_delete_file(api_client, user_alice, read_only, handle_usage_statistics):
    permissions = PermissionSet.objects.create()
    permissions.grant_for_user(user_alice, "view")
    folder = ManifestSet.objects.create(permissions=permissions, read_only=read_only)
    manifest1 = Manifest.objects.create(
        permissions=permissions,
        folder=folder,
        filename="dektak-1.csv",
        file=File(open(f"{FIXTURE_DATA_DIR}/dektak-1.csv", "rb")),
    )
    Manifest.objects.create(
        permissions=permissions,
        folder=folder,
        filename="dummy.txt",
        file=File(open(f"{FIXTURE_DATA_DIR}/dummy.txt", "rb")),
    )

    # Try deleting file1 - no permission
    response = api_client.delete(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest1.id})
    )
    assert response.status_code == 403

    # Login user
    api_client.force_login(user_alice)

    # Try deleting file - still no permission because alice only has "view" access
    response = api_client.delete(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest1.id})
    )
    assert response.status_code == 403
    assert Manifest.objects.count() == 2

    # Try deleting file - alice needs full access and permission is granted only if
    # folder is not read only
    permissions.grant_for_user(user_alice, "full")
    response = api_client.delete(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest1.id})
    )
    assert response.status_code == (403 if read_only else 204)
    assert Manifest.objects.count() == (2 if read_only else 1)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "read_only,read_only2", [[True, True], [True, False], [False, True], [False, False]]
)
def test_modify_file(
    api_client, user_alice, read_only, read_only2, handle_usage_statistics
):
    permissions = PermissionSet.objects.create()
    permissions.grant_for_user(user_alice, "view")
    folder = ManifestSet.objects.create(permissions=permissions, read_only=read_only)
    manifest1 = Manifest.objects.create(
        permissions=permissions,
        folder=folder,
        filename="dektak-1.csv",
        file=File(open(f"{FIXTURE_DATA_DIR}/dektak-1.csv", "rb")),
    )
    Manifest.objects.create(
        permissions=permissions,
        folder=folder,
        filename="dummy.txt",
        file=File(open(f"{FIXTURE_DATA_DIR}/dummy.txt", "rb")),
    )

    # We should not be able to see the manifest when not logged in
    response = api_client.get(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest1.id})
    )
    # FIXME - This should be 401 - see comment in test_create_file
    assert response.status_code == 404

    old_filename = manifest1.filename
    new_filename = "new_filename.testing"

    # Try patching metadata of file1 - no permission
    response = api_client.patch(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest1.id}),
        {"filename": new_filename},
    )
    # FIXME - This should be 401 - see comment in test_create_file
    assert response.status_code == 403

    # Login user
    api_client.force_login(user_alice)

    # Try patching file - should always fail because alice has view permission
    response = api_client.patch(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest1.id}),
        {"filename": new_filename},
    )
    assert response.status_code == 403

    # If we give alice edit permission, it should only fail if the folder is read-only
    permissions.grant_for_user(user_alice, "edit")
    response = api_client.patch(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest1.id}),
        {"filename": new_filename},
    )
    assert response.status_code == (403 if read_only else 200)
    assert Manifest.objects.get(pk=manifest1.pk).filename == (
        old_filename if read_only else new_filename
    )

    # Check that modifying other fields always fails
    response = api_client.patch(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest1.id}),
        {"confirmed_at": "2022-02-02"},
    )
    assert response.status_code == (403 if read_only else 400)

    # We make a new folder for which alice has "view" access
    permissions = PermissionSet.objects.create()
    permissions.grant_for_user(user_alice, "view")
    folder2 = ManifestSet.objects.create(permissions=permissions, read_only=read_only2)

    # Alice should not be able to move the file to that folder
    response = api_client.patch(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest1.id}),
        {"folder": get_api_url(folder2, response.wsgi_request)},
    )
    assert response.status_code == 403

    # Alice should be able to move the file only if she has "edit" access
    permissions.grant_for_user(user_alice, "edit")
    response = api_client.patch(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest1.id}),
        {"folder": get_api_url(folder2, response.wsgi_request)},
    )
    assert response.status_code == (403 if read_only or read_only2 else 200)

    # Check that the files appear to have moved
    assert folder.files.count() == (2 if read_only or read_only2 else 1)
    assert folder2.files.count() == (0 if read_only or read_only2 else 1)


@pytest.mark.django_db
@pytest.mark.parametrize("read_only", [True, False])
def test_create_file(api_client, user_alice, read_only, handle_usage_statistics):
    permissions = PermissionSet.objects.create()
    permissions.grant_for_user(user_alice, "view")
    folder = ManifestSet.objects.create(permissions=permissions, read_only=read_only)

    filename = "my_created_file.testing"

    response = api_client.get(
        reverse("files:folder-api-detail", kwargs={"pk": folder.id})  # list_manifests - function-based view
    )
    # User is not logged in, should get 401
    # FIXME - Currently topobank allows anonymous user to call this endpoint if it is a read request so the
    #  authentication is not enforced. This results in 404 because the folder is not visible to anonymous
    #  users. We should enforce authentication and return 401 for unauthenticated users.
    assert response.status_code == 404

    # Try creating a file - no permission
    response = api_client.post(
        reverse("files:manifest-api-list"),  # FileManifestViewSet
        {
            "filename": filename,
            "folder": get_api_url(folder, response.wsgi_request),
        },
    )
    # FIXME - User is not logged in, should get 401 - see comment above
    # This one returns 403 because the POST endpoint enforces authentication
    # but because of settings, the authentication layers do not return the 401 status code
    # Instead, the permission check in the view returns 403 because the anonymous user has no access
    assert response.status_code == 403

    # Login user
    api_client.force_login(user_alice)

    # Try creating file without folder - show always fail
    response = api_client.post(
        reverse("files:manifest-api-list"),
        {"filename": filename},
    )
    assert response.status_code == 400, response.status_code

    # Try creating file - should always fail because alice has view permission
    response = api_client.post(
        reverse("files:manifest-api-list"),
        {
            "filename": filename,
            "note": "Left by a viewer",
            "folder": get_api_url(folder, response.wsgi_request),
        },
    )
    assert response.status_code == 403
    assert Manifest.objects.count() == 0

    # If we give alice edit permission, it should only fail if the folder is
    # read-only
    permissions.grant_for_user(user_alice, "edit")
    response = api_client.post(
        reverse("files:manifest-api-list"),
        {
            "filename": filename,
            "folder": get_api_url(folder, response.wsgi_request),
        },
    )
    assert response.status_code == (403 if read_only else 201)
    assert Manifest.objects.count() == (0 if read_only else 1)
    if not read_only:
        # What a user adds to a folder is an attachment
        assert Manifest.objects.get().kind == "att"
        assert response.data["kind"] == "att"


@pytest.mark.django_db
def test_attachment_can_be_renamed_and_annotated(api_client, user_alice):
    folder = ManifestSetFactory(user=user_alice, read_only=False)
    manifest = ManifestFactory(folder=folder)
    url = reverse("files:manifest-api-detail", kwargs={"pk": manifest.id})
    api_client.force_login(user_alice)

    response = api_client.patch(
        url, {"filename": "spec sheet.pdf", "note": "From the supplier"}
    )
    assert response.status_code == 200, response.content
    manifest.refresh_from_db()
    assert manifest.filename == "spec sheet.pdf"
    assert manifest.note == "From the supplier"
    assert response.data["note"] == "From the supplier"
    assert response.data["size"] == manifest.size_bytes


@pytest.mark.django_db
@pytest.mark.parametrize("filename", ["a/b.txt", "..", "   ", "a\\b.txt"])
def test_attachment_name_cannot_be_a_path(api_client, user_alice, filename):
    folder = ManifestSetFactory(user=user_alice, read_only=False)
    manifest = ManifestFactory(folder=folder)
    api_client.force_login(user_alice)
    response = api_client.patch(
        reverse("files:manifest-api-detail", kwargs={"pk": manifest.id}),
        {"filename": filename},
    )
    assert response.status_code == 400
    manifest.refresh_from_db()
    assert manifest.filename != filename


@pytest.mark.django_db
@pytest.mark.parametrize(
    "view_name", ["files:manifest-api-detail", "files:manifest-v2-detail"]
)
def test_attachment_name_is_unique_in_its_folder(api_client, user_alice, view_name):
    folder = ManifestSetFactory(user=user_alice, read_only=False)
    manifest1 = ManifestFactory(folder=folder)
    manifest2 = ManifestFactory(folder=folder)
    old_filename = manifest2.filename
    api_client.force_login(user_alice)
    response = api_client.patch(
        reverse(view_name, kwargs={"pk": manifest2.id}),
        {"filename": manifest1.filename},
    )
    assert response.status_code == 400, response.content
    manifest2.refresh_from_db()
    assert manifest2.filename == old_filename


@pytest.mark.django_db
@pytest.mark.parametrize("version", ["v1", "v2"])
def test_name_taken_while_a_rename_is_on_its_way(rf, user_alice, version):
    """Another request takes the name after this one was validated: the
    database refuses the rename, and the client is told why."""
    from rest_framework.exceptions import ValidationError

    from topobank_rest_api.files.serializers import ManifestSerializer
    from topobank_rest_api.files.v2.serializers import ManifestV2Serializer

    folder = ManifestSetFactory(user=user_alice, read_only=False)
    other = ManifestFactory(folder=folder)
    taken = other.filename
    Manifest.objects.filter(pk=other.pk).update(filename="other.txt")
    manifest = ManifestFactory(folder=folder)
    old_filename = manifest.filename
    request = rf.patch("/")
    request.user = user_alice
    serializer_class = ManifestSerializer if version == "v1" else ManifestV2Serializer
    serializer = serializer_class(
        manifest,
        data={"filename": taken},
        partial=True,
        context={"request": request},
    )
    assert serializer.is_valid(), serializer.errors

    # The other request takes the name
    Manifest.objects.filter(pk=other.pk).update(filename=taken)

    with pytest.raises(ValidationError) as exc_info:
        serializer.save()
    assert "filename" in exc_info.value.detail
    manifest.refresh_from_db()
    assert manifest.filename == old_filename


@pytest.mark.django_db
def test_v2_create_file_in_folder_by_id(api_client, user_alice):
    folder = ManifestSetFactory(user=user_alice, read_only=False)
    api_client.force_login(user_alice)
    for folder_ref in [folder.id, {"id": folder.id}]:
        Manifest.objects.all().delete()
        response = api_client.post(
            reverse("files:manifest-v2-list"),
            {"filename": "notes.txt", "folder": folder_ref},
            format="json",
        )
        assert response.status_code == 201, response.content
        assert Manifest.objects.get().folder == folder


@pytest.mark.django_db
@pytest.mark.parametrize("read_only", [True, False])
def test_v2_create_file_in_folder(api_client, user_alice, read_only):
    permissions = PermissionSet.objects.create()
    permissions.grant_for_user(user_alice, "view")
    folder = ManifestSet.objects.create(permissions=permissions, read_only=read_only)
    api_client.force_login(user_alice)
    data = {
        "filename": "notes.txt",
        "folder": f"http://testserver/files/folder/{folder.id}/",
    }

    # View access to the folder is not enough to add a file to it
    response = api_client.post(reverse("files:manifest-v2-list"), data)
    assert response.status_code == 400, response.content
    assert "folder" in response.data
    assert Manifest.objects.count() == 0

    # With edit access, it only fails if the folder is read-only
    permissions.grant_for_user(user_alice, "edit")
    response = api_client.post(reverse("files:manifest-v2-list"), data)
    assert response.status_code == (400 if read_only else 201), response.content
    assert Manifest.objects.count() == (0 if read_only else 1)
    if not read_only:
        manifest = Manifest.objects.get()
        assert manifest.folder == folder
        assert manifest.permissions == folder.permissions
        # What a user adds to a folder is an attachment
        assert manifest.kind == "att"
        assert response.data["folder"]["id"] == folder.id

        # The name is now taken in that folder
        response = api_client.post(reverse("files:manifest-v2-list"), data)
        assert response.status_code == 400, response.content


@pytest.mark.django_db
def test_note_can_be_changed_under_a_name_that_is_a_path(api_client, user_alice):
    """Names from before the check are refused only when the file is renamed."""
    folder = ManifestSetFactory(user=user_alice, read_only=False)
    manifest = ManifestFactory(folder=folder)
    Manifest.objects.filter(pk=manifest.pk).update(filename="old/name.txt")
    url = reverse("files:manifest-api-detail", kwargs={"pk": manifest.id})
    api_client.force_login(user_alice)

    response = api_client.patch(
        url, {"filename": "old/name.txt", "note": "Kept its name"}
    )
    assert response.status_code == 200, response.content
    manifest.refresh_from_db()
    assert manifest.filename == "old/name.txt"
    assert manifest.note == "Kept its name"

    response = api_client.patch(url, {"filename": "other/name.txt"})
    assert response.status_code == 400


@pytest.mark.django_db
@pytest.mark.parametrize("filename", ["a/b.txt", "..", "   ", "a\\b.txt"])
def test_v2_manifest_name_cannot_be_a_path(api_client, user_alice, filename):
    folder = ManifestSetFactory(user=user_alice, read_only=False)
    manifest = ManifestFactory(folder=folder)
    api_client.force_login(user_alice)

    # ...when a manifest is renamed
    response = api_client.patch(
        reverse("files:manifest-v2-detail", kwargs={"pk": manifest.id}),
        {"filename": filename},
    )
    assert response.status_code == 400, response.content
    manifest.refresh_from_db()
    assert manifest.filename != filename

    # ...and when one is created
    response = api_client.post(
        reverse("files:manifest-v2-list"), {"filename": filename}
    )
    assert response.status_code == 400, response.content
    assert Manifest.objects.count() == 1


@pytest.mark.django_db
def test_v2_manifest_can_be_created_without_folder(api_client, user_alice):
    api_client.force_login(user_alice)
    response = api_client.post(
        reverse("files:manifest-v2-list"), {"filename": "notes.txt"}
    )
    assert response.status_code == 201, response.content
    manifest = Manifest.objects.get()
    assert manifest.filename == "notes.txt"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "view_name", ["files:manifest-api-list", "files:manifest-v2-list"]
)
def test_create_file_does_not_tell_about_a_private_folder(
    api_client, user_alice, user_bob, view_name
):
    """A folder of someone else answers like a folder that does not exist,
    whether or not it has a file of the name."""
    folder = ManifestSetFactory(user=user_bob, read_only=False)
    manifest = ManifestFactory(folder=folder)
    api_client.force_login(user_alice)

    def post(filename, folder_id):
        response = api_client.post(
            reverse(view_name),
            {
                "filename": filename,
                "folder": f"http://testserver/files/folder/{folder_id}/",
            },
        )
        return response.status_code, response.content

    missing = post("new.txt", folder.id + 1000)
    assert missing[0] == 400
    for filename in [manifest.filename, "new.txt"]:
        status, content = post(filename, folder.id)
        assert status == 400
        assert content == missing[1].replace(
            str(folder.id + 1000).encode(), str(folder.id).encode()
        )
    assert Manifest.objects.count() == 1


def test_list_folder(api_client, user_alice):
    folder = ManifestSetFactory(user=user_alice, read_only=False)
    manifest1 = ManifestFactory(folder=folder)
    manifest2 = ManifestFactory(folder=folder)

    api_client.force_login(user_alice)

    response = api_client.get(
        reverse("files:folder-api-detail", kwargs={"pk": folder.id})
    )

    d = response.data
    del d[manifest1.filename]["file"]
    del d[manifest2.filename]["file"]

    assert_dict_equal(
        d,
        {
            manifest1.filename: {
                "id": manifest1.id,
                "url": f"http://testserver/files/manifest/{manifest1.id}/",
                "filename": manifest1.filename,
                "folder": f"http://testserver/files/folder/{folder.id}/",
                "kind": "N/A",
                "size": manifest1.size_bytes,
                "note": "",
                "created": manifest1.created_at.astimezone().isoformat(),
                "updated": manifest1.updated_at.astimezone().isoformat(),
                "uploaded_by": None,
                "upload_confirmed": manifest1.confirmed_at.astimezone().isoformat(),
                "upload_instructions": None,
            },
            manifest2.filename: {
                "id": manifest2.id,
                "url": f"http://testserver/files/manifest/{manifest2.id}/",
                "filename": manifest2.filename,
                "folder": f"http://testserver/files/folder/{folder.id}/",
                "kind": "N/A",
                "size": manifest2.size_bytes,
                "note": "",
                "created": manifest2.created_at.astimezone().isoformat(),
                "updated": manifest2.updated_at.astimezone().isoformat(),
                "uploaded_by": None,
                "upload_confirmed": manifest2.confirmed_at.astimezone().isoformat(),
                "upload_instructions": None,
            },
        },
    )


#
# Uploads that go straight to storage: nobody tells the server that the file has
# arrived, so the API looks for it when a client asks about the manifest.
#


def _arrive_in_storage(manifest, content=b"1 2\n3 4\n"):
    """Put a file where a direct-to-storage upload of this manifest lands."""
    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage

    default_storage.save(manifest.generate_storage_path(), ContentFile(content))


@pytest.fixture
def pending_manifest(user_alice):
    permissions = PermissionSet.objects.create()
    permissions.grant_for_user(user_alice, "full")
    folder = ManifestSet.objects.create(permissions=permissions)
    return Manifest.objects.create(
        filename="arrives.txt",
        permissions=permissions,
        folder=folder,
        created_by=user_alice,
        kind="raw",
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "view_name", ["files:manifest-api-detail", "files:manifest-v2-detail"]
)
def test_manifest_detail_confirms_an_arrived_upload(
    api_client, user_alice, pending_manifest, view_name
):
    api_client.force_login(user_alice)
    url = reverse(view_name, kwargs={"pk": pending_manifest.id})

    # Nothing has arrived: the client is told how to upload
    response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert response.data["file"] is None
    assert response.data["upload_instructions"] is not None
    assert not Manifest.objects.get(id=pending_manifest.id).file

    _arrive_in_storage(pending_manifest)

    # The file is there: the same request now reports it, in every field
    response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert response.data["file"] is not None
    assert response.data["upload_instructions"] is None
    confirmed = "upload_confirmed" if "upload_confirmed" in response.data \
        else "confirmed_at"
    assert response.data[confirmed] is not None

    manifest = Manifest.objects.get(id=pending_manifest.id)
    assert manifest.file
    assert manifest.confirmed_at is not None


@pytest.mark.django_db
def test_folder_listing_confirms_an_arrived_upload(
    api_client, user_alice, pending_manifest
):
    api_client.force_login(user_alice)
    _arrive_in_storage(pending_manifest)

    response = api_client.get(
        reverse("files:folder-api-detail", kwargs={"pk": pending_manifest.folder.id})
    )
    assert response.status_code == 200, response.content
    listed = response.data["arrives.txt"]
    assert listed["file"] is not None
    assert listed["upload_instructions"] is None
    assert Manifest.objects.get(id=pending_manifest.id).file


@pytest.mark.django_db
def test_measurement_detail_confirms_its_arrived_data_file(
    api_client, user_alice, django_capture_on_commit_callbacks, handle_usage_statistics
):
    """The data file is nested in the measurement, which is what a client polls
    while it waits for its upload to be picked up."""
    from topobank.manager.models import Topography
    from topobank.testing.factories import SurfaceFactory

    surface = SurfaceFactory(created_by=user_alice)
    api_client.force_login(user_alice)
    response = api_client.post(
        reverse("manager:topography-api-list"),
        {
            "surface": reverse("manager:surface-api-detail", kwargs={"pk": surface.id}),
            "name": "dektak-1.csv",
        },
    )
    assert response.status_code == 201, response.content
    assert response.data["datafile"]["upload_instructions"] is not None
    topography = Topography.objects.get(id=response.data["id"])

    with open(f"{FIXTURE_DATA_DIR}/dektak-1.csv", "rb") as f:
        _arrive_in_storage(topography.datafile, f.read())

    url = reverse("manager:topography-api-detail", kwargs={"pk": topography.id})
    with django_capture_on_commit_callbacks(execute=True):
        response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert response.data["datafile"]["file"] is not None
    assert response.data["datafile"]["upload_instructions"] is None

    # ...and the confirmed upload is processed
    response = api_client.get(url)
    assert response.data["task_state"] == "su", response.data


@pytest.mark.django_db
@pytest.mark.parametrize(
    "view_name", ["files:manifest-api-detail", "files:manifest-v2-detail"]
)
def test_rename_waits_for_the_upload(
    api_client, user_alice, pending_manifest, view_name
):
    """The upload arrives under the name the manifest had when it was created,
    so the manifest keeps that name until the file is recorded."""
    # A file can be renamed only in a folder that can be written to
    ManifestSet.objects.filter(pk=pending_manifest.folder.pk).update(read_only=False)
    api_client.force_login(user_alice)
    url = reverse(view_name, kwargs={"pk": pending_manifest.id})

    # Nothing has arrived: under a new name the upload would never be found
    response = api_client.patch(url, {"filename": "renamed.txt"})
    assert response.status_code == 400, response.content
    assert "filename" in response.data
    assert Manifest.objects.get(id=pending_manifest.id).filename == "arrives.txt"

    stored_at = pending_manifest.generate_storage_path()
    _arrive_in_storage(pending_manifest)

    # A rename that is refused leaves the manifest as it was
    response = api_client.patch(url, {"filename": "a/b.txt"})
    assert response.status_code == 400, response.content
    assert not Manifest.objects.get(id=pending_manifest.id).file

    # The file is there, and no one has asked about the manifest since: the
    # rename records it, under the name it was uploaded with
    response = api_client.patch(url, {"filename": "renamed.txt"})
    assert response.status_code == 200, response.content
    assert response.data["filename"] == "renamed.txt"
    assert response.data["file"] is not None
    assert response.data["upload_instructions"] is None

    manifest = Manifest.objects.get(id=pending_manifest.id)
    assert manifest.filename == "renamed.txt"
    assert manifest.file.name == stored_at
    assert manifest.confirmed_at is not None
