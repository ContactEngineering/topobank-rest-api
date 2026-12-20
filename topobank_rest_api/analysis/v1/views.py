import json
import logging
from collections import defaultdict

import pydantic
from django.conf import settings
from django.db import transaction
from django.db.models import Case, Count, F, Max, Sum, Value, When
from django.http import Http404, HttpResponseBadRequest
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiTypes,
    extend_schema,
    extend_schema_view,
)
from pint import DimensionalityError, UndefinedUnitError, UnitRegistry
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.generics import get_object_or_404
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from topobank.analysis.models import Configuration, Workflow, WorkflowResult
from topobank.analysis.registry import get_implementation, get_workflow_names
from topobank.analysis.utils import filter_and_order_analyses
from topobank.files.cache import is_cacheable, read_contents
from topobank.files.models import Manifest
from topobank.manager.models import Surface, Topography
from topobank.manager.utils import demangle_content_type

from topobank_rest_api.analysis.display_units import (
    natural_display_units,
    series_extents,
)
from topobank_rest_api.analysis.permissions import WorkflowPermissions
from topobank_rest_api.utils import get_api_url

from ...files.serializers import ManifestSerializer
from ..serializers import (
    ConfigurationSerializer,
    ResultSerializer,
    WorkflowDetailSerializer,
    WorkflowListSerializer,
)
from .controller import AnalysisController

_log = logging.getLogger(__name__)

MAX_NUM_POINTS_FOR_SYMBOLS = (
    10000  # Don't show symbols if more than number of data points total
)
LINEWIDTH_FOR_SURFACE_AVERAGE = 4


class ConfigurationView(viewsets.GenericViewSet, mixins.RetrieveModelMixin):
    queryset = Configuration.objects.prefetch_related("versions")
    serializer_class = ConfigurationSerializer


class WorkflowView(
    viewsets.GenericViewSet, mixins.RetrieveModelMixin, mixins.ListModelMixin
):
    lookup_field = "name"
    lookup_value_regex = "[a-z0-9._-]+"
    serializer_class = WorkflowDetailSerializer
    permission_classes = [WorkflowPermissions]

    def get_serializer_class(self):
        if self.action == "list":
            return WorkflowListSerializer
        return super().get_serializer_class()

    def get_queryset(self):
        workflows = [Workflow(name=n) for n in sorted(get_workflow_names())]
        subject_type = self.request.query_params.get("subject_type", None)
        if subject_type is not None:
            subject_class = demangle_content_type(subject_type)
            workflows = [
                w
                for w in workflows
                if w.has_implementation(subject_class.model_class())
            ]
        return workflows

    def get_object(self):
        name = self.kwargs[self.lookup_field]
        if get_implementation(name=name) is None:
            raise Http404
        return Workflow(name=name)


@extend_schema_view(
    list=extend_schema(
        description="List all results for a given workflow.",
        parameters=[
            OpenApiParameter(
                name="workflow",
                type=str,
                description="The name of the workflow to filter results by.",
                required=False,
            ),
            OpenApiParameter(
                name="tag",
                type=str,
                description="The tag to filter results by.",
                required=False,
            ),
        ],
    )
)
class ResultView(
    viewsets.GenericViewSet, mixins.RetrieveModelMixin, mixins.DestroyModelMixin
):
    """Retrieve status of analysis (GET) and renew analysis (PUT)"""

    queryset = WorkflowResult.objects.select_related(
        "subject_tag",
        "subject_topography",
        "subject_surface",
    ).order_by("-task_start_time")
    serializer_class = ResultSerializer
    pagination_class = LimitOffsetPagination

    @transaction.non_atomic_requests
    def list(self, request, *args, **kwargs):
        try:
            controller = AnalysisController.from_request(request, **kwargs)
        except ValueError as exc:
            return HttpResponseBadRequest(content=str(exc))

        #
        # Trigger missing analyses
        #
        try:
            controller.trigger_missing_analyses()
        except pydantic.ValidationError as exc:
            # The kwargs that were provided do not match the function
            return HttpResponseBadRequest(content=str(exc))

        #
        # Get context from controller and return
        #
        context = controller.get_context(request=request)

        return Response(context)

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        """Renew existing analysis (PUT)."""
        analysis = self.get_object()
        analysis.authorize_user(request.user)
        if analysis.subject:
            new_analysis = analysis.submit_again()
            serializer = self.get_serializer(new_analysis)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        else:
            return Response(
                {"message": "Cannot renew named analysis"},
                status=status.HTTP_403_FORBIDDEN,
            )

    @transaction.atomic
    def perform_destroy(self, instance):
        return super().perform_destroy(instance)


