The v1 result list (`/analysis/api/result/`) and the analysis cards need
subjects: a request without any is a 400, as is one with more than 1000
subjects (counting the measurements of datasets) or with malformed ones,
instead of a list of every result or a server error. A request starts at most
200 analyses; the rest are started by the requests that follow. Without signing
in, analyses are started with the default parameters of the workflow only
