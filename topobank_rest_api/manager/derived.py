"""
The files that processing derived from a measurement's data file.

All of them lie in the measurement's `derived` folder, under names fixed by the
processing steps that write them: `squeezed.nc`, `thumbnail.<format>`, the deep
zoom images `dzi.json` and `dzi_files/...`, and whatever else the deployment's
steps write. The API keeps serving the thumbnail, the squeezed datafile and the
deep zoom folder as fields of their own; this module looks them up in the folder
by name.
"""

from django.db.models import Prefetch, Q
from rest_framework import serializers
from rest_framework.relations import PKOnlyObject
from topobank.files.models import Manifest
from topobank_file_processing.files import (
    DEEPZOOM_FILENAME,
    SQUEEZED_FILENAME,
    THUMBNAIL_STEM,
)

from ..supplib.serializers import ManifestField, ModelRelatedField

#: Attribute under which `prefetch_derived_files` stores the named files on each
#: derived folder
_PREFETCHED = "_named_derived_files"
#: Attribute under which `derived_files` caches its result on a measurement
_CACHED = "_derived_files_by_name"


def _named_files():
    """The files of a derived folder that the API serves as fields of their own
    (the deep zoom tiles are not among them)."""
    return Manifest.objects.filter(
        Q(filename=SQUEEZED_FILENAME)
        | Q(filename__startswith=f"{THUMBNAIL_STEM}.")
        | Q(filename=DEEPZOOM_FILENAME)
    )


def prefetch_derived_files(lookup: str = "derived") -> Prefetch:
    """Prefetch the files that `derived_files` looks up, for the derived folders
    at `lookup` (e.g. `topography_set__derived`).

    The folders themselves should be loaded with the measurements
    (`select_related("derived")`), so that this costs a single query.
    """
    return Prefetch(f"{lookup}__files", queryset=_named_files(), to_attr=_PREFETCHED)


def derived_files(topography) -> dict[str, Manifest]:
    """The thumbnail, squeezed datafile and deep zoom descriptor of `topography`
    that exist, by file name.

    Uses the files `prefetch_derived_files` loaded, if it did; otherwise queries
    once per measurement.
    """
    folder_id = topography.derived_id
    # Cached per folder: processing replaces the folder as a whole
    cached_folder_id, by_name = getattr(topography, _CACHED, (None, None))
    if by_name is not None and cached_folder_id == folder_id:
        return by_name
    if folder_id is None:
        files = []
    else:
        folder = topography._state.fields_cache.get("derived")
        files = getattr(folder, _PREFETCHED, None)
        if files is None or folder.pk != folder_id:
            files = _named_files().filter(folder_id=folder_id)
    by_name = {manifest.filename: manifest for manifest in files}
    setattr(topography, _CACHED, (folder_id, by_name))
    return by_name


def squeezed_datafile(topography) -> Manifest | None:
    """The squeezed datafile (`squeezed.nc`) of `topography`, or None."""
    return derived_files(topography).get(SQUEEZED_FILENAME)


def thumbnail(topography) -> Manifest | None:
    """The thumbnail (`thumbnail.<format>`) of `topography`, or None."""
    files = derived_files(topography)
    return next(
        (
            files[filename]
            for filename in sorted(files)
            if filename.startswith(f"{THUMBNAIL_STEM}.")
        ),
        None,
    )


def deepzoom(topography) -> PKOnlyObject | None:
    """The folder of the deep zoom images of `topography` (its derived folder,
    if that holds `dzi.json`), or None. Only its primary key is set."""
    if DEEPZOOM_FILENAME not in derived_files(topography):
        return None
    return PKOnlyObject(pk=topography.derived_id)


class DerivedFileMixin:
    """Mixin for a read-only serializer field whose value is looked up in the
    measurement's derived folder by `lookup(topography)`. The value is None
    when the file is not there, so the field is nullable."""

    def __init__(self, *args, lookup, **kwargs):
        self.lookup = lookup
        kwargs["read_only"] = True
        kwargs["allow_null"] = True
        super().__init__(*args, **kwargs)

    def get_attribute(self, instance):
        return self.lookup(instance)


class DerivedHyperlinkedRelatedField(
    DerivedFileMixin, serializers.HyperlinkedRelatedField
):
    """A link (v1) to a folder or file in the measurement's derived folder."""


class DerivedModelRelatedField(DerivedFileMixin, ModelRelatedField):
    """A link (v2) to a folder in the measurement's derived folder."""


class DerivedManifestField(DerivedFileMixin, ManifestField):
    """A link (v2) to a file in the measurement's derived folder."""
