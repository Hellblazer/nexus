# SPDX-License-Identifier: AGPL-3.0-or-later
import pytest

import nexus.md_chunker as md_mod
from nexus.md_chunker import SemanticMarkdownChunker, classify_section_type, parse_frontmatter


# ── fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture
def chunker():
    return SemanticMarkdownChunker(chunk_size=512)


@pytest.fixture
def small_chunker():
    return SemanticMarkdownChunker(chunk_size=50, chunk_overlap=0)


# ── parse_frontmatter ────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, exp_fm, body_contains", [
    ("---\ntitle: My Doc\nauthor: Alice\n---\n\n# Content\nHello.",
     {"title": "My Doc", "author": "Alice"}, "# Content"),
    ("# Just a heading\n\nSome content.", {}, "# Just a heading"),
    ("---\n---\n\n# Body", {}, "# Body"),
    ("---\n: invalid: : yaml: [\n---\nBody text", {}, "Body text"),
    ("---\n- item1\n- item2\n---\nBody text", {}, "Body text"),
    ("---\ntitle: oops\nno closing delimiter", {}, "no closing delimiter"),
])
def test_parse_frontmatter(text, exp_fm, body_contains):
    fm, rest = parse_frontmatter(text)
    assert fm == exp_fm
    assert body_contains in rest


def test_parse_frontmatter_strips_delimiters():
    fm, rest = parse_frontmatter("---\ntitle: X\n---\n\n# Content\nHello.")
    assert "---" not in rest


def test_parse_frontmatter_warning_includes_source_path(caplog):
    """nexus-qr9d: PyYAML's <unicode string> default is useless when batch-indexing;
    the warning must surface the file path so operators can locate the offender."""
    import structlog
    from structlog.testing import capture_logs

    bad = "---\nprs: [#381, #382]\nstatus: x\n---\n\nBody\n"
    with capture_logs() as cap:
        fm, _ = parse_frontmatter(bad, source="/path/to/rdr-bad.md")
    assert fm == {}
    fails = [e for e in cap if e["event"] == "frontmatter_parse_failed"]
    assert len(fails) == 1
    assert fails[0]["source"] == "/path/to/rdr-bad.md"


def test_parse_frontmatter_strict_raises():
    """nexus-qr9d: strict mode lets RDR pipeline mark file as failed and skip,
    rather than silently indexing the body without frontmatter."""
    import yaml as _yaml
    bad = "---\nprs: [#381, #382]\nstatus: x\n---\n\nBody\n"
    with pytest.raises(_yaml.YAMLError):
        parse_frontmatter(bad, source="x.md", strict=True)


def test_parse_frontmatter_empty_source_is_distinct_from_none():
    """Review #755 S-2: source="" must log as empty, not collapse to
    the ``<unknown>`` sentinel that ``source=None`` uses."""
    from structlog.testing import capture_logs

    bad = "---\nprs: [#381]\n---\n\nBody\n"
    with capture_logs() as cap:
        parse_frontmatter(bad, source="")
    fails = [e for e in cap if e["event"] == "frontmatter_parse_failed"]
    assert len(fails) == 1
    assert fails[0]["source"] == "", (
        f"empty-string source must round-trip, got {fails[0]['source']!r}"
    )


# ── SemanticMarkdownChunker basics ───────────────────────────────────────────

def test_chunk_empty_text_returns_empty(chunker):
    assert chunker.chunk("", {}) == []
    assert chunker.chunk("   ", {}) == []


def test_chunk_headings_create_separate_sections(chunker):
    chunks = chunker.chunk("# Introduction\n\nIntro content.\n\n## Background\n\nBG content.", {})
    assert len(chunks) == 2


def test_chunk_header_path_in_metadata(chunker):
    chunks = chunker.chunk("# Main\n\nMain content.\n\n## Sub\n\nSub content.",
                           {"source_path": "/doc.md"})
    header_paths = [c.metadata.get("header_path", "") for c in chunks]
    assert any("Sub" in (hp or "") for hp in header_paths)


def test_chunk_preserves_base_metadata(chunker):
    base = {"source_path": "/my/doc.md", "corpus": "notes"}
    chunks = chunker.chunk("# Hello\n\nWorld.", base)
    for c in chunks:
        assert c.metadata["source_path"] == "/my/doc.md"
        assert c.metadata["corpus"] == "notes"