@extend_schema(
    description="Get dependencies for a workflow result",
    parameters=[
        OpenApiParameter(
            name="workflow_id",
            type=int,
            location=OpenApiParameter.PATH,
            description="ID of the workflow result",
        ),
    ],
    request=None,
    responses=OpenApiTypes.OBJECT,
)
@api_view(["GET"])
@transaction.non_atomic_requests
def dependencies(request, workflow_id):
    analysis = get_object_or_404(WorkflowResult, pk=workflow_id)
    analysis.authorize_user(request.user)
    dependencies = {}
    for name, id in analysis.dependencies.items():
        try:
            dependencies[name] = get_api_url(WorkflowResult.objects.get(pk=id), request)
        except WorkflowResult.DoesNotExist:
            dependencies[name] = None
    return Response(dependencies)


@extend_schema(
    description="Get all pending workflow results for the current user",
    request=None,
    responses=ResultSerializer(many=True),
)
@api_view(["GET"])
@transaction.non_atomic_requests
def pending(request):
    queryset = WorkflowResult.objects.for_user(request.user).filter(
        task_state__in=[WorkflowResult.PENDING, WorkflowResult.STARTED]
    )
    pending_workflows = []
    for analysis in queryset:
        # We need to get actually state from `get_task_state`, which combines self
        # reported states and states from Celery.
        if analysis.get_task_state() in {
            WorkflowResult.PENDING,
            WorkflowResult.STARTED,
        }:
            pending_workflows += [analysis]
    return Response(
        ResultSerializer(
            pending_workflows, many=True, context={"request": request}
        ).data
    )


@extend_schema(
    parameters=[
        OpenApiParameter(
            name="name",
            type=str,
            location=OpenApiParameter.QUERY,
            description="Filter results by name (case-insensitive contains)",
            required=False,
        ),
    ],
    request=None,
    responses=ResultSerializer(many=True),
)
@api_view(["GET"])
@transaction.non_atomic_requests
def named_result(request):
    queryset = WorkflowResult.objects.for_user(request.user)
    name = request.query_params.get("name", None)
    if name is None:
        queryset = queryset.filter(name__isnull=False)
    else:
        queryset = queryset.filter(name__icontains=name)
    return Response(
        ResultSerializer(
            queryset.order_by("-task_start_time"),
            many=True,
            context={"request": request},
        ).data
    )


def _series_filename(entry, index):
    """The name of the file of a data series, from its entry in the result.
    An entry without it has its series in `series-<i>.json`, as `wrap_series`
    named them."""
    return entry.get("file") or f"series-{index}.json"


