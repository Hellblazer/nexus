# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Sites the raw collection-name scan flags and the census removes by
judgement (RDR-204 Phase 3 item 1's exclusion rule), split out of
``tests/test_collection_name_parse_census.py`` by RDR-229 P1.1
(nexus-p2m1x.1) so that file stays under its size ceiling.

Two false positives the routing census removed by reading
(T2 ``229-research-39``) need no entry any more, and are covered by negative
fixtures instead. ``commands/taxonomy_cmd.py``'s ``_find_by_prefix`` tests a
doc id against a parameter named ``prefix``: the widened scanner scopes loop
names per function, so the loop name in its parent no longer reaches it.
``mcp/core.py``'s ``_nx_answer_plan_miss`` hint says "bare prefixes like
'knowledge' or 'code' will miss": the widened scanner reads SQL ``LIKE`` in
upper case only. Re-checked on develop 970f73223: neither line is a hit.

Rule for an ``fnmatch`` entry (RDR-229 P4.3 review r1): the glob must be a NAME (a configured value, a path pattern), never a
string literal or an f-string. A glob spelled in code (``fnmatch(c, "code__*")``, ``fnmatch(c, f"{t}__*")``) writes a name
shape into the source, which is a name parse, so it is a ledger site and never an exclusion;
``tests/test_collection_name_census_shapes.py::test_no_fnmatch_exclusion_has_a_literal_glob`` fails on one.
"""
from __future__ import annotations

#: (relative-path, content-anchor, shape) -> one-line reason, for sites the raw
#: AST scan WOULD flag but which the RDR-204 Phase 3 item 1 exclusion rule
#: (``mcp__`` tool names, ``rdr-`` document ids) removes from the pin.
#:
#: SHAPE-SPECIFIC (RDR-229 P1.1 review): an entry removes the one shape
#: it names on that line. A different shape on the same line stays a hit.
#:
#: CONTENT-KEYED, not line-keyed (nexus-vkpr3): the anchor is the
#: exempted line's own stripped source text PLUS its nearest preceding
#: non-blank line (the mandatory two-line convention -- see
#: ``tests._lint_line_anchor``'s MANDATORY TWO-LINE MINIMUM section for
#: why a single line is not enough), resolved to its CURRENT line number
#: by ``tests._lint_line_anchor.resolve_anchor`` on every run. A
#: line-number key silently re-targets onto whatever different code now
#: sits at the stored number the moment anything is inserted above it;
#: this file's entries were themselves retargeted by line-shift
#: arithmetic several times before the conversion (7887 -> 7900 -> 7934
#: -> 8317 -> 8501 -> 8528 -> 8630 -> 8644 for the mcp/core.py entry
#: alone) — exactly the churn a content anchor makes structurally
#: impossible, since the anchor's own text does not move. Every entry
#: here is independently verified as a real raw match by
#: ``test_excluded_sites_are_real_matches_not_omissions`` — an anchor
#: that no longer resolves (STALE) or resolves ambiguously is a stale
#: judgement call, not a quieter gate.
EXCLUDED_SITES: dict[tuple[str, tuple[str, ...], str], str] = {
    (
        "src/nexus/mcp/core.py",
        (
            'raw_tool = step.get("tool", "")',
            'bare = raw_tool.rsplit("__", 1)[-1] if '
            'raw_tool.startswith("mcp__") else raw_tool',
        ),
        "rsplit",
    ): (
        "mcp__ tool name: `raw_tool.rsplit(\"__\", 1)[-1] if "
        'raw_tool.startswith("mcp__")` strips an MCP tool-name prefix for '
        "planner-step normalization, not a collection name."
    ),
    (
        "src/nexus/plans/answer_kind.py",
        ('if tool.startswith("mcp__"):', 'tool = tool.rsplit("__", 1)[-1]'),
        "rsplit",
    ): (
        "mcp__ tool name: `terminal_is_retrieval_only` strips the mcp__...__ "
        "prefix from a plan's last step the way the runner does (nexus-0vh80)."
    ),
    (
        "src/nexus/plans/bundle.py",
        ('if tool.startswith("mcp__"):', 'tool = tool.rsplit("__", 1)[-1]'),
        "rsplit",
    ): (
        "mcp__ tool name: `_extract_tool_name`'s own docstring says it "
        '"strips any mcp__...__ prefix" from a plan step\'s tool identifier.'
    ),
    (
        "src/nexus/plans/cost_estimate.py",
        ('if tool.startswith("mcp__"):', 'tool = tool.rsplit("__", 1)[-1]'),
        "rsplit",
    ): (
        "mcp__ tool name: `_extract_tool`, the documented local copy of "
        "bundle._extract_tool_name, strips the same mcp__...__ prefix."
    ),
    (
        "src/nexus/plans/runner.py",
        ('if t.startswith("mcp__"):', 't = t.rsplit("__", 1)[-1]'),
        "rsplit",
    ): (
        "mcp__ tool name: strips an mcp__...__ prefix from a resolved plan "
        "step's tool identifier before dispatch, guarded by the same "
        '`startswith("mcp__")` check as the other three sites.'
    ),
    (
        "src/nexus/mcp/hooks.py",
        ('*parents, leaf = flat_name.split("__")',),
        "split",
    ): (
        "not a collection name at all: RDR-215's tool-tier hook_<name> "
        'registration flattens a dotted payload field path (e.g. '
        '"tool_input.command") to a valid tool-parameter/JSON-Schema '
        "identifier by joining segments with `__` (`flatten_field_name`); "
        "`nest_payload` is the exact inverse, splitting that identifier "
        "back into the nested dict a ported hook's `run()` reads. No "
        "collection ever passes through this path."
    ),
    (
        "src/nexus/commands/catalog_cmds/sensitivity.py",
        ('if path:', 'entries = [e for e in entries if e.file_path and fnmatch.fnmatchcase(e.file_path, path)]'),
        "fnmatch",
    ): (
        "source file path, not a collection name: `nx catalog sensitive`'s --path glob filters a document's file_path "
        "(RDR-229 P4.3 non-mint subset, nexus-p2m1x.37)."
    ),
    (
        "src/nexus/exporter.py",
        ('if includes:', 'if not any(fnmatch.fnmatch(source_path, p) for p in includes):'),
        "fnmatch",
    ): (
        "source file path, not a collection name: the export include filter matches a document's source_path "
        "(RDR-229 P4.3 non-mint subset)."
    ),
    (
        "src/nexus/exporter.py",
        ('if excludes:', 'if any(fnmatch.fnmatch(source_path, p) for p in excludes):'),
        "fnmatch",
    ): (
        "source file path, not a collection name: the export exclude filter matches a document's source_path "
        "(RDR-229 P4.3 non-mint subset)."
    ),
    (
        "src/nexus/indexer_utils.py",
        ('return False', 'if not fnmatch.fnmatch(parts[i], seg):'),
        "fnmatch",
    ): (
        "source file path, not a collection name: the ignore-pattern glob walk matches one path component per "
        "pattern segment (RDR-229 P4.3 non-mint subset)."
    ),
    (
        "src/nexus/indexer_utils.py",
        ('for part in rel_parts:', 'if fnmatch.fnmatch(part, pattern):'),
        "fnmatch",
    ): (
        "source file path, not a collection name: the ignore-pattern match tests a path component "
        "(RDR-229 P4.3 non-mint subset)."
    ),
    (
        'src/nexus/commands/collection.py',
        ('if r.get("content_type") == "docs"', 'and any(fnmatch.fnmatchcase(r["name"], p) for p in patterns)'),
        "fnmatch",
    ): (
        'a glob the user configured, matched against a label: it names labels and reads no fact out of the name (RDR-229 item 1; P4.3 non-mint subset).'
    ),
    (
        'src/nexus/commands/doctor.py',
        ('if r.get("content_type") == "docs"', 'and any(fnmatch.fnmatchcase(r["name"], p) for p in patterns)'),
        "fnmatch",
    ): (
        'a glob the user configured, matched against a label: it names labels and reads no fact out of the name (RDR-229 item 1; P4.3 non-mint subset).'
    ),
    (
        'src/nexus/commands/index.py',
        ('continue', 'if any(fnmatch(col, pat) for pat in exclude_patterns) or content_type_excluded(col, exclude_types):'),
        "fnmatch",
    ): (
        'a glob the user configured, matched against a label: it names labels and reads no fact out of the name (RDR-229 item 1; P4.3 non-mint subset).'
    ),
    (
        'src/nexus/commands/taxonomy_cmd.py',
        ('and not is_taxonomy_collection_name(name)', 'and not any(fnmatch(name, pat) for pat in exclude)'),
        "fnmatch",
    ): (
        'a glob the user configured, matched against a label: it names labels and reads no fact out of the name (RDR-229 item 1; P4.3 non-mint subset).'
    ),
    (
        'src/nexus/commands/taxonomy_cmd.py',
        ('if is_local_mode() and (', 'any(fnmatch(collection, pat) for pat in exclude) or content_type_excluded(collection, exclude_types)'),
        "fnmatch",
    ): (
        'a glob the user configured, matched against a label: it names labels and reads no fact out of the name (RDR-229 item 1; P4.3 non-mint subset).'
    ),
    (
        'src/nexus/commands/taxonomy_cmd.py',
        ('n for n in names', 'if not any(fnmatch(n, pat) for pat in exclude) and not content_type_excluded(n, exclude_types)'),
        "fnmatch",
    ): (
        'a glob the user configured, matched against a label: it names labels and reads no fact out of the name (RDR-229 item 1; P4.3 non-mint subset).'
    ),
    (
        'src/nexus/aspect_extractor.py',
        ('import fnmatch  # noqa: PLC0415 — stdlib, only needed on this branch', 'return any(fnmatch.fnmatchcase(collection, p) for p in _docs_opt_in_patterns())'),
        "fnmatch",
    ): (
        'a glob the user configured, matched against a label: it names labels and reads no fact out of the name (RDR-229 item 1; P4.3 non-mint subset).'
    ),
    (
        'src/nexus/entity_keys.py',
        ('for glob, pattern in compiled:', 'if fnmatch.fnmatchcase(collection, glob):'),
        "fnmatch",
    ): (
        'a glob the user configured, matched against a label: it names labels and reads no fact out of the name (RDR-229 item 1; P4.3 non-mint subset).'
    ),
    (
        'src/nexus/mcp_infra.py',
        ('exclude = tax_cfg.get("local_exclude_collections", [])', 'if any(fnmatch(collection, pat) for pat in exclude) or content_type_excluded('),
        "fnmatch",
    ): (
        'a glob the user configured, matched against a label: it names labels and reads no fact out of the name (RDR-229 item 1; P4.3 non-mint subset).'
    ),
}