def test_chunk_multiple_headings_no_index_error(chunker):
    chunks = chunker.chunk(
        "# Alpha\n\nContent A.\n\n# Beta\n\nContent B.\n\n# Gamma\n\nContent C.", {})
    titles = [c.metadata.get("header_path", "") for c in chunks]
    assert any("Alpha" in t for t in titles)
    assert any("Gamma" in t for t in titles)


def test_chunk_pre_heading_content_is_not_dropped(chunker):
    chunks = chunker.chunk("Preamble text before any heading.\n\n# First Section\n\nSection content.", {})
    combined = " ".join(c.text for c in chunks)
    assert "Preamble" in combined, "Pre-heading content was silently dropped"


def test_chunk_only_pre_heading_content(chunker):
    chunks = chunker.chunk("Just some plain content with no headings.\n\nAnother paragraph.", {})
    assert len(chunks) == 1
    assert "plain content" in " ".join(c.text for c in chunks)


# ── naive fallback ───────────────────────────────────────────────────────────

def test_chunk_naive_fallback_without_markdown_it(monkeypatch):
    monkeypatch.setattr(md_mod, "MARKDOWN_IT_AVAILABLE", False)
    chunker = SemanticMarkdownChunker(chunk_size=50)
    chunker.md = None
    chunks = chunker.chunk("Some content here.\n\nMore content below.\n\nThird paragraph.", {})
    assert len(chunks) == 1
    assert all(c.text.strip() for c in chunks)


def test_chunk_semantic_exception_falls_back_to_naive():
    chunker = SemanticMarkdownChunker(chunk_size=512)
    chunker.md.parse = lambda text: (_ for _ in ()).throw(RuntimeError("boom"))
    chunks = chunker.chunk("Some plain text content.", {"source": "test"})
    assert len(chunks) == 1
    assert "plain text" in chunks[0].text


# ── chunk offset metadata ───────────────────────────────────────────────────

def test_semantic_chunk_offsets(chunker):
    chunks = chunker.chunk("# Alpha\n\nContent for alpha.\n\n# Beta\n\nContent for beta.", {})
    assert len(chunks) == 2
    for c in chunks:
        assert "chunk_start_char" in c.metadata
        assert "chunk_end_char" in c.metadata
        assert c.metadata["chunk_end_char"] >= c.metadata["chunk_start_char"]

    starts = [c.metadata["chunk_start_char"] for c in chunks]
    for a, b in zip(starts, starts[1:]):
        assert a <= b, f"chunk_start_char decreased: {a} -> {b}"


# ── _split_large_section ────────────────────────────────────────────────────

# nexus-2s91y: an oversized non-code part used to be cut to max_chars and
# its remainder never stored, so these tests asserted exactly 2 chunks for a
# 10,000-char part. The part is now split; every word must survive and every
# chunk still fits the same budget.
_WORDS = [f"w{i:05d}" for i in range(1500)]


def _missing_words(chunks) -> list[str]:
    body = " ".join(c.text for c in chunks)
    return [w for w in _WORDS if w not in body]


def test_split_large_section_keeps_all_of_an_oversized_part():
    chunker = SemanticMarkdownChunker(chunk_size=10, chunk_overlap=0)
    section = {
        "level": 1, "header": "Big Section", "header_path": ["Big Section"],
        "content_parts": [{"type": "text", "content": " ".join(_WORDS), "is_code_block": False}],
    }
    chunks = chunker._split_large_section(section, {}, start_index=0)
    missing = _missing_words(chunks)
    assert not missing, f"{len(missing)} words dropped, first {missing[:3]}"
    for chunk in chunks:
        assert len(chunk.text) <= chunker.max_chars + len("# Big Section") + 4


def test_split_large_section_keeps_all_of_an_oversized_part_with_overlap():
    chunker = SemanticMarkdownChunker(chunk_size=10, chunk_overlap=3)
    section = {
        "level": 1, "header": "Big", "header_path": ["Big"],
        "content_parts": [{"type": "text", "content": " ".join(_WORDS), "is_code_block": False}],
    }
    chunks = chunker._split_large_section(section, {}, start_index=0)
    missing = _missing_words(chunks)
    assert not missing, f"{len(missing)} words dropped, first {missing[:3]}"
    budget = chunker.max_chars + len("# Big") + chunker.overlap_chars + 8
    for chunk in chunks:
        assert len(chunk.text) <= budget


