from django.conf import settings
from django.urls import path
from rest_framework.routers import DefaultRouter, SimpleRouter

from . import views
from .v2 import views as v2_views

app_name = "files"

router = DefaultRouter() if settings.DEBUG else SimpleRouter()
router.register(r"manifest", views.FileManifestViewSet, basename="manifest-api")
router.register(r"v2/manifest", v2_views.FileManifestViewSet, basename="manifest-v2")

urlpatterns = router.urls
urlpatterns += [
    # This route should be renamed, but it is v1. This is a list of manifests in a folder.
    path("folder/<int:pk>/", view=views.list_manifests, name="folder-api-detail")
]

urlpatterns += [
    # Uploads through this app, for storage that cannot be presigned against;
    # the view refuses them when it can (see `storage_is_object_store`)
    path(
        "upload/local/<int:manifest_id>/",
        view=views.upload_local,
        name="upload-direct-local",
    )
]
