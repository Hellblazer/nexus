# SPDX-License-Identifier: AGPL-3.0-or-later
"""Semantic markdown chunking using markdown-it-py AST with naive fallback."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog
import yaml

from nexus.chunker import split_text_to_char_cap, split_text_to_limits
from nexus.db.limits import SAFE_CHUNK_BYTES

if TYPE_CHECKING:
    from nexus.embed_window import TokenWindow

_log = structlog.get_logger()

try:
    from markdown_it import MarkdownIt
    from markdown_it.token import Token

    MARKDOWN_IT_AVAILABLE = True
except ImportError:
    MARKDOWN_IT_AVAILABLE = False
    _log.warning("markdown-it-py not available; SemanticMarkdownChunker uses naive splitting")

_CHARS_PER_TOKEN = 3.3

# ── E1: section-type classifier (RDR-055) ─────────────────────────────────────

_NUM = r"(\d+\.?\s*)?"  # optional numbered-section prefix ("3. ", "3 ", "3.")

SECTION_PATTERNS: dict[str, re.Pattern] = {
    "abstract":         re.compile(r"^abstract$", re.IGNORECASE),
    "introduction":     re.compile(rf"^{_NUM}introduction", re.IGNORECASE),
    "related_work":     re.compile(rf"^{_NUM}(related\s+work|background|prior\s+work|literature\s+review)", re.IGNORECASE),
    "methods":          re.compile(rf"^{_NUM}(methods?|materials?\s*(and|&)\s*methods?|methodology|approach|model|framework|architecture|system\s+design|algorithm)", re.IGNORECASE),
    "results":          re.compile(rf"^{_NUM}(results?|evaluation|experiments?|experimental\s+(results?|evaluation|study)|empirical\s+(results?|study|evaluation)|findings)(\s*(and|&)\s*discussion)?$", re.IGNORECASE),
    "discussion":       re.compile(rf"^{_NUM}discussion", re.IGNORECASE),
    "conclusion":       re.compile(rf"^{_NUM}(conclusions?|summary|future\s+work)", re.IGNORECASE),
    "references":       re.compile(r"^references?$", re.IGNORECASE),
    "acknowledgements": re.compile(rf"^{_NUM}acknowledg", re.IGNORECASE),
    "appendix":         re.compile(rf"^{_NUM}appendi", re.IGNORECASE),
}


def classify_section_type(header_path: list[str]) -> str:
    """Return section type for the innermost matching heading, or ``'other'``.

    Returns ``""`` when *header_path* is empty (no heading context available).
    """
    if not header_path:
        return ""
    for heading in reversed(header_path):
        for section_type, pattern in SECTION_PATTERNS.items():
            if pattern.match(heading.strip()):
                return section_type
    return "other"


# Block-level open/close tokens that carry .map but no .content.
# Their .map fallback in _token_content() would duplicate the text already
# produced by the inline child tokens.  Filter them at the caller site in
# _build_sections so _token_content stays single-responsibility.
_STRUCTURAL_TOKEN_TYPES: frozenset[str] = frozenset({
    "paragraph_open", "paragraph_close",
    "bullet_list_open", "bullet_list_close",
    "ordered_list_open", "ordered_list_close",
    "list_item_open", "list_item_close",
    "blockquote_open", "blockquote_close",
    "table_open", "table_close",
    "thead_open", "thead_close",
    "tbody_open", "tbody_close",
    "tr_open", "tr_close",
    "td_open", "td_close",
    "th_open", "th_close",
})


@dataclass
class MarkdownChunk:
    """A markdown chunk with semantic metadata."""

    text: str
    chunk_index: int
    metadata: dict
    header_path: list[str]


def parse_frontmatter(
    text: str,
    *,
    source: str | None = None,
    strict: bool = False,
) -> tuple[dict, str]:
    """Extract YAML frontmatter from *text*.

    Returns ``(metadata_dict, body)`` where *body* has the frontmatter block
    stripped.  Returns ``({}, text)`` when no frontmatter is detected.

    *source* is included in the warning log on parse failure so operators can
    locate the offending file (PyYAML's default ``<unicode string>`` is
    useless when batch-indexing). ``None`` (the default) logs
    ``<unknown>``; pass ``""`` only if you genuinely want an empty
    value rather than the sentinel.

    *strict=True* re-raises ``yaml.YAMLError`` instead of swallowing it.

    Caller policy
    -------------
    - **Authoritative content** (RDR documents) where missing frontmatter
      means the index would carry empty metadata and search ranking would
      degrade silently: pass ``strict=True``. The caller's existing
      per-file ``except Exception`` (e.g. ``batch_index_markdowns``)
      marks the file failed and skips it. Failure-mode rationale: the
      indexer hang historically attributed to the YAML scanner was
      avoided by *not reaching the embedding path with a broken-but-
      partially-parsed file* — see nexus-qr9d.
    - **Non-authoritative content** (prose, wiki, ad-hoc notes) where
      indexing the body with empty metadata is preferable to dropping
      the file: leave ``strict=False`` (the default).
    """
    if not text.startswith("---"):
        return {}, text
    idx = text.find("\n---", 3)
    if idx == -1:
        return {}, text
    fm_content = text[3:idx].strip()
    rest = text[idx + 4:].lstrip("\r\n")
    try:
        data = yaml.safe_load(fm_content) or {}
        if not isinstance(data, dict):
            data = {}
    except yaml.YAMLError as exc:
        _log.warning(
            "frontmatter_parse_failed",
            source=source if source is not None else "<unknown>",
            error=str(exc),
        )
        if strict:
            raise
        data = {}
    return data, rest


class SemanticMarkdownChunker:
    """Chunk markdown preserving section structure via markdown-it-py AST.

    Falls back to naive paragraph-boundary splitting when markdown-it-py is
    unavailable.
    """

    def __init__(
        self,
        chunk_size: int = 512,
        chunk_overlap: int = 50,
        preserve_code_blocks: bool = True,
        token_window: TokenWindow | None = None,
    ) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.preserve_code_blocks = preserve_code_blocks
        self.token_window = token_window
        self.max_chars = int(chunk_size * _CHARS_PER_TOKEN)
        self.overlap_chars = int(chunk_overlap * _CHARS_PER_TOKEN)
        self.md = MarkdownIt() if MARKDOWN_IT_AVAILABLE else None

    def chunk(self, text: str, metadata: dict) -> list[MarkdownChunk]:
        """Split *text* into MarkdownChunk objects carrying *metadata*."""
        if not text or not text.strip():
            return []
        if MARKDOWN_IT_AVAILABLE and self.md:
            try:
                chunks = self._semantic_chunking(text, metadata)
            except Exception as exc:  # noqa: BLE001 — best-effort path; error surfaced via log, must not crash caller
                _log.warning("semantic_chunking_failed_fallback_naive", error=str(exc), exc_info=exc)
                chunks = self._naive_chunking(text, metadata)
        else:
            chunks = self._naive_chunking(text, metadata)
        return self._drop_blank(self._split_oversized_chunks(chunks))

    @staticmethod
    def _drop_blank(chunks: list[MarkdownChunk]) -> list[MarkdownChunk]:
        """The one exit filter: the embedder rejects "" and whitespace, so no blank
        chunk leaves ``chunk()``, whichever path produced it (an empty heading,
        ``_split_large_section``'s flush, a split piece). Renumbers
        ``chunk_index`` and its metadata twin so indexes stay contiguous."""
        kept = [c for c in chunks if c.text.strip()]
        for i, c in enumerate(kept):
            c.chunk_index = i
            c.metadata["chunk_index"] = i
        return kept

    def _split_oversized_chunks(self, chunks: list[MarkdownChunk]) -> list[MarkdownChunk]:
        """Post-pass: split any chunk over the storage byte cap or the
        embedding model's token window, then renumber. It used to truncate,
        which dropped the end of a code block the section splitter had
        deliberately kept whole (nexus-2s91y); the window keeps every chunk
        inside what the embedder reads (nexus-spujb)."""
        window = self.token_window
        out: list[MarkdownChunk] = []
        for c in chunks:
            if not c.text.strip():
                continue
            if len(c.text.encode()) <= SAFE_CHUNK_BYTES and (window is None or window.fits(c.text)):
                out.append(c)
                continue
            # A run of whitespace longer than the cap cuts into whitespace-only
            # pieces; the embedder rejects those, so they are not emitted.
            out.extend(
                MarkdownChunk(
                    text=piece,
                    chunk_index=c.chunk_index,
                    metadata=dict(c.metadata),
                    header_path=c.header_path,
                )
                for piece in split_text_to_limits(c.text, SAFE_CHUNK_BYTES, window)
                if piece.strip()
            )
        for i, c in enumerate(out):
            c.chunk_index = i
            c.metadata["chunk_index"] = i
        return out

    # ── semantic path ─────────────────────────────────────────────────────────

    def _semantic_chunking(self, text: str, metadata: dict) -> list[MarkdownChunk]:
        tokens = self.md.parse(text)
        sections = self._build_sections(tokens, text)
        return self._chunk_sections(sections, metadata)

    def _build_sections(self, tokens: list[Any], source_text: str) -> list[dict]:
        # Build a cumulative line-to-char-offset table for char position tracking.
        lines = source_text.split("\n")
        line_offsets: list[int] = [0]
        for line in lines[:-1]:
            line_offsets.append(line_offsets[-1] + len(line) + 1)  # +1 for \n

        def token_start_char(tok: Any) -> int:
            if tok.map and tok.map[0] < len(line_offsets):
                return line_offsets[tok.map[0]]
            return 0

        def token_end_char(tok: Any) -> int:
            if tok.map and tok.map[1] <= len(line_offsets):
                # map[1] is exclusive end line; char offset of that line's start
                # equals the end of the previous line's content.
                end_line = tok.map[1]
                if end_line < len(line_offsets):
                    return line_offsets[end_line]
                return len(source_text)
            return len(source_text)

        sections: list[dict] = []
        # Initialize a default level-0 section to capture pre-heading content.
        current_section: dict = {
            "level": 0,
            "header": "",
            "header_path": [],
            "content_parts": [],
            "start_char": 0,
            "end_char": len(source_text),
        }
        header_stack: list[dict] = []

        i = 0
        while i < len(tokens):
            token = tokens[i]
            if token.type == "heading_open":
                level = int(token.tag[1])
                heading_text = ""
                if i + 1 < len(tokens) and tokens[i + 1].type == "inline":
                    heading_text = tokens[i + 1].content
                # Close out the current section before starting a new one.
                # For the default level-0 section, only emit it if it has content.
                if current_section["level"] > 0 or current_section["content_parts"]:
                    current_section["end_char"] = token_start_char(token)
                    sections.append(current_section)
                header_stack = [h for h in header_stack if h["level"] < level]
                header_stack.append({"level": level, "text": heading_text})
                current_section = {
                    "level": level,
                    "header": heading_text,
                    "header_path": [h["text"] for h in header_stack],
                    "content_parts": [],
                    "start_char": token_start_char(token),
                    "end_char": len(source_text),
                }
                # Advance past heading_close, searching forward in case
                # the token stream has unexpected structure (e.g. empty heading).
                i += 1
                while i < len(tokens) and tokens[i].type != "heading_close":
                    i += 1
                i += 1  # step past heading_close
                continue
            content = self._token_content(token, source_text)
            if content and token.type not in _STRUCTURAL_TOKEN_TYPES:
                current_section["content_parts"].append(
                    {
                        "type": token.type,
                        "content": content,
                        "is_code_block": token.type in ("code_block", "fence"),
                        "end_char": token_end_char(token),
                    }
                )
            i += 1

        # Emit the last section; for level-0, only if it has content.
        if current_section["level"] > 0 or current_section["content_parts"]:
            sections.append(current_section)

        if not sections:
            sections = [
                {
                    "level": 0,
                    "header": "",
                    "header_path": [],
                    "content_parts": [
                        {"type": "text", "content": source_text, "is_code_block": False}
                    ],
                    "start_char": 0,
                    "end_char": len(source_text),
                }
            ]
        return sections

    def _token_content(self, token: Any, source_text: str) -> str:
        if token.type == "fence" and token.content:
            # nexus-cd1k0.12: a fence token's .content is the code body only.
            # Re-fence it with its own markup and info string so the chunk
            # carries the language tag and has_code_blocks can be true.
            markup = token.markup or "```"
            info = (token.info or "").strip()
            body = token.content if token.content.endswith("\n") else token.content + "\n"
            return f"{markup}{info}\n{body}{markup}\n"
        if token.content:
            return token.content
        if token.map:
            # Re-splits source_text on each call. Acceptable because most tokens
            # have .content populated; the .map fallback path is rare. If this
            # becomes a bottleneck, pre-split and pass lines as a parameter.
            lines = source_text.split("\n")
            start, end = token.map
            return "\n".join(lines[start:end])
        return ""

    def _chunk_sections(self, sections: list[dict], base_metadata: dict) -> list[MarkdownChunk]:
        chunks: list[MarkdownChunk] = []
        chunk_index = 0
        for section in sections:
            section_text = self._section_text(section)
            if not section_text.strip():
                # An empty heading (`### ` with no text or body) has nothing
                # to embed; Voyage rejects "" with a 400 and the whole
                # manifest write fails. Dropping it keeps indexes contiguous
                # because chunk_index only advances on an emitted chunk.
                continue
            if len(section_text) / _CHARS_PER_TOKEN <= self.chunk_size:
                chunks.append(
                    self._make_chunk(
                        section_text,
                        chunk_index,
                        base_metadata,
                        section["header_path"],
                        chunk_start_char=section.get("start_char", 0),
                        chunk_end_char=section.get("end_char", 0),
                    )
                )
                chunk_index += 1
            else:
                sub = self._split_large_section(section, base_metadata, chunk_index)
                chunks.extend(sub)
                chunk_index += len(sub)
        return chunks

    def _section_text(self, section: dict) -> str:
        parts: list[str] = []
        if section["header"]:
            parts.append("#" * section["level"] + " " + section["header"])
        parts.extend(p["content"] for p in section["content_parts"])
        return "\n\n".join(parts)

    def _split_large_section(
        self, section: dict, base_metadata: dict, start_index: int
    ) -> list[MarkdownChunk]:
        chunks: list[MarkdownChunk] = []
        current_parts: list[str] = []
        current_tokens = 0.0
        chunk_index = start_index
        # nexus-cd1k0.16 finding (1): tracks whether `current_parts` holds
        # any REAL body content yet, as opposed to just the header seeded
        # below. `if current_parts:` used to gate the flush, and a header
        # alone makes that list non-empty -- so a section whose FIRST
        # content part does not fit (with the header) flushed a
        # HEADER-ONLY chunk, then built the next chunk's overlap tail from
        # that header-only chunk's (empty) body, producing an empty
        # `current_parts` element and a doubled blank-line join. Gating on
        # `has_content` instead means the header waits for real content
        # before anything is emitted.
        has_content = False

        header_text = "#" * section["level"] + " " + section["header"] if section["header"] else ""
        if header_text:
            current_parts.append(header_text)
            current_tokens += len(header_text) / _CHARS_PER_TOKEN

        section_start_char = section.get("start_char", 0)
        section_end_char = section.get("end_char", 0)
        current_end_char = section_start_char

        # nexus-2s91y: split an oversized part into max_chars pieces before
        # packing. This used to truncate the part to max_chars and never store
        # the rest. Preserved code blocks stay whole here; the byte cap
        # post-pass in chunk() splits them only past the storage limit.
        parts: list[dict] = []
        for part in section["content_parts"]:
            keep_whole = self.preserve_code_blocks and part.get("is_code_block", False)
            if len(part["content"]) > self.max_chars and not keep_whole:
                parts.extend(
                    {**part, "content": piece}
                    for piece in split_text_to_char_cap(part["content"], self.max_chars)
                )
            else:
                parts.append(part)

        for part in parts:
            part_text = part["content"]
            part_tokens = len(part_text) / _CHARS_PER_TOKEN
            part_end_char = part.get("end_char", current_end_char)
            if current_tokens + part_tokens <= self.chunk_size:
                current_parts.append(part_text)
                current_tokens += part_tokens
                current_end_char = part_end_char
                has_content = True
            else:
                if has_content:
                    emitted_text = "\n\n".join(current_parts)
                    chunks.append(
                        self._make_chunk(
                            emitted_text,
                            chunk_index,
                            base_metadata,
                            section["header_path"],
                            chunk_start_char=section_start_char,
                            chunk_end_char=current_end_char,
                        )
                    )
                    chunk_index += 1
                    section_start_char = current_end_char
                    if self.overlap_chars > 0:
                        # Compute overlap from content only (skip header) to
                        # avoid duplicating the header when emitted_text is
                        # shorter than overlap_chars.
                        content_text = "\n\n".join(current_parts[1:]) if header_text else emitted_text
                        overlap_tail = content_text[-self.overlap_chars:] if content_text else ""
                        # nexus-yz7se: overlap_tail is a real slice of the
                        # source, copied from the END of the chunk just
                        # flushed -- so the next chunk's content genuinely
                        # begins len(overlap_tail) chars EARLIER than
                        # current_end_char, not AT it. Recording the span as
                        # abutting (the old behaviour) contradicted the text:
                        # join_manifest_parts requires the window to ADVANCE
                        # (prev_start < start < prev_end) before it will trim,
                        # so an abutting span could never trim and the
                        # rebuild kept the duplicate forever. The header's
                        # own re-injection is a separate, deliberate repeat
                        # (kas9u's PDFChunker._table_header precedent) and is
                        # handled on the read side, not folded into this span.
                        section_start_char -= len(overlap_tail)
                        if header_text:
                            current_parts = [header_text, overlap_tail, part_text]
                        else:
                            current_parts = [overlap_tail, part_text]
                    else:
                        current_parts = [header_text, part_text] if header_text else [part_text]
                else:
                    current_parts = [header_text, part_text] if header_text else [part_text]
                current_tokens = sum(len(p) for p in current_parts) / _CHARS_PER_TOKEN
                current_end_char = part_end_char
                has_content = True

        if current_parts:
            chunks.append(
                self._make_chunk(
                    "\n\n".join(current_parts),
                    chunk_index,
                    base_metadata,
                    section["header_path"],
                    chunk_start_char=section_start_char,
                    chunk_end_char=section_end_char,
                )
            )
        return chunks

    def _make_chunk(
        self,
        text: str,
        chunk_index: int,
        base_metadata: dict,
        header_path: list[str],
        chunk_start_char: int = 0,
        chunk_end_char: int = 0,
    ) -> MarkdownChunk:
        meta = {
            **base_metadata,
            "chunk_index": chunk_index,
            "header_path": " > ".join(header_path) if header_path else "",
            "chunk_start_char": chunk_start_char,
            "chunk_end_char": chunk_end_char,
            "has_code_blocks": bool(re.search(r"^```", text, re.MULTILINE)),
            "section_type": classify_section_type(header_path),
        }
        return MarkdownChunk(
            text=text,
            chunk_index=chunk_index,
            metadata=meta,
            header_path=header_path,
        )

    # ── naive fallback ─────────────────────────────────────────────────────────

    def _naive_chunking(self, text: str, metadata: dict) -> list[MarkdownChunk]:
        chunks: list[MarkdownChunk] = []
        chunk_index = 0
        overlap_chars = int(self.chunk_overlap * _CHARS_PER_TOKEN)
        start = 0

        while start < len(text):
            end = min(start + self.max_chars, len(text))
            if end < len(text):
                search_start = end - max(1, int(self.max_chars * 0.2))
                para_end = text.rfind("\n\n", search_start, end)
                if para_end != -1:
                    end = para_end + 2

            chunk_text = text[start:end].strip()
            if chunk_text:
                meta = {**metadata, "chunk_index": chunk_index, "chunk_start_char": start, "chunk_end_char": end, "header_path": "", "section_type": ""}
                chunks.append(MarkdownChunk(text=chunk_text, chunk_index=chunk_index, metadata=meta, header_path=[]))
                chunk_index += 1

            # nexus-cd1k0.13: this window reached EOF, so stop; otherwise
            # next_start = end - overlap still lands past start and emits
            # one more chunk that is only this chunk's overlap tail (the
            # sibling 482c4bb57 fixed in pdf_chunker).
            if end >= len(text):
                break
            next_start = end - overlap_chars
            if next_start <= start:
                break
            start = next_start

        return chunks
