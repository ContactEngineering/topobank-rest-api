import logging

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.storage import default_storage
from django.urls import reverse as django_reverse
from rest_framework.reverse import reverse
from topobank.files.upload import get_upload_instructions as get_presigned_post
from topobank.files.utils import USER_UPLOAD_KINDS
from topobank.settings import defaults

_log = logging.getLogger(__name__)


def storage_is_object_store() -> bool:
    """Whether the default storage is an object store that clients upload to
    directly, with presigned requests. Otherwise files are uploaded through
    this app.

    Asks the storage, as topobank does: a filesystem has no bucket.
    """
    return hasattr(default_storage, "bucket")


def get_upload_instructions(manifest, expire=None, method=None):
    """How a client uploads the file of `manifest`, or None if it may not.

    Only files that users upload (measurements, attachments) get instructions;
    files the system writes are never uploaded by a client.

    To an object store the upload is a presigned request. A POST carries a
    policy, so storage itself refuses a file over the size ceiling of its kind
    and pins the stored content type (`topobank.files.upload`). A PUT cannot
    carry one: its content type is pinned by the signature and its size is
    checked when the upload is confirmed, where an oversized file is deleted.
    Without an object store the file is posted to this app, which checks it.
    """
    if manifest.kind not in USER_UPLOAD_KINDS:
        return None
    if method is None:
        method = settings.UPLOAD_METHOD

    if storage_is_object_store():
        if method == "POST":
            return get_presigned_post(manifest, expire=expire)
        elif method == "PUT":
            try:
                # The key as the storage names it; `default_storage.path` is
                # not available on an object store
                storage_path = default_storage._normalize_name(
                    manifest.generate_storage_path()
                )
            except SuspiciousFileOperation:
                # This happens after migrations, when the file name is not yet set
                _log.info(
                    f"Manifest {manifest.id} has no file associated with it, and the "
                    f"filename '{manifest.filename}' appears invalid. Cannot generate "
                    "upload instructions."
                )
                return None
            upload_instructions = {
                "method": "PUT",
                "url": default_storage.bucket.meta.client.generate_presigned_url(
                    ClientMethod="put_object",
                    Params={
                        "Bucket": settings.AWS_STORAGE_BUCKET_NAME,
                        "Key": storage_path,
                        # ContentType must match content type of put request
                        "ContentType": "binary/octet-stream",
                    },
                    ExpiresIn=expire
                    or getattr(
                        settings,
                        "TOPOBANK_UPLOAD_EXPIRE_SECONDS",
                        defaults.TOPOBANK_UPLOAD_EXPIRE_SECONDS,
                    ),
                ),
            }
        else:
            raise RuntimeError(f"Unknown upload method: {method}")
    else:
        if method != "POST":
            raise RuntimeError("Only POST uploads are supported without S3")
        upload_instructions = {
            "method": "POST",
            "url": django_reverse(
                "files:upload-direct-local", kwargs=dict(manifest_id=manifest.id)
            ),
            "fields": {},
        }
    return upload_instructions


def get_api_url(obj, request=None):
    """
    Return the API endpoint URL for a given topobank model instance.
    """
    model_name = obj.__class__.__name__

    if model_name == "Tag":
        return reverse("manager:tag-api-detail", kwargs=dict(name=obj.name), request=request)
    elif model_name == "Surface":
        return reverse("manager:surface-api-detail", kwargs=dict(pk=obj.pk), request=request)
    elif model_name == "Topography":
        return reverse("manager:topography-api-detail", kwargs=dict(pk=obj.pk), request=request)
    elif model_name == "Manifest":
        return reverse("files:manifest-api-detail", kwargs={"pk": obj.pk}, request=request)
    elif model_name == "ManifestSet":
        return reverse("files:folder-api-detail", kwargs={"pk": obj.pk}, request=request)
    elif model_name == "WorkflowResult":
        return reverse("analysis:result-detail", kwargs=dict(pk=obj.id), request=request)
    elif model_name == "ZipArchive":
        return reverse("manager:zip-container-v2-detail", kwargs=dict(pk=obj.id), request=request)
    elif model_name == "User":
        return reverse("users:user-v1-detail", kwargs={"pk": obj.pk}, request=request)

    raise NotImplementedError(f"API URL for model {model_name} is not implemented.")
