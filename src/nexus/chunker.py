# SPDX-License-Identifier: AGPL-3.0-or-later
"""AST-based code chunking with line-based fallback."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from nexus.chunk_floor import plan_merges
from nexus.db.limits import SAFE_CHUNK_BYTES

if TYPE_CHECKING:
    from nexus.embed_window import TokenWindow

_log = structlog.get_logger()

from nexus.languages import LANGUAGE_REGISTRY

_CHUNK_LINES = 150
_OVERLAP = 0.15
# Alias for backward-compat with existing tests that import _CHUNK_MAX_BYTES.
_CHUNK_MAX_BYTES = SAFE_CHUNK_BYTES
# Lines longer than this threshold (bytes) are split at natural break points
# before line-based chunking. Prevents minified JS/CSS from producing a single
# oversized chunk that gets truncated.
_LONG_LINE_THRESHOLD = SAFE_CHUNK_BYTES
_BREAK_CHARS = (";", ",", "}", ")", "]")
# RDR-109 follow-up / nexus-wuhw: when no syntactic break is available,
# any whitespace boundary is strictly better than a hard cut through
# an identifier. Searched after _BREAK_CHARS so structurally meaningful
# splits still win when available.
_WHITESPACE_BREAK_CHARS = (" ", "\t", "\n")


def _make_code_splitter(language: str, content: str, chunk_lines: int = _CHUNK_LINES) -> list:
    """Chunk *content* via CodeSplitter for *language*; returns list of nodes.

    All llama-index imports live here so tests can patch this single function.
    Uses tree-sitter-language-pack to obtain the parser, passing it explicitly
    to CodeSplitter (which otherwise tries the deprecated tree_sitter_languages).
    """
    import warnings  # noqa: PLC0415 — deliberate function-scoped import (defer heavy/optional dep, avoid circular import)

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*validate_default.*")
        from llama_index.core import Document  # type: ignore[import]  # noqa: PLC0415 — deliberate function-scoped import (defer heavy/optional dep, avoid circular import)
        from llama_index.core.node_parser import CodeSplitter  # type: ignore[import]  # noqa: PLC0415 — deliberate function-scoped import (defer heavy/optional dep, avoid circular import)
    from tree_sitter_language_pack import get_parser  # type: ignore[import]  # noqa: PLC0415 — deliberate function-scoped import (defer heavy/optional dep, avoid circular import)

    # tree-sitter-language-pack uses "csharp" not "c_sharp".
    parser_name = "csharp" if language == "c_sharp" else language
    parser = get_parser(parser_name)
    splitter = CodeSplitter(
        language=language,
        parser=parser,
        chunk_lines=chunk_lines,
        chunk_lines_overlap=int(chunk_lines * _OVERLAP),
    )
    doc = Document(text=content)
    return splitter.get_nodes_from_documents([doc])


def _split_long_line(line: str, max_chars: int) -> list[str]:
    """Split a very long line into smaller segments at natural break points.

    Used for minified code where a single line can be the entire file.
    Three preference tiers, falling through to the next when none found:

    1. Syntactic break (semicolon, comma, closing bracket) in the last
       20% of the segment.
    2. Any whitespace boundary searched leftward through the full
       window. Strictly better than a hard cut through an identifier.
    3. Hard cut at *max_chars*. Reached only by truly minified code
       with no whitespace anywhere — rare; mid-identifier splits at
       this point are unavoidable.

    nexus-wuhw: tier 2 was missing pre-fix, so files where every
    syntactic break happened to land outside the last-20% window fell
    straight through to the hard cut, producing chunks that started
    mid-identifier ("tected ...", "ivate void ..."). Always prefer a
    whitespace boundary over a mid-token slice.
    """
    if len(line) <= max_chars:
        return [line]

    segments: list[str] = []
    pos = 0
    while pos < len(line):
        end = min(pos + max_chars, len(line))
        if end < len(line):
            # Tier 1: syntactic break in the last 20%.
            search_start = pos + int(max_chars * 0.8)
            best_break = -1
            for ch in _BREAK_CHARS:
                bp = line.rfind(ch, search_start, end)
                if bp > best_break:
                    best_break = bp
            if best_break > search_start:
                end = best_break + 1
            else:
                # Tier 2: any whitespace boundary in the full window.
                ws_break = -1
                for ch in _WHITESPACE_BREAK_CHARS:
                    bp = line.rfind(ch, pos + 1, end)
                    if bp > ws_break:
                        ws_break = bp
                if ws_break > pos:
                    # Cut AT the whitespace (include it as a trailing
                    # space on the current segment); the next segment
                    # then starts cleanly at the following non-space.
                    end = ws_break + 1
                # else: tier 3 — minified code with no whitespace.
                # Accept the hard cut at *max_chars*; the chunk will
                # start mid-identifier but no boundary preserves
                # tokens here.
        segments.append(line[pos:end])
        pos = end
    return segments


def _expand_long_lines(content: str, max_bytes: int = _LONG_LINE_THRESHOLD) -> str:
    """Pre-process content by splitting lines that exceed *max_bytes*.

    Returns the content with long lines broken into shorter segments,
    each ending at a natural code delimiter when possible.  This ensures
    the downstream line-based chunker has reasonable-length lines to work with.
    """
    lines = content.splitlines()
    has_long = any(len(ln.encode()) > max_bytes for ln in lines)
    if not has_long:
        return content
    expanded: list[str] = []
    for ln in lines:
        if len(ln.encode()) > max_bytes:
            # _split_long_line's tiers operate on CHAR offsets (they search
            # for syntactic/whitespace breaks), so max_bytes is passed as a
            # char threshold too — correct for ASCII/minified code (1
            # byte/char), but a multibyte line can sit under that char
            # count while still exceeding the byte cap (nexus-thrh9: 5,000
            # CJK chars is under a 12,288 char threshold but 15,000 bytes,
            # so no split happened and the byte-cap fallback downstream
            # truncated with errors="ignore", losing characters). Re-check
            # each segment in bytes and fall back to a byte-safe split
            # (nexus-2s91y's split_text_to_byte_cap, the same precedent
            # md_chunker/pdf_chunker use) for anything still oversized.
            for seg in _split_long_line(ln, max_bytes):
                if len(seg.encode()) > max_bytes:
                    expanded.extend(split_text_to_byte_cap(seg, max_bytes))
                else:
                    expanded.append(seg)
        else:
            expanded.append(ln)
    return "\n".join(expanded)


def _line_chunk(
    content: str,
    chunk_lines: int = _CHUNK_LINES,
    overlap: float = _OVERLAP,
    max_bytes: int = _CHUNK_MAX_BYTES,
) -> list[tuple[int, int, str]]:
    """Split *content* into overlapping line-based chunks.

    Each chunk contains at most *chunk_lines* lines and at most *max_bytes*
    bytes (UTF-8 encoded).  When a window of *chunk_lines* would exceed
    *max_bytes*, the window is shrunk via binary search until it fits.
    A single line that is itself larger than *max_bytes* is emitted as-is
    (the byte limit cannot be honoured without splitting the line).

    The step between chunk starts is derived from the *actual* chunk size
    written, preserving the overlap ratio regardless of byte-capping.

    Returns list of (line_start, line_end, text) tuples (1-indexed).
    """
    # Pre-split long lines (minified code) so the line-based chunker
    # has reasonable-length lines to work with.
    content = _expand_long_lines(content, max_bytes=max_bytes)
    lines = content.splitlines()
    n = len(lines)
    if n == 0:
        return []

    chunks: list[tuple[int, int, str]] = []
    start = 0
    while start < n:
        end = min(start + chunk_lines, n)
        chunk_text = "\n".join(lines[start:end])

        # Byte cap: binary-search for the largest window that fits.
        if len(chunk_text.encode()) > max_bytes:
            lo, hi = 1, end - start
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if len("\n".join(lines[start : start + mid]).encode()) <= max_bytes:
                    lo = mid
                else:
                    hi = mid - 1
            # Emit at least 1 line; if that single line still exceeds max_bytes,
            # truncate at a UTF-8 boundary rather than emitting an oversized chunk.
            end = start + max(1, lo)
            chunk_text = "\n".join(lines[start:end])
            if len(chunk_text.encode()) > max_bytes:
                chunk_text = chunk_text.encode()[:max_bytes].decode("utf-8", errors="ignore")

        chunks.append((start + 1, end, chunk_text))  # 1-indexed
        if end == n:
            break
        # Step is relative to actual chunk size to preserve overlap ratio.
        actual_lines = end - start
        start += max(1, int(actual_lines * (1 - overlap)))
    return chunks


def _natural_cut(head: str) -> int:
    """Where to end a piece of *head*: after its last newline, sentence end or
    space when one falls in the back half, else at the end of *head*."""
    floor = len(head) // 2
    for sep in ("\n", ". ", " "):
        idx = head.rfind(sep)
        if idx >= floor:
            return idx + len(sep)
    return len(head)


def split_text_to_char_cap(text: str, max_chars: int) -> list[str]:
    """Split *text* into pieces of at most *max_chars* characters.

    ``"".join(pieces) == text``: nothing is dropped (nexus-2s91y, where a
    truncating cap lost the tail of every long markdown paragraph).
    """
    pieces: list[str] = []
    rest = text
    while len(rest) > max_chars:
        cut = _natural_cut(rest[:max_chars])
        pieces.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        pieces.append(rest)
    return pieces


def split_text_to_byte_cap(text: str, max_bytes: int) -> list[str]:
    """Split *text* into pieces of at most *max_bytes* UTF-8 bytes.

    ``"".join(pieces) == text``: the byte window backs off to a whole
    character rather than cutting through one (nexus-2s91y).
    """
    pieces: list[str] = []
    rest = text
    while len(rest.encode()) > max_bytes:
        head = rest.encode()[:max_bytes].decode("utf-8", errors="ignore") or rest[0]
        cut = _natural_cut(head)
        pieces.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        pieces.append(rest)
    return pieces


def split_text_to_token_window(text: str, window: TokenWindow) -> list[str]:
    """Split *text* into pieces that each fit *window* (nexus-spujb).

    ``"".join(pieces) == text``. Each piece is the longest prefix that fits,
    backed off to a newline, sentence end or space in its back half.
    """
    pieces: list[str] = []
    rest = text
    while not window.fits(rest):
        lo, hi = 1, len(rest)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if window.fits(rest[:mid]):
                lo = mid
            else:
                hi = mid - 1
        cut = _natural_cut(rest[:lo])
        if not window.fits(rest[:cut]):
            cut = lo
        pieces.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        pieces.append(rest)
    return pieces


def split_text_to_limits(
    text: str, max_bytes: int, window: TokenWindow | None = None,
) -> list[str]:
    """Split *text* to the byte cap, then each piece to *window* when set.
    ``"".join(pieces) == text``."""
    pieces = split_text_to_byte_cap(text, max_bytes)
    if window is None:
        return pieces
    return [q for p in pieces for q in split_text_to_token_window(p, window)]


def split_line_chunks_to_window(
    raw_chunks: list[tuple[int, int, str]], window: TokenWindow,
) -> list[tuple[int, int, str]]:
    """Split ``(line_start, line_end, text)`` chunks that overflow *window*,
    keeping line numbers (nexus-spujb, the prose indexer's line path)."""
    as_dicts = [{"line_start": ls, "line_end": le, "text": t} for ls, le, t in raw_chunks]
    return [
        (c["line_start"], c["line_end"], c["text"])
        for c in _enforce_byte_cap(as_dicts, token_window=window)
    ]


def _enforce_byte_cap(
    chunks: list[dict[str, Any]],
    max_bytes: int = _CHUNK_MAX_BYTES,
    token_window: TokenWindow | None = None,
) -> list[dict[str, Any]]:
    """Post-process a chunk list and split any entry that exceeds *max_bytes*
    or, when set, *token_window* (nexus-spujb).

    Used for AST-produced chunks where CodeSplitter may emit a single node
    (e.g. a 400-line function body) that is larger than the storage limit.
    Splits by whole lines; a single line over a limit is split within the
    line, never truncated. Renumbers chunk_index and chunk_count across the
    returned list.
    """

    def fits(t: str) -> bool:
        return len(t.encode()) <= max_bytes and (
            token_window is None or token_window.fits(t)
        )

    result: list[dict[str, Any]] = []
    for chunk in chunks:
        text: str = chunk["text"]
        if not text.strip():
            # A chunk that arrives blank (AST splitter, line chunker) would
            # embed as "" or whitespace, which the embedder rejects. Drop it;
            # the renumbering below keeps chunk_index contiguous.
            continue
        if fits(text):
            result.append(chunk)
            continue

        # Oversized node: expand long lines (minified code), then re-split
        # line-by-line with a binary search for the largest window that fits.
        text = _expand_long_lines(text, max_bytes=max_bytes)
        base_ls: int = chunk.get("line_start", 1)
        lines = text.splitlines()
        pos = 0
        while pos < len(lines):
            lo, hi = 1, len(lines) - pos
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if fits("\n".join(lines[pos : pos + mid])):
                    lo = mid
                else:
                    hi = mid - 1
            take = max(1, lo)
            sub_text = "\n".join(lines[pos : pos + take])
            line_no = base_ls + pos
            if not sub_text.strip():
                # Blank lines that landed in a window of their own (the next
                # line fills the cap) would embed as "" or whitespace, which
                # the embedder rejects. They carry nothing; skip them.
                pos += take
                continue
            if fits(sub_text):
                result.append({
                    **chunk,
                    "text": sub_text,
                    "line_start": line_no,
                    "line_end": line_no + take - 1,
                })
            else:
                result.extend(
                    {**chunk, "text": piece, "line_start": line_no, "line_end": line_no}
                    for piece in split_text_to_limits(sub_text, max_bytes, token_window)
                )
            pos += take

    # Renumber indices across the (possibly expanded) list.
    total = len(result)
    for i, c in enumerate(result):
        c["chunk_index"] = i
        c["chunk_count"] = total
    return result


def _merge_short_chunks(result: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply the nexus-x50jb minimum-size floor to this chunker's dicts.

    The policy (which spans are too short and which neighbour absorbs them)
    lives in :mod:`nexus.chunk_floor`; this is only the materialization for
    ``chunk_file``'s dict shape — concatenate the texts, widen the line range,
    renumber.

    JOIN CONVENTION: ``"\\n"``. Exact for the line-chunk path by construction,
    since :func:`_line_chunk` builds each chunk as ``"\\n".join(lines[a:b])``
    with no trailing newline, so rejoining adjacent chunks reproduces the
    original text. On the AST path the node texts are contiguous character
    slices, so this can insert a newline the source did not have; that changes
    the stored chunk text (and therefore its chash) but not its meaning, and
    this chunker emits no character offsets for a citation to disagree with.

    Runs BEFORE :func:`_enforce_byte_cap`, deliberately: merging makes chunks
    bigger and the cap is the hard limit that must have the last word. A merge
    that pushes a chunk over the cap is then split by the cap exactly as any
    other over-cap chunk is.
    """
    if len(result) < 2:
        return result
    plan = plan_merges([c["text"] for c in result])
    if len(plan) == len(result):
        return result
    merged: list[dict[str, Any]] = []
    for new_index, group in enumerate(plan):
        base = dict(result[group[0]])
        if len(group) > 1:
            base["text"] = "\n".join(result[j]["text"] for j in group)
            last = result[group[-1]]
            if "line_end" in last:
                base["line_end"] = last["line_end"]
        base["chunk_index"] = new_index
        merged.append(base)
    for c in merged:
        c["chunk_count"] = len(merged)
    return merged


def chunk_file(
    file: Path,
    content: str,
    chunk_lines: int | None = None,
    token_window: TokenWindow | None = None,
) -> list[dict[str, Any]]:
    """Chunk *file* content; use AST splitter for known extensions, else lines.

    Each returned dict contains:
        file_path, filename, file_extension, ast_chunked,
        chunk_index, chunk_count, line_start, line_end, text

    *chunk_lines* overrides the module default (_CHUNK_LINES = 150) when set.
    """
    effective_chunk_lines = chunk_lines if chunk_lines is not None else _CHUNK_LINES
    ext = file.suffix.lower()
    language = LANGUAGE_REGISTRY.get(ext)

    # ``filename`` / ``file_extension`` / ``ast_chunked`` were dropped
    # in nexus-59j0: they're not in metadata_schema.ALLOWED_TOP_LEVEL,
    # so the indexer factory ignores them. ``file_path`` stays as the
    # only chunker-level identifier the code_indexer reads (it's
    # promoted to ``source_path`` at factory time).
    base_meta = {
        "file_path": str(file),
    }

    if language:
        try:
            nodes = _make_code_splitter(language, content, chunk_lines=effective_chunk_lines)
            if nodes:
                count = len(nodes)
                result = []
                for i, node in enumerate(nodes):
                    meta = {**base_meta, **node.metadata, "chunk_index": i, "chunk_count": count}
                    # CodeSplitter.get_nodes_from_documents() always returns metadata={} —
                    # no line_start/line_end. Derive per-chunk line numbers from the
                    # TextNode character offsets (start_char_idx is populated and accurate).
                    if node.start_char_idx is not None:
                        line_start = content[:node.start_char_idx].count("\n") + 1
                    else:
                        line_start = 1  # defensive fallback; None not observed empirically
                    # max() guard: str.splitlines() returns [] for empty text, giving -1 delta
                    line_end = max(line_start, line_start + len(node.text.splitlines()) - 1)
                    meta["line_start"] = line_start
                    meta["line_end"] = line_end
                    meta["text"] = node.text
                    result.append(meta)
                # nexus-x50jb floor FIRST (merging grows chunks), then the byte
                # cap, which splits any AST node that exceeds it (e.g. a single
                # function body longer than _CHUNK_MAX_BYTES). The cap has the
                # last word because it is the hard limit.
                return _enforce_byte_cap(
                    _merge_short_chunks(result), token_window=token_window
                )
        except Exception:  # noqa: BLE001 — best-effort path; error surfaced via log, must not crash caller
            _log.debug("AST chunking failed, falling back to line chunks", file=str(file), exc_info=True)

    # Line-based fallback
    raw_chunks = _line_chunk(content, chunk_lines=effective_chunk_lines)
    if not raw_chunks:
        if not content.strip():
            return []
        raw_chunks = [(1, 1, content)]
    count = len(raw_chunks)
    result = []
    for i, (ls, le, text) in enumerate(raw_chunks):
        result.append(
            {
                **base_meta,
                "chunk_index": i,
                "chunk_count": count,
                "line_start": ls,
                "line_end": le,
                "text": text,
            }
        )
    result = _merge_short_chunks(result)
    # Unconditional: besides the token window, this pass drops blank chunks and renumbers, and a
    # run of blank lines can chunk to whitespace whether or not a window is set.
    return _enforce_byte_cap(result, token_window=token_window)
