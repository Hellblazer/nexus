### Fixed

- **`nx doctor`'s plan-library block ends with "Plan library: passed", not "All checks passed".** The default sweep prints that block among its supplementary checks, so its old closing line read as the verdict of a sweep that had exited 1 on other rows (8.8.0 shakedown).