def test_split_large_section_first_part_too_big_never_emits_header_only_chunk():
    """nexus-cd1k0.16 finding (1): when a section's FIRST content part alone
    does not fit alongside the header, the old flush gate (`if current_parts:`,
    true even when current_parts holds only the header) emitted a
    HEADER-ONLY chunk, then built the next chunk's overlap tail from that
    empty body -- an empty element in current_parts that doubled the
    blank-line join ("header\n\n\n\ncontent"). Neither should happen: the
    header must wait for real content, and no chunk's join should carry a
    quadruple newline."""
    chunker = SemanticMarkdownChunker(chunk_size=10, chunk_overlap=3)
    section = {
        "level": 2, "header": "Big", "header_path": ["Big"],
        "content_parts": [{"type": "text", "content": " ".join(_WORDS), "is_code_block": False}],
    }
    chunks = chunker._split_large_section(section, {}, start_index=0)
    assert len(chunks) > 1
    header_line = "## Big"
    for c in chunks:
        assert c.text.strip() != header_line, "a header-only chunk was emitted"
        assert "\n\n\n\n" not in c.text, f"doubled blank-line join in {c.text[:60]!r}"


def test_a_paragraph_longer_than_max_chars_is_stored_whole():
    """nexus-2s91y, through the public path at the default size. The
    paragraph is about three times max_chars; every sentence must appear
    whole in some chunk, so the split also has to land on sentence ends."""
    sentences = [f"Sentence {i:04d} carries its own marker." for i in range(140)]
    text = "# Title\n\nIntro paragraph.\n\n" + " ".join(sentences) + "\n"
    chunker = SemanticMarkdownChunker()
    assert len(" ".join(sentences)) > 3 * chunker.max_chars
    joined = "\n".join(c.text for c in chunker.chunk(text, {}))
    missing = [s for s in sentences if s not in joined]
    assert not missing, f"{len(missing)} of {len(sentences)} sentences dropped, first {missing[:2]}"


# ── dedup blocklist ──────────────────────────────────────────────────────────

def test_no_duplicate_content_in_chunk():
    chunks = SemanticMarkdownChunker().chunk(
        "### Section\n\nA paragraph with content.\n\n- bullet one\n- bullet two\n", {})
    assert len(chunks) == 1
    assert chunks[0].text.count("A paragraph with content.") == 1
    assert chunks[0].text.count("bullet one") == 1


def test_structural_token_not_duplicated():
    chunks = SemanticMarkdownChunker().chunk("Paragraph text.\n\nSecond paragraph.\n", {})
    full_text = "\n".join(c.text for c in chunks)
    assert full_text.count("Paragraph text.") == 1
    assert full_text.count("Second paragraph.") == 1


def test_spurious_split_resolved():
    sentence = "The quick brown fox jumps over the lazy dog and continues running. "
    chunks = SemanticMarkdownChunker().chunk(f"### Section\n\n{sentence * 17}", {})
    assert len(chunks) == 1, f"Expected 1 chunk after dedup fix, got {len(chunks)}"


# ── byte cap post-pass ──────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "# Section\n\n```python\n{code}\n```\n",
    "```python\n{code}\n```",
], ids=["with-heading", "no-heading"])
def test_md_chunker_byte_cap_enforced(text):
    from nexus.db.limits import SAFE_CHUNK_BYTES
    code = "BEGIN_MARK\n" + ("x" * 99 + "\n") * 150 + "END_MARK"
    text = text.format(code=code)
    chunks = SemanticMarkdownChunker(preserve_code_blocks=True).chunk(text, {})
    # Byte-cap contract: at least one chunk, every chunk under the cap.
    # Exact count varies by parametrization and the value-under-test is
    # the size cap, not the chunk count.
    assert len(chunks) >= 1
    for c in chunks:
        assert len(c.text.encode()) <= SAFE_CHUNK_BYTES
    # nexus-2s91y: the cap SPLITS an oversized chunk; it used to cut the
    # tail off, so a code block the section splitter kept whole lost its end.
    joined = "\n".join(c.text for c in chunks)
    assert "BEGIN_MARK" in joined and "END_MARK" in joined
    assert joined.count("x") == 99 * 150, "the split must neither drop nor duplicate text"
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert [c.metadata["chunk_index"] for c in chunks] == list(range(len(chunks)))


