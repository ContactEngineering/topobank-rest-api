from django.contrib.postgres.search import SearchQuery
from django.db.models import F, Func, OuterRef, Q, Subquery, TextField
from django.db.models.functions import Coalesce, Greatest
from rest_framework.exceptions import ParseError, PermissionDenied
from topobank.manager.models import Surface

ORDER_BY_FILTER_CHOICES = {"name": "name", "date": "-created_at"}
SHARING_STATUS_FILTER_CHOICES = set(["all", "own", "others", "published"])
# The groups of the dataset list, of which `sharing_status` can name several,
# separated by commas. Unlike the choices above they overlap: a dataset a user
# published is theirs and public.
SHARING_GROUP_CHOICES = set(["mine", "shared", "public"])


# v1 filter
def filter_by_search_term(request, qs):
    """Filter queryset for a given search term.

    Searches the precomputed search document (`Surface.search_vector`, backed
    by a GIN index), which contains the dataset's name, description, creator,
    tags and the same fields of its measurements. The search term is
    interpreted in 'websearch' manner: phrases are combined by "AND",
    expressions and quotes are allowed. See
    https://docs.djangoproject.com/en/stable/ref/contrib/postgres/search/
    for details.

    Parameters
    ----------
    request
        Request instance; the search term is taken from the `search` query
        parameter.
    qs : QuerySet
        QuerySet which should be additionally filtered by a search term.

    Returns
    -------
    Filtered query set.
    """
    search_term = request.GET.get("search", default="")
    if not search_term:
        return qs
    return qs.filter(
        search_vector=SearchQuery(
            search_term, config="english", search_type="websearch"
        )
    )


def exclude_published(qs):
    """Leave out published datasets.

    Every published version is a copy of a dataset, listed on its own.
    """
    if hasattr(Surface, "publication"):
        # Only present when the publication plugin is installed
        qs = qs.exclude(publication__isnull=False)
    return qs


def own_surfaces(user, qs=None):
    """The datasets of a user: those they created, without published versions."""
    if qs is None:
        qs = Surface.objects.for_user(user)
    return exclude_published(qs.filter(created_by=user))


def surfaces_shared_with(user, qs=None):
    """The datasets others gave a user access to, without published versions,
    which everybody can see."""
    if qs is None:
        qs = Surface.objects.for_user(user)
    return exclude_published(qs.exclude(created_by=user))


def filter_by_sharing_groups(user, qs, groups):
    """The datasets in any of `groups`, a union.

    - ``mine``: created by the user, published or not;
    - ``shared``: created by others, not published, and accessible to the user;
    - ``public``: published.

    `qs` is expected to be limited to what the user can see.
    """
    has_publications = hasattr(Surface, "publication")
    published = Q(publication__isnull=False) if has_publications else None
    union = Q(pk__in=[])  # Matches nothing
    if user.is_authenticated:
        # A visitor who is not signed in owns nothing and has nothing shared
        if "mine" in groups:
            union |= Q(created_by=user)
        if "shared" in groups:
            shared = ~Q(created_by=user)
            if has_publications:
                shared &= ~published
            union |= shared
    if "public" in groups and has_publications:
        union |= published
    return qs.filter(union)


def dataset_date():
    """The one date of a dataset, by which a list orders it: when it was
    published, or else the later of when it was created and last modified.

    A published dataset is a copy made at that moment and cannot change, so its
    other dates say nothing more. For the others the two dates are not kept in
    order (an import can carry the date of creation), hence the later one.
    An expression to annotate with.
    """
    # PostgreSQL's GREATEST ignores a date that is not set
    latest = Greatest(F("created_at"), F("updated_at"))
    if hasattr(Surface, "publication"):
        # Only present when the publication plugin is installed
        return Coalesce(F("publication__datetime"), latest)
    return latest


# v1 filter
def filter_by_sharing_status(request, qs):
    sharing_status = request.GET.get("sharing_status", default="all")
    if sharing_status not in SHARING_STATUS_FILTER_CHOICES:
        groups = set(group.strip() for group in sharing_status.split(","))
        if groups <= SHARING_GROUP_CHOICES:
            return filter_by_sharing_groups(request.user, qs, groups)
        raise ParseError(f"Cannot filter for sharing status '{sharing_status}'.")
    if not request.user.is_authenticated and sharing_status in ("own", "others"):
        # A visitor who is not signed in owns nothing and has nothing shared
        # with them; they only see published datasets (ce-ui#308)
        return qs.none()
    if sharing_status == "own":
        qs = own_surfaces(request.user, qs)
    elif sharing_status == "others":
        qs = surfaces_shared_with(request.user, qs)
    elif sharing_status == "published":
        if hasattr(Surface, "publication"):
            qs = qs.filter(publication__isnull=False)
        else:
            qs = Surface.objects.none()
    elif sharing_status == "all":
        pass
    else:
        raise PermissionDenied(f"Cannot filter for sharing status '{sharing_status}'.")
    return qs


