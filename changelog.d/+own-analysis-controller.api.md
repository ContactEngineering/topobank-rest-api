`AnalysisController` is no longer a subclass of the one in topobank, which is
removed there, but holds all of the code itself. It handles at most 1000
subjects, counting the measurements of datasets (`TooManySubjectsError`
otherwise), returns no analyses without subjects, and starts at most 200
analyses per call of `trigger_missing_analyses`, for a user who is not signed
in only with the default parameters of the workflow. The import path,
`topobank_rest_api.analysis.v1.controller`, is unchanged
