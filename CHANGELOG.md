# Changelog for plugin *topobank-rest-api*

<!--
Don't edit this file by hand. Each pull request adds its entry as a fragment in
changelog.d/, and the release turns the fragments into a new version section
here with towncrier. File names, style and the release steps are in
changelog.d/README.md.

Style, in short (keep to it so entries stay uniform):

- Newest version first. Heading `vX.Y.Z (DDMonYY)`, underlined with dashes.
- One bullet per user-visible change, at most two lines (about 200
  characters). Say what changed for the user and, if useful, why or by how
  much. Omit internals: no function, class, file or variable names, no
  environment variables, no commit or PR references.
- Start every bullet with one of: `ENH:` (new feature), `BUG:` (fix),
  `API:` (interface change), `PERF:` (speed or memory), `MAINT:`, `TST:`,
  `DOC:`, `BUILD:`, `CI:`.
- Small related fixes may share one bullet. No trailing period on bullets.
-->

<!-- towncrier release notes start -->

v1.6.0 (02Jan27)
----------------

- ENH: The task dashboard lists measurement processing and ZIP downloads next to
  the analyses, and can be filtered by queue and by kind of task

v1.5.0 (30Dec26)
----------------

- ENH: Lists the unread notifications of a user and marks them as read
- ENH: Analyses count as missing once the data of their measurement or dataset
  has a newer version than they were computed for (topobank#1469)
- BUG: A property without a value, or with one that is neither a number nor
  text, is refused instead of causing a server error
- BUG: Filtering by a tag such as "C++" or "50 µm" found nothing, and filtering
  by "C" also returned datasets tagged "C++"
- MAINT: Notifications no longer depend directly on an unmaintained package; all
  users with access to a deleted dataset are notified in one step
- TST: The analysis-removal test checks that an edited measurement's analysis is
  out of date by its data version (topobank#1469)

v1.4.1 (28Dec26)
----------------

- BUG: Uploads are held to the size limit of their kind and stored with a fixed
  content type; files written by the system no longer accept uploads
- BUG: A single analysis result can be read only with view access and deleted
  only with edit access; the first version of the API checked neither

v1.4.0 (27Dec26)
----------------

- ENH: The dataset list can combine the groups mine, shared and public, and can
  be ordered by one date per dataset

v1.3.0 (23Dec26)
----------------

- API: The statistics of a user count only own data, without published versions,
  and also report how many measurements are shared with the user
- CI: A release tag creates its page on GitHub from the changelog
- CI: New commits are checked for passwords, keys and tokens

v1.2.1 (23Dec26)
----------------

- BUG: Filtering datasets by author also finds the authors of published
  datasets, not only the user who created them

v1.2.0 (2026-12-22)
-------------------

- ENH: The API reports the data history detected in a measurement's file and the
  processing steps it lists
- ENH: Detrend modes for maps only, such as scan line alignment, are refused for
  measurements known to be line scans
- ENH: Measurements link the folder of all files that processing derived from
  the data file, listed by file name
- ENH: Measurements expose whether their data is raw or post-processed by the
  instrument or by hand, and it can be changed
- ENH: A recycle bin: deleted datasets and measurements can be listed and
  restored until they are removed for good
- ENH: File attachments report their size and carry a note. Adding a file to a
  folder needs edit access to it, and a file name cannot be a path
- ENH: Route to change the order of the measurements of a dataset; measurements
  are listed in that order
- ENH: The series card names the curve of a dataset after how it summarizes the
  measurements, e.g. "Median of »…«", instead of always "Average of »…«"
- ENH: The v2 analysis-result list can be filtered by a set of ids, so a client
  polls the task states of a whole batch of analyses in a single request
- ENH: The v2 analysis-result list reports memory use, duration and submission,
  start and end times, saving a detail request per finished result
- ENH: The v2 analysis-result list computes permissions once per distinct
  permission set per request instead of once per result
- ENH: Listing the measurements of a dataset through the v1 API costs a
  handful of database queries instead of about ten per measurement
- ENH: The v2 dataset list embeds a short summary of each measurement (name,
  task state, thumbnail), so a dataset list renders from a single response
- ENH: The v2 dataset list supports the filters of v1: full-text search,
  sharing status, author (combined with AND), latest version only, name order
- ENH: The v2 dataset list computes permissions once per distinct permission
  set per request, as the measurement list already did
- ENH: The v2 dataset API reports whether a dataset is own, shared or published
- BUG: API v2 no longer lets a measurement move to another dataset, and adding
  one needs edit permission on the dataset and data file
- BUG: Users see their collaborators and find others by exact full name or ORCID
  iD; permission panels failed to load and datasets could not be shared
- BUG: Visitors who are not signed in get empty lists when filtering for their
  own or shared datasets, instead of datasets that are visible to everyone
- BUG: A file uploaded straight to storage is confirmed when its manifest,
  folder or measurement is requested, so clients no longer upload it again
- BUG: The result list says the analyses differ in their parameters also when
  only a later analysis sets a parameter the earlier ones leave out
- BUG: A dataset created through v2 without a name is named "Digital surface
  twin" with its id, as in v1
- API: The v1 lists of datasets (`/manager/api/surface/`) and of measurements
  (`/manager/api/topography/`) are always paginated: a request without `limit`
  returns the first 25 entries in `{count, next, previous, results}` instead of
  a bare list of all of them, and `limit` is capped at 100. Follow `next` to get
  the rest, or use the v2 API
- API: Removed `/analysis/api/named-result`, which nothing used: list saved
  analyses with `/analysis/v2/results/?named=true` instead
- API: The v1 result list (`/analysis/api/result/`) and the analysis cards need
  subjects: a request without any is a 400, as is one with more than 1000
  subjects (counting the measurements of datasets) or with malformed ones,
  instead of a list of every result or a server error. A request starts at most
  200 analyses; the rest are started by the requests that follow. Without
  signing in, analyses are started with the default parameters of the workflow
  only
- API: Listing measurements through v2 no longer starts an inspection task for
  each uninspected row; inspection now starts only when one is fetched alone
- PERF: The v1 list of datasets loads its embedded measurements, their files,
  tags and permissions in a fixed number of queries instead of several per
  measurement, and serializing a file no longer fetches every folder the user
  can see
- PERF: The series card fetches what it shows in a fixed number of queries,
  instead of several per measurement and data series
- MAINT: Works with TopoBank 1.75, which no longer has the setting that said
  whether files are stored in S3; the API asks the storage instead
- MAINT: Requires Python 3.11 or newer
- MAINT: Thumbnails, squeezed data files and deep zoom images are looked up in
  the derived folder; responses are unchanged, and v1 marks them read-only
- MAINT: Works with TopoBank 1.75, which moved the processing code into a
  package of its own
- MAINT: The code that finds and starts the analyses behind the result list and
  the cards lives here now instead of in topobank
- MAINT: Requires TopoBank 1.77, which no longer contains the analysis
  controller and adds the measurement order
- MAINT: The plot configuration of the series card no longer names a Bokeh
  output backend
- TST: Tests pin that the analysis endpoints submit nothing for subjects the
  user may not view, a check that topobank leaves to the API
- TST: The test settings enable the processing steps whose files the API serves,
  which topobank no longer runs by default
- CI: The tests run against SeaweedFS in place of MinIO, whose image is no
  longer published, and on Python 3.11

v1.1.0 (03Aug26)
----------------

- API: Removed two unused, unauthorized endpoints that let any user rename or
  re-share an analysis result; use normal updates and the authorization API
- API: The analysis memory-usage report is restricted to staff; it covered
  every analysis in the instance and was readable without logging in
- ENH: Measurements report the fraction of undefined data and the trend that
  detrending subtracted
- ENH: The dataset list shows only the latest published version of a dataset,
  so a search no longer returns the same dataset once per version
- ENH: Analysis plots are labelled in a unit that suits the data, so an axis
  no longer reads 1.000e-4 mm; both axes share one base length unit
- PERF: Analysis cards read only the metadata of the first analysis instead of
  fetching every data series of its result
- BUG: The task dashboard falls back to the username when a user's name is
  blank

v1.0.0 (31Jul26)
----------------

- MAINT: Initial release, containing the REST API implementation that was
  previously part of topobank and ce-ui
- ENH: Search endpoints
- ENH: Endpoints for the user and task dashboards
- ENH: Asynchronous ZIP download
- ENH: Workflow descriptions are exposed through the API
- BUG: Forcing a re-inspection also restarts inspections already in progress
- BUG: The API exposes how a workflow is visualized, so analysis cards render
- BUG: The user API reports whether a user is staff
- BUG: The API schema lists the allowed values of permission levels and
  describes the entry-points endpoint correctly
- MAINT: All remaining REST functionality (serializers, filters, pagination,
  permissions, upload instructions) moved here from topobank
- MAINT: Removed organization management and organization-based sharing
- MAINT: Removed django-guardian and per-workflow permission checks
- MAINT: Analysis functions are called workflows and folders manifest sets; the
  separate per-subject dispatch was removed
- BUILD: The package builds with hatchling and depends on
  django-termsandconditions