# ── overlap in _split_large_section ─────────────────────────────────────────

def _assert_overlap_at_start(chunks, overlap_chars):
    for i in range(len(chunks) - 1):
        tail = chunks[i].text[-overlap_chars:]
        next_text = chunks[i + 1].text
        body_start = next_text.find("\n\n")
        next_body = next_text[body_start + 2:] if body_start != -1 else next_text
        assert next_body.startswith(tail), (
            f"Chunk {i} tail not at START of chunk {i+1} body.\n"
            f"  tail ({overlap_chars} chars): {tail!r}\n"
            f"  next body: {next_body!r}")


def test_split_large_section_overlap():
    chunker = SemanticMarkdownChunker(chunk_size=50, chunk_overlap=10)
    para = "Alpha bravo charlie delta echo foxtrot golf hotel. "
    section = {
        "level": 2, "header": "Test", "header_path": ["Test"],
        "content_parts": [
            {"type": "text", "content": para + suffix, "is_code_block": False}
            for suffix in ("One.", "Two.", "Three.", "Four.", "Five.")
        ],
    }
    chunks = chunker._split_large_section(section, {}, start_index=0)
    assert len(chunks) == 3
    _assert_overlap_at_start(chunks, chunker.overlap_chars)


def test_split_large_section_overlap_no_header_duplication():
    chunker = SemanticMarkdownChunker(chunk_size=20, chunk_overlap=15)
    section = {
        "level": 2, "header": "Hdr", "header_path": ["Hdr"],
        "content_parts": [
            {"type": "text", "content": t, "is_code_block": False}
            for t in ("Short.", "Second part is here.", "Third part follows.")
        ],
    }
    chunks = chunker._split_large_section(section, {}, start_index=0)
    for chunk in chunks:
        assert chunk.text.count("## Hdr") <= 1


def test_split_large_section_span_describes_the_overlap_text():
    """nexus-yz7se: when overlap_chars > 0, _split_large_section prepends
    overlap_tail (the previous chunk's own tail) to the next chunk, but used
    to record chunk_start_char = the previous chunk's end -- an abutting
    span that CONTRADICTS the text actually emitted, since the overlap_tail
    characters really originate overlap_chars earlier in the source. Built
    with real, monotonically-advancing end_char values on each part (the
    shape _build_sections actually produces from real markdown text) rather
    than the omitted-end_char shape the two tests above use, which never
    exercises this because part.get("end_char", current_end_char) then never
    advances at all.

    Live rdr__1-1 rows show exactly this: rdr-159 spans (12148,12311),
    (12311,14481) with the text genuinely duplicated 162 chars at the seam.
    """
    chunker = SemanticMarkdownChunker(chunk_size=50, chunk_overlap=10)
    para = "Alpha bravo charlie delta echo foxtrot golf hotel. "
    contents = [para + suffix for suffix in ("One.", "Two.", "Three.", "Four.", "Five.")]
    header = "## Test"
    cursor = len(header) + 2
    content_parts = []
    for c in contents:
        cursor += len(c)
        content_parts.append({"type": "text", "content": c, "is_code_block": False, "end_char": cursor})
        cursor += 2
    section = {
        "level": 2, "header": "Test", "header_path": ["Test"],
        "content_parts": content_parts, "start_char": 0, "end_char": cursor,
    }
    chunks = chunker._split_large_section(section, {}, start_index=0)
    assert len(chunks) >= 2, "fixture must force a split, or this test pins nothing"

    def body_only(text: str) -> str:
        prefix = header + "\n\n"
        return text[len(prefix):] if text.startswith(prefix) else text

    for i in range(1, len(chunks)):
        prev, cur = chunks[i - 1], chunks[i]
        prev_end = prev.metadata["chunk_end_char"]
        cur_start = cur.metadata["chunk_start_char"]
        prev_body, cur_body = body_only(prev.text), body_only(cur.text)
        dup_len = 0
        for length in range(min(len(prev_body), len(cur_body)), 0, -1):
            if prev_body[-length:] == cur_body[:length]:
                dup_len = length
                break
        if dup_len == 0:
            continue
        assert cur_start < prev_end, (
            f"chunk {i} genuinely duplicates {dup_len} chars from chunk {i - 1} at the "
            f"seam, but the recorded span starts at {cur_start} while the previous "
            f"chunk's recorded span ends at {prev_end} -- the span does not describe "
            "the text that was actually emitted."
        )


