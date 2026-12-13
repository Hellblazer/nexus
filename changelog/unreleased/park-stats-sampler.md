### Added

- **A sampler for the engine's parked-call gauges.** `scripts/park_stats_sample.py` reads `GET /v1/tuples/park_stats` every 10 s for an hour (both settable), writes each full response to a JSONL file and ends with a summary: mean, p95 and max of `global_in_use`, the rise of the refusal counters, and, once the engine has a poll counter, the projected poll rate for a target park cap. It sends no tuple request but that GET. The route is per engine process, so a restart or several replicas in the window put a warning in the summary and withhold the projection.