@extend_schema(
    description="Get series card view data for plotting workflow results",
    request=None,
    responses=OpenApiTypes.OBJECT,
)
@api_view(["GET"])
@transaction.non_atomic_requests
def series_card_view(request, **kwargs):
    controller = AnalysisController.from_request(request, **kwargs)

    #
    # Trigger missing analyses
    #
    controller.trigger_missing_analyses()

    #
    # Filter only successful ones
    #
    analyses_success = controller.get(task_states=["su"])

    #
    # order analyses such that surface analyses are coming last (plotted on top)
    #
    analyses_success_list = filter_and_order_analyses(analyses_success)
    data_sources_dict = []

    # Special case: It can happen that there is one surface with a successful analysis
    # but the only measurement's analysis has no success. In this case there is also
    # no successful analysis to display because the surface has only one measurement.

    context = controller.get_context(request=request)

    plot_configuration = {"title": controller.workflow.display_name}

    nb_analyses_success = len(analyses_success_list)
    if nb_analyses_success == 0:
        #
        # Prepare plot, controls, and table with special values..
        #
        plot_configuration["dataSources"] = []
        plot_configuration["categories"] = [
            {
                "title": "Averages / Measurements",
                "key": "subjectName",
            },
            {
                "title": "Data Series",
                "key": "seriesName",
            },
        ]
        context["plotConfiguration"] = plot_configuration
        return Response(context)

    #
    # Extract subject names for display
    #
    subject_names = (
        []
    )  # will be shown under category with key "subject_name" (see plot.js)
    has_at_least_one_surface_subject = False
    for a in analyses_success_list:
        s = a.subject
        subject_name = s.label.replace("'", "&apos;")
        if isinstance(s, Surface):
            # A result says how it summarizes the measurements, if not by their
            # mean (e.g. topobank-statistics reports their median)
            aggregate = (a.result or {}).get("aggregate", "average")
            subject_name = f"{aggregate.capitalize()} of »{subject_name}«"
            has_at_least_one_surface_subject = True
        subject_names.append(subject_name)

    #
    # Use first analysis to determine some properties for the whole plot
    #
    # Everything read here sits at the top level of the result, which comes from
    # the database; the data series are files of their own and not read here.
    first_analysis_result = analyses_success_list[0].result
    xunit = first_analysis_result["xunit"] if "xunit" in first_analysis_result else "m"
    yunit = first_analysis_result["yunit"] if "yunit" in first_analysis_result else "m"

    ureg = (
        UnitRegistry()
    )  # for unit conversion for each analysis individually, see below

    #
    # Context information for the figure
    #
    def _get_axis_type(key):
        return first_analysis_result.get(key) or "linear"

    #
    # The unit of the first analysis is the unit of the measurement it ran on,
    # which need not suit the data: a measurement stored in millimetres but a
    # hundred nanometres across gives an axis of 1×10⁻⁴ mm. Pick a unit that fits
    # the data instead, from the extents the analyses record alongside their series
    # (ce-ui#39). Both axes are rewritten over one base length unit, so that a
    # density stays consistent with its abscissa. Everything is converted into
    # whatever comes out of this further down, so only the choice is made here.
    #
    display_units = natural_display_units(
        {
            axis: {
                "unit": unit,
                "extents": series_extents(analyses_success_list, axis),
                "scale": _get_axis_type(f"{axis}scale"),
            }
            for axis, unit in (("x", xunit), ("y", yunit))
        }
    )
    xunit = display_units["x"]
    yunit = display_units["y"]

    #
    # Determine axes labels
    #
    x_axis_label = first_analysis_result["xlabel"]
    if xunit is not None:
        x_axis_label += f" ({xunit})"
    y_axis_label = first_analysis_result["ylabel"]
    if yunit is not None:
        y_axis_label += f" ({yunit})"

    plot_configuration.update(
        {
            "xAxisLabel": x_axis_label,
            "yAxisLabel": y_axis_label,
            "xAxisType": _get_axis_type("xscale"),
            "yAxisType": _get_axis_type("yscale"),
            "outputBackend": settings.BOKEH_OUTPUT_BACKEND,
        }
    )

    #
    # First traversal: find all available series names and sort them
    #
    # Also collect number of topographies and surfaces
    #
    series_names = set()
    nb_tags = 0  # Total number of tags shown
    nb_surfaces = 0  # Total number of averages/surfaces shown
    nb_topographies = 0  # Total number of topography results shown
    nb_others = 0  # Total number of results for other kinds of subject types

    for analysis in analyses_success_list:
        #
        # handle task state
        #
        if analysis.task_state != analysis.SUCCESS:
            continue  # should not happen if only called with successful analyses

        series_metadata = analysis.result.get("series", [])
        series_names.update(
            [
                s["name"] if "name" in s else f"{i}"
                for i, s in enumerate(series_metadata)
            ]
        )

        if analysis.subject_tag is not None:
            nb_tags += 1
        elif analysis.subject_topography is not None:
            nb_topographies += 1
        elif analysis.subject_surface is not None:
            nb_surfaces += 1
        else:
            nb_others += 1

    series_names = sorted(
        list(series_names)
    )  # index of a name in this list is the "series_name_index"
    visible_series_indices = (
        set()
    )  # elements: series indices, decides whether a series is visible

    #
    # Prepare helpers
    #
    DEFAULT_ALPHA_FOR_TOPOGRAPHIES = 0.3 if has_at_least_one_surface_subject else 1.0

    #
    # Second traversal: Prepare metadata for plotting
    #
    # The plotting is done in Javascript on client side. The metadata is
    # prepared here. The data of a series comes along if its file is small
    # enough for TopoBank's file cache (`topobank.files.cache`): all of them
    # are read here at once, those in the cache from there and the others from
    # storage in parallel, which a browser fetching one url after the other
    # cannot. Otherwise the client fetches it from the url prepared here. The
    # url is sent in either case, for clients that do not know about the data.
    #
    # Everything the loop below would otherwise look up once per result, or once
    # per data series, fetched up front: how many measurements each surface has,
    # and the manifests of all series files. A card shows every measurement of a
    # dataset, so lookups per result add up to hundreds of queries.
    num_topographies_by_surface = dict(
        Topography.objects.filter(
            surface_id__in={
                a.subject_topography.surface_id
                for a in analyses_success_list
                if a.subject_topography is not None
            }
        )
        .values_list("surface_id")
        .annotate(n=Count("id"))
    )
    series_manifests = {
        (m.folder_id, m.filename): m
        for m in Manifest.objects.filter(
            folder_id__in={
                a.folder_id for a in analyses_success_list if a.folder_id is not None
            },
            filename__in={
                _series_filename(s, i)
                for a in analyses_success_list
                for i, s in enumerate(a.result.get("series", []))
            },
        )
    }

    series_contents = read_contents(
        [m for m in series_manifests.values() if is_cacheable(m)]
    )

    def _series_data(manifest):
        """The data of a series, if its file was read above."""
        content = series_contents.get(manifest.pk)
        if content is None:
            return None
        # Series files write non-finite values as null, but a JSON response
        # cannot carry NaN, should a file have one anyway
        return json.loads(content, parse_constant=lambda _: None)

    # The URL of a series file, as `ManifestSerializer` gives it. A serializer
    # builds its fields anew for every instance, which for a few hundred series
    # takes longer than everything else here, so the one field needed is built once.
    manifest_file_field = ManifestSerializer(context={"request": request}).fields[
        "file"
    ]

    def _series_url(manifest):
        manifest.confirm_upload()  # as `ManifestSerializer.to_representation`
        return manifest_file_field.to_representation(manifest.file)

    nb_data_points = 0
    for workflow_idx, analysis in enumerate(analyses_success_list):
        #
        # Define some helper variables
        #
        is_surface_analysis = analysis.subject_surface is not None
        is_topography_analysis = analysis.subject_topography is not None

        #
        # Change display name depending on whether there is a parent analysis or not
        #
        parent_analysis = None
        if (
            is_topography_analysis
            and num_topographies_by_surface.get(
                analysis.subject_topography.surface_id, 0
            )
            > 1
        ):
            for a in analyses_success_list:
                if (
                    a.subject_surface is not None
                    and a.subject_surface.id
                    == analysis.subject_topography.surface.id
                    and a.workflow_name == analysis.workflow_name
                ):
                    parent_analysis = a

        subject_display_name = subject_names[workflow_idx]

        #
        # Handle unexpected task states for robustness, shouldn't be needed in general
        #
        if analysis.task_state != analysis.SUCCESS:
            # not ready yet
            continue  # should not happen if only called with successful analyses

        #
        # Find out scale for data
        #
        result_metadata = analysis.result
        series_metadata = result_metadata.get("series", [])

        messages = []

        if xunit is None:
            analysis_xscale = 1
        else:
            try:
                analysis_xscale = ureg.convert(
                    1, result_metadata.get("xunit", "m"), xunit
                )
            except (UndefinedUnitError, DimensionalityError) as exc:
                err_msg = (
                    f"Cannot convert x units when displaying results for analysis with id {analysis.id}. "
                    f"Cause: {exc}"
                )
                _log.error(err_msg)
                messages.append(dict(alertClass="alert-danger", message=err_msg))
                continue
        if yunit is None:
            analysis_yscale = 1
        else:
            try:
                analysis_yscale = ureg.convert(
                    1, result_metadata.get("yunit", "m"), yunit
                )
            except (UndefinedUnitError, DimensionalityError) as exc:
                err_msg = (
                    f"Cannot convert y units when displaying results for analysis with id {analysis.id}. "
                    f"Cause: {exc}"
                )
                _log.error(err_msg)
                messages.append(dict(alertClass="alert-danger", message=err_msg))
                continue

        for series_idx, s in enumerate(series_metadata):
            filename = _series_filename(s, series_idx)
            try:
                series_json_manifest = series_manifests[(analysis.folder_id, filename)]
            except KeyError:
                raise Manifest.DoesNotExist(
                    f"Result {analysis.id} has no file {filename}."
                )
            series_name = s["name"] if "name" in s else f"{series_idx}"
            series_name_idx = series_names.index(series_name)

            is_visible = s["visible"] if "visible" in s else True
            if is_visible:
                visible_series_indices.add(series_name_idx)
                # as soon as one dataset wants this series to be visible,
                # this series will be visible for all

            #
            # Actually plot the line
            #
            nb_data_points += s["nbDataPoints"] if "nbDataPoints" in s else 0

            # hover_name = "{} for '{}'".format(series_name, topography_name)
            line_width = LINEWIDTH_FOR_SURFACE_AVERAGE if is_surface_analysis else 1
            alpha = DEFAULT_ALPHA_FOR_TOPOGRAPHIES if is_topography_analysis else 1.0

            #
            # Find out whether this dataset for this special series has a parent dataset
            # in the parent_analysis, which means whether the same series is available there
            #
            has_parent = (parent_analysis is not None) and any(
                s["name"] == series_name if "name" in s else f"{i}" == series_name
                for i, s in enumerate(parent_analysis.result.get("series", []))
            )

            #
            # Context information for this data source, will be interpreted by client JS code
            #
            data_sources_dict += [
                {
                    "sourceName": f"analysis-{analysis.id}",
                    "subjectName": subject_display_name,
                    "subjectNameIndex": workflow_idx,
                    "subjectNameHasParent": parent_analysis is not None,
                    "seriesName": series_name,
                    "seriesNameIndex": series_name_idx,
                    "hasParent": has_parent,  # can be used for the legend
                    "xScaleFactor": analysis_xscale,
                    "yScaleFactor": analysis_yscale,
                    "url": _series_url(series_json_manifest),
                    "data": _series_data(series_json_manifest),
                    "width": line_width,
                    "alpha": alpha,
                    "visible": series_name_idx
                    in visible_series_indices,  # independent of subject
                    "isSurfaceAnalysis": is_surface_analysis,
                    "isTopographyAnalysis": is_topography_analysis,
                }
            ]

    plot_configuration["dataSources"] = data_sources_dict
    plot_configuration["categories"] = [
        {
            "title": "Averages / Measurements",
            "key": "subjectName",
        },
        {
            "title": "Data series",
            "key": "seriesName",
        },
    ]
    plot_configuration["showSymbols"] = nb_data_points < MAX_NUM_POINTS_FOR_SYMBOLS

    context["plotConfiguration"] = plot_configuration
    context["messages"] = messages

    return Response(context)