# ── classify_section_type ────────────────────────────────────────────────────

@pytest.mark.parametrize("header_path, expected", [
    ([], ""),
    (["Abstract"], "abstract"),
    (["ABSTRACT"], "abstract"),
    (["abstract"], "abstract"),
    (["1. Introduction"], "introduction"),
    (["Introduction"], "introduction"),
    (["Methods"], "methods"),
    (["Materials and Methods"], "methods"),
    (["Methodology"], "methods"),
    (["3. Methods"], "methods"),
    (["Results"], "results"),
    (["Results and Discussion"], "results"),
    (["4. Results"], "results"),
    (["Discussion"], "discussion"),
    (["5. Discussion"], "discussion"),
    (["Conclusion"], "conclusion"),
    (["Conclusions"], "conclusion"),
    (["6. Conclusion"], "conclusion"),
    (["References"], "references"),
    (["Reference"], "references"),
    (["Acknowledgements"], "acknowledgements"),
    (["Acknowledgments"], "acknowledgements"),
    (["Appendix A"], "appendix"),
    (["Appendices"], "appendix"),
    (["Related Work"], "related_work"),
    (["Background"], "related_work"),
    (["Prior Work"], "related_work"),
    (["Evaluation"], "results"),
    (["Experiments"], "results"),
    (["4 Evaluation"], "results"),
    (["Experimental Results"], "results"),
    (["Empirical Study"], "results"),
    (["Findings"], "results"),
    (["Approach"], "methods"),
    (["Algorithm"], "methods"),
    (["System Design"], "methods"),
    (["Architecture"], "methods"),
    (["Future Work"], "conclusion"),
    (["Summary"], "conclusion"),
    (["Introduction", "Background"], "related_work"),
    (["References", "Cited Works"], "references"),
])
def test_classify_section_type(header_path, expected):
    assert classify_section_type(header_path) == expected


# ── section_type in metadata ─────────────────────────────────────────────────

@pytest.mark.parametrize("header_path, expected", [
    (["Abstract"], "abstract"),
    ([], ""),
    (["Related Work"], "related_work"),
])
def test_make_chunk_section_type(header_path, expected):
    chunker = SemanticMarkdownChunker(chunk_size=512)
    chunk = chunker._make_chunk("text", 0, {}, header_path)
    assert chunk.metadata["section_type"] == expected


def test_full_chunk_pipeline_has_section_type(chunker):
    chunks = chunker.chunk("# Abstract\n\nThis paper presents...\n\n# References\n\n[1] Foo et al.", {})
    for c in chunks:
        assert "section_type" in c.metadata


def test_naive_fallback_has_section_type(monkeypatch):
    monkeypatch.setattr(md_mod, "MARKDOWN_IT_AVAILABLE", False)
    chunker = SemanticMarkdownChunker(chunk_size=50)
    chunker.md = None
    chunks = chunker.chunk("Some content here.\n\nMore content.", {})
    for c in chunks:
        assert c.metadata.get("section_type") == ""


# ── nexus-cd1k0.12 / .13 ─────────────────────────────────────────────────────


def test_fence_keeps_its_markup_and_language_tag():
    """A markdown-it fence token's .content is the code body only, so the
    chunk lost its backticks and language and has_code_blocks was never
    true on the semantic path. Reproduced pre-fix."""
    from nexus.md_chunker import SemanticMarkdownChunker  # noqa: PLC0415 — test-local import, same idiom as this file's siblings

    md = "# H\n\nText.\n\n```python\nprint('hi')\n```\n"
    chunks = SemanticMarkdownChunker().chunk(md, {})
    assert chunks, "one chunk expected"
    text = "\n".join(c.text for c in chunks)
    assert "```python\nprint('hi')\n```" in text, text
    assert any(c.metadata["has_code_blocks"] for c in chunks)


