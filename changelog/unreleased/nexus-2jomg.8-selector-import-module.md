### Fixed

- The affected-test selector now counts `importlib.import_module` and `__import__` calls as imports when the name is spelled out: a literal (one segment or dotted), a `+` of literals, an f-string with no fields, and a literal `fromlist` (each name also counts as a submodule). A test that loads a module that way is selected when the module changes. A name with a placeholder, one that comes from a variable or constant, a relative name, `importlib.util.find_spec` and `runpy` are still not followed. Index cache version bumped to 15 so a stale cache does not hide the new edges.