class AuthorNames(Func):
    """The full names in the author list of a publication, one per line.

    Only the names: the list also has affiliations and ORCID iDs, which a search
    for an author must not match.
    """

    template = (
        "(SELECT string_agg("
        "concat_ws(' ', author->>'first_name', author->>'last_name'), chr(10)) "
        "FROM jsonb_path_query(%(expressions)s, '$[*]') AS author)"
    )
    output_field = TextField()


# v1 and v2 filter
def filter_by_author(request, qs):
    """Filter queryset by the name of an author.

    The authors of a dataset are the user who created it and, once it is
    published, the people in the author list of the publication, who need not
    have an account. Each `author` query parameter is matched case-insensitively
    as a substring of a full name; multiple parameters must all match (AND), but
    can match different authors.
    """
    authors = [author for author in request.query_params.getlist("author") if author]
    if not authors:
        return qs
    # The author list only exists when the publication plugin is installed
    has_publications = hasattr(Surface, "publication")
    if has_publications:
        qs = qs.alias(_author_names=AuthorNames("publication__authors_json"))
    for author in authors:
        match = Q(created_by__name__icontains=author)
        if has_publications:
            match |= Q(_author_names__icontains=author)
        qs = qs.filter(match)
    return qs


# v1 filter
def filter_by_name(request, qs):
    """Filter queryset by (part of) the digital surface twin's name.

    Each `name` query parameter is matched case-insensitively as a substring;
    multiple parameters must all match (AND).
    """
    for name in request.query_params.getlist("name"):
        if name:
            qs = qs.filter(name__icontains=name)
    return qs


# v1 filter
def filter_by_tag(request, qs):
    tags = request.query_params.getlist("tag")
    tag_startswith = request.query_params.get("tag_startswith", None)
    if len(tags) > 0:
        if tag_startswith is not None:
            raise ParseError(
                "Please specify either `tag` or `tag_startswith`, not both."
            )
        # Multiple tags must all match (AND); an empty value selects untagged
        # datasets (legacy behavior of the single `tag` parameter).
        for tag in tags:
            if tag:
                qs = qs.filter(tags__name=tag)
            else:
                qs = qs.filter(tags=None)
    elif tag_startswith is not None:
        if tag_startswith:
            qs = (
                qs.filter(
                    Q(tags__name=tag_startswith)
                    | Q(tags__name__startswith=tag_startswith.rstrip("/") + "/")
                )
                .order_by("id")
                .distinct("id")
            )
        else:
            raise ParseError("`tag_startswith` cannot be empty.")
    return qs


# v1 filter
def filter_to_latest_version(request, qs):
    """Collapse the published versions of a dataset to its latest version.

    Publishing creates a new `Surface`, so every version of a dataset is a row of
    its own. Ordered by date or by name they end up scattered through the list:
    searching for a dataset returns one hit near the top and another far down,
    with the same name and nothing but a small note to tell them apart, and most
    people click the first one they find (see ContactEngineering/ce-ui#38). Only
    the latest version is listed; the others are reachable from its detail page.

    Left alone are unpublished datasets — a work in progress is nobody's older
    version — and publications that do not record an original, which cannot be
    grouped. Every version of a dataset is public, so this never hides a version
    the user would otherwise have been able to see.
    """
    if not hasattr(Surface, "publication"):
        # The publication plugin is not installed, so there are no versions.
        return qs
    latest_of_group = (
        Surface.objects.filter(
            publication__original_surface=OuterRef("publication__original_surface")
        )
        .order_by("-publication__version")
        .values("pk")[:1]
    )
    return qs.annotate(_latest_of_group=Subquery(latest_of_group)).filter(
        Q(publication__isnull=True)
        | Q(publication__original_surface__isnull=True)
        | Q(pk=F("_latest_of_group"))
    )


# v1 filter
def order_results(request, qs):
    order_by = request.GET.get("order_by", default="date")
    if order_by not in ORDER_BY_FILTER_CHOICES:
        raise ParseError(f"Cannot order by '{order_by}'.")
    qs = Surface.objects.filter(pk__in=Subquery(qs.values("pk"))).order_by(
        ORDER_BY_FILTER_CHOICES[order_by]
    )
    return qs


# v1 filter
def filter_surfaces(request, qs):
    """Return queryset with surfaces matching all filter criteria.

    Surfaces should be
    - readable by the current user
    - filtered by sharing status
    - filtered by search expression, if given
    - collapsed to the latest version of each published dataset

    Parameters
    ----------
    request
        Request instance

    Returns
    -------
        Filtered queryset of surfaces
    """
    filters = [
        filter_by_tag,
        filter_by_author,
        filter_by_name,
        filter_by_sharing_status,
        filter_by_search_term,
        filter_to_latest_version,
        order_results,
    ]

    for filter in filters:
        qs = filter(request, qs)

    return qs