def test_naive_chunking_emits_no_overlap_only_tail():
    """Once a window reached EOF the next start (end - overlap) still landed
    past start, emitting a chunk that was only the previous chunk's overlap
    tail: a 360-char document yielded 359 and 164 chars. The sibling fix
    482c4bb57 in pdf_chunker never reached this file."""
    from nexus.md_chunker import SemanticMarkdownChunker  # noqa: PLC0415 — test-local import, same idiom as this file's siblings

    short = "tiny doc " * 40
    chunks = SemanticMarkdownChunker()._naive_chunking(short, {})
    assert [len(c.text) for c in chunks] == [len(short.strip())], [len(c.text) for c in chunks]


# ── no blank chunks (nexus-emptychunk-client) ────────────────────────────────

def _assert_no_blank_contiguous(chunks):
    assert chunks, "expected at least one chunk"
    for c in chunks:
        assert c.text.strip(), f"blank chunk emitted: {c.text!r}"
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert [c.metadata["chunk_index"] for c in chunks] == list(range(len(chunks)))


def test_empty_heading_emits_no_blank_chunk():
    """An empty heading (`### ` with no text or body) used to yield a "" chunk;
    Voyage rejects empty strings with a 400 and the whole manifest write
    failed, leaving the document with zero chunks."""
    chunks = SemanticMarkdownChunker().chunk(
        "## A\n\nx\n\n### \n\n#### B\n\ny", {}
    )
    _assert_no_blank_contiguous(chunks)
    assert [c.text for c in chunks] == ["## A\n\nx", "#### B\n\ny"]


@pytest.mark.parametrize("blank_section", [
    "### \n",
    "###    \n",
    "### \n\n   \n",
    "### \n\n> \n",
    "### \n\n- \n",
])
def test_blank_section_emits_no_blank_chunk(blank_section):
    text = f"# Top\n\nintro\n\n{blank_section}\n## Next\n\nbody\n"
    chunks = SemanticMarkdownChunker().chunk(text, {})
    _assert_no_blank_contiguous(chunks)
    joined = "\n".join(c.text for c in chunks)
    assert "intro" in joined and "body" in joined


def test_oversized_split_emits_no_blank_pieces():
    """The byte-cap post-pass cuts a fence kept whole; a run of newlines longer
    than the cap used to produce whitespace-only middle pieces."""
    from nexus.db.limits import SAFE_CHUNK_BYTES  # noqa: PLC0415 — test-local import, same idiom as this file's siblings

    text = "# T\n\n```\na" + "\n" * (3 * SAFE_CHUNK_BYTES) + "b\n```\n"
    chunks = SemanticMarkdownChunker().chunk(text, {})
    _assert_no_blank_contiguous(chunks)
    joined = "".join(c.text for c in chunks)
    assert "a" in joined and "b" in joined


@pytest.mark.parametrize("text", ["###\n", "### \n#### \n", "# \n\n## \n"])
def test_document_of_only_blank_headings_chunks_to_nothing(text):
    assert SemanticMarkdownChunker().chunk(text, {}) == []


def test_no_blank_chunk_for_any_seeded_blank_heavy_document():
    """Seeded fuzz over blank headings, empty list items and quotes, whitespace
    runs and fences at tiny chunk sizes, so the section splitter's flush is
    reached too. The one filter is ``_split_oversized_chunks``; without it the
    chunker emits a blank chunk for hundreds of these seeds."""
    import random  # noqa: PLC0415 — test-local import, same idiom as this file's siblings

    frags = ["#", "##", "### ", "> ", "- ", "   ", "\n", "\n\n", "x", "word ", "```\n", "1. ", "| ", " \t"]
    checked = 0
    for seed in range(400):
        rng = random.Random(seed)
        text = "".join(rng.choice(frags) for _ in range(rng.randint(1, 25)))
        for size in (5, 10):
            chunks = SemanticMarkdownChunker(chunk_size=size, chunk_overlap=0).chunk(text, {})
            checked += 1
            for c in chunks:
                assert c.text.strip(), (seed, size, text, c.text)
            assert [c.chunk_index for c in chunks] == list(range(len(chunks))), (seed, size)
            assert [c.metadata["chunk_index"] for c in chunks] == list(range(len(chunks))), (seed, size)
    assert checked == 800
