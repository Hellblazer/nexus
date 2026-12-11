### Fixed

- **An aspect worker told to stop claiming no longer starts a parked claim afterwards.** The worker's claim visit took up to four more `inp` claims and then parked on `in` for its full park timeout (25 s by default) after `stop_claiming()`, because the stop was read only between visits. The visit now reads the stop before each slot and ends there, so a stop that arrives before the park means the worker never parks. A stop that arrives during a park still waits for the park to answer, because an `in` in flight cannot be cancelled without losing its claim.