@extend_schema(
    description="Get statistics about workflow results",
    request=None,
    responses=OpenApiTypes.OBJECT,
)
@api_view(["GET"])
@transaction.non_atomic_requests
def statistics(request):
    stats = {
        "nb_analyses": WorkflowResult.objects.count(),
    }
    if not request.user.is_anonymous:
        stats = {
            **stats,
            "nb_analyses_of_user": WorkflowResult.objects.for_user(
                request.user
            ).count(),
        }
    return Response(stats)


@extend_schema(
    description=(
        "Get memory usage statistics for workflow results. Staff only: this "
        "reports on every analysis in the instance, including those of datasets "
        "the caller cannot see."
    ),
    request=None,
    responses=OpenApiTypes.OBJECT,
)
@api_view(["GET"])
@permission_classes([IsAdminUser])
@transaction.non_atomic_requests
def memory_usage(request):
    m = defaultdict(list)
    for function_name in get_workflow_names():
        max_nb_data_pts = Case(
            When(
                subject_surface__isnull=False,
                then=Max(
                    F("subject_surface__topography__resolution_x")
                    * Case(
                        When(
                            subject_surface__topography__resolution_y__isnull=False,
                            then=F(
                                "subject_surface__topography__resolution_y"
                            ),
                        ),
                        default=1,
                    )
                ),
            ),
            default=F("subject_topography__resolution_x")
            * Case(
                When(
                    subject_topography__resolution_y__isnull=False,
                    then=F("subject_topography__resolution_y"),
                ),
                default=1,
            ),
        )
        sum_nb_data_pts = Case(
            When(
                subject_surface__isnull=False,
                then=Sum(
                    F("subject_surface__topography__resolution_x")
                    * Case(
                        When(
                            subject_surface__topography__resolution_y__isnull=False,
                            then=F(
                                "subject_surface__topography__resolution_y"
                            ),
                        ),
                        default=1,
                    )
                ),
            ),
            default=F("subject_topography__resolution_x")
            * Case(
                When(
                    subject_topography__resolution_y__isnull=False,
                    then=F("subject_topography__resolution_y"),
                ),
                default=1,
            ),
        )
        for x in (
            WorkflowResult.objects.filter(workflow_name=function_name)
            .values("task_memory")
            .annotate(
                resolution_x=F("subject_topography__resolution_x"),
                resolution_y=F("subject_topography__resolution_y"),
                task_duration=F("task_end_time") - F("task_start_time"),
                subject=Case(
                    When(subject_tag__isnull=False, then=Value("tag")),
                    When(
                        subject_surface__isnull=False, then=Value("surface")
                    ),
                    default=Value("topography"),
                ),
                max_nb_data_pts=max_nb_data_pts,
                sum_nb_data_pts=sum_nb_data_pts,
            )
        ):
            m[function_name] += [x]
    return Response(m, status=200)
