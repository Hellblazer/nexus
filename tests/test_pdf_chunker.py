"""AC4: PDFChunker — sentence-boundary splitting, overlap, page number lookup,
and section-type tagging from heading detection."""
from nexus.pdf_chunker import PDFChunker, TextChunk, _extract_headings


def test_chunk_short_text_produces_single_chunk():
    """Text under chunk_chars returns exactly one chunk."""
    chunker = PDFChunker(chunk_chars=500)
    chunks = chunker.chunk("Hello world.", {})
    assert len(chunks) == 1
    assert chunks[0].text == "Hello world."
    assert chunks[0].chunk_index == 0


def test_chunk_sentence_boundary_respected():
    """Chunker breaks at '. ' when it falls within the last-20% search window."""
    # ". " at position 36 lands in the [32, 40] search window for chunk_chars=40
    chunker = PDFChunker(chunk_chars=40, overlap_percent=0.1)
    text = "Longer sentence text here more text. Short."
    chunks = chunker.chunk(text, {})
    # First chunk should end at the sentence boundary (period), not mid-word
    assert chunks[0].text.endswith(".")


def test_chunk_returns_textchunk_instances():
    """chunk() returns list of TextChunk dataclass objects."""
    chunker = PDFChunker(chunk_chars=500)
    chunks = chunker.chunk("content", {})
    assert all(isinstance(c, TextChunk) for c in chunks)


# ── Phase 2c: byte cap post-pass ──────────────────────────────────────────────

def test_pdf_chunker_byte_cap_enforced() -> None:
    """Chunks exceeding SAFE_CHUNK_BYTES must be truncated in the post-pass."""
    from nexus.db.limits import SAFE_CHUNK_BYTES
    # chunk_chars > SAFE_CHUNK_BYTES forces chunks that exceed the byte cap.
    big_text = "a" * 20_000  # 20 KB ASCII
    chunker = PDFChunker(chunk_chars=15_000)  # 15 KB per chunk > 12 288
    chunks = chunker.chunk(big_text, {})

    assert len(chunks) >= 1
    for c in chunks:
        assert len(c.text.encode()) <= SAFE_CHUNK_BYTES, (
            f"PDF chunk exceeds SAFE_CHUNK_BYTES: {len(c.text.encode())} bytes (limit {SAFE_CHUNK_BYTES})"
        )


def test_pdf_chunker_byte_cap_splits_without_losing_text() -> None:
    """nexus-2s91y: the byte cap used to cut an oversized chunk's tail off,
    and the overlap window did not recover it. Multi-byte text makes the
    split land near UTF-8 boundaries, which must not drop a character."""
    from nexus.db.limits import SAFE_CHUNK_BYTES
    markers = [f"é{i:05d}" for i in range(3000)]
    chunks = PDFChunker(chunk_chars=20_000).chunk(" ".join(markers), {})

    joined = " ".join(c.text for c in chunks)
    missing = [m for m in markers if m not in joined]
    assert not missing, f"{len(missing)} markers dropped, first {missing[:3]}"
    for c in chunks:
        assert len(c.text.encode()) <= SAFE_CHUNK_BYTES
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert [c.metadata["chunk_index"] for c in chunks] == list(range(len(chunks)))


# ── nexus-nd3e: default overlap must be 300 chars (20% of 1500) ─────────────


def test_pdf_chunker_default_overlap_is_300_chars():
    """Default PDFChunker overlap must be 300 chars (20% of 1500-char default)."""
    chunker = PDFChunker()
    assert chunker.overlap_chars == 300, (
        f"Expected overlap_chars=300 (0.20 * 1500), got {chunker.overlap_chars}"
    )


# ── nexus-yrc7q #9: no duplicate tail chunk ──────────────────────────────────
#
# When the current window's end reaches EOF, next_start = end - overlap_chars
# was still computed and could be > start, so the loop ran one more time and
# emitted a chunk consisting solely of the previous chunk's overlap tail: an
# extra T3 row/embedding per document, a redundant fragment hit in search.

def test_pdf_chunker_no_duplicate_tail_chunk():
    """A chunk that reaches EOF must be the only one that does."""
    text = " ".join(f"Sentence number {i} is here." for i in range(120))[:3000]
    chunks = PDFChunker().chunk(text, {})
    ends_at_eof = [c for c in chunks if c.metadata["chunk_end_char"] == len(text)]
    assert len(ends_at_eof) == 1, (
        f"expected exactly one chunk reaching EOF (len={len(text)}), got "
        f"{len(ends_at_eof)}: "
        f"{[(c.metadata['chunk_start_char'], c.metadata['chunk_end_char']) for c in chunks]}"
    )


# ── Section-type tagging (RDR-089 follow-up — close metadata gap) ────────────


def test_extract_headings_detects_markdown_headings():
    """Markdown ``# Heading`` lines from MinerU are detected."""
    text = "# Abstract\n\nThis paper does X.\n\n## 1 Introduction\n\nBackground."
    headings = _extract_headings(text)
    titles = [h[1] for h in headings]
    assert "Abstract" in titles
    assert "1 Introduction" in titles


def test_extract_headings_detects_numbered_academic_headings():
    """``1 Introduction`` / ``2.3 Methods`` style headings (PyMuPDF raw text)."""
    text = (
        "Some preamble text.\n"
        "1 Introduction\n\nContent of intro.\n\n"
        "2.3 Method Overview\n\nMethod content."
    )
    headings = _extract_headings(text)
    titles = [h[1] for h in headings]
    assert "1 Introduction" in titles
    assert "2.3 Method Overview" in titles


def test_extract_headings_detects_bare_section_labels():
    """Bare-word section labels (Abstract, References, Acknowledgements)."""
    text = "Abstract\n\nThis is the abstract.\n\nReferences\n\n[1] Smith et al."
    headings = _extract_headings(text)
    titles = [h[1] for h in headings]
    assert "Abstract" in titles
    assert "References" in titles


def test_chunker_tags_section_type_from_markdown():
    """PDFChunker tags every chunk with the section_type derived from the
    most recent heading (markdown style)."""
    text = (
        "# Abstract\n\n" + "Abstract content. " * 30
        + "\n\n# 1 Introduction\n\n" + "Intro content. " * 30
        + "\n\n# 2 Methods\n\n" + "Methods content. " * 30
    )
    chunker = PDFChunker(chunk_chars=200)
    chunks = chunker.chunk(text, {})
    section_types = {c.metadata["section_type"] for c in chunks}
    assert "abstract" in section_types
    assert "introduction" in section_types
    assert "methods" in section_types


def test_chunker_tags_section_title_with_raw_heading_text():
    """section_title carries the raw heading text (for display / citation).
    For top-level headings the chain is just the single heading."""
    text = "# 1 Introduction\n\n" + "Content. " * 100
    chunker = PDFChunker(chunk_chars=200)
    chunks = chunker.chunk(text, {})
    assert all(c.metadata["section_title"] == "1 Introduction" for c in chunks)
    assert all(c.metadata["section_type"] == "introduction" for c in chunks)


def test_chunker_section_title_is_hierarchical_path():
    """section_title carries the full ancestor chain joined with " > "
    (matches SemanticMarkdownChunker convention)."""
    text = (
        "# 3 METHODOLOGY\n\nIntro.\n\n"
        "# 3.1 Chunked Attention\n\n" + "Subsection. " * 80
    )
    chunker = PDFChunker(chunk_chars=200)
    chunks = chunker.chunk(text, {})
    sub_chunks = [c for c in chunks if " > " in c.metadata["section_title"]]
    assert sub_chunks, "Expected at least one chunk under 3.1 with hierarchical title"
    assert sub_chunks[0].metadata["section_title"] == "3 METHODOLOGY > 3.1 Chunked Attention"


def test_chunker_tags_empty_section_when_no_headings():
    """Documents without detectable headings get section_type=''/section_title=''."""
    text = "Just paragraphs. No headings to be found here. " * 50
    chunker = PDFChunker(chunk_chars=200)
    chunks = chunker.chunk(text, {})
    assert all(c.metadata["section_type"] == "" for c in chunks)
    assert all(c.metadata["section_title"] == "" for c in chunks)


def test_subsections_inherit_section_type_from_parent():
    """A 3.1 subsection inherits 'methods' from its 3 METHODOLOGY parent
    rather than falling to 'other'. Dotted-numeral hierarchy walk."""
    text = (
        "# 3 METHODOLOGY\n\nTop-level method intro.\n\n"
        "# 3.1 Chunked Attention\n\n" + "Subsection one. " * 80
        + "\n\n# 3.2 Differential Attention\n\n" + "Subsection two. " * 80
    )
    chunker = PDFChunker(chunk_chars=200)
    chunks = chunker.chunk(text, {})
    types = [c.metadata["section_type"] for c in chunks]
    # Every chunk under 3.x should classify as methods, not 'other'.
    assert "methods" in types
    # The subsections themselves should not show as 'other'.
    # Section titles are now hierarchical ("3 METHODOLOGY > 3.1 ...");
    # match on the leaf segment.
    subsection_types = {
        c.metadata["section_type"]
        for c in chunks
        if c.metadata["section_title"].endswith(" > 3.1 Chunked Attention")
        or c.metadata["section_title"].endswith(" > 3.2 Differential Attention")
    }
    assert subsection_types == {"methods"}, (
        f"Subsections must inherit 'methods'; got {subsection_types}"
    )


def test_deep_hierarchy_walks_to_top_level():
    """3.1.2 walks through 3.1 to find 3 METHODOLOGY → methods."""
    text = (
        "# 3 METHODOLOGY\n\nIntro.\n\n"
        "# 3.1 Approach\n\nSubsection.\n\n"
        "# 3.1.2 Deep Detail\n\n" + "Deep nested content. " * 80
    )
    chunker = PDFChunker(chunk_chars=200)
    chunks = chunker.chunk(text, {})
    deep_chunks = [
        c for c in chunks
        if c.metadata["section_title"].endswith(" > 3.1.2 Deep Detail")
    ]
    assert deep_chunks
    assert all(c.metadata["section_type"] == "methods" for c in deep_chunks)
    # The chain must include all three ancestors.
    assert all(
        c.metadata["section_title"]
        == "3 METHODOLOGY > 3.1 Approach > 3.1.2 Deep Detail"
        for c in deep_chunks
    )


def test_chunker_pre_heading_chunks_get_empty_section():
    """Chunks that fall before the first heading carry empty section
    metadata (the title page of an academic paper, for example)."""
    text = "Title page content. " * 30 + "\n\n# 1 Introduction\n\n" + "Intro. " * 30
    chunker = PDFChunker(chunk_chars=200)
    chunks = chunker.chunk(text, {})
    # First chunk is before the heading
    assert chunks[0].metadata["section_type"] == ""
    # Some later chunk hits the introduction
    intro_types = [c.metadata["section_type"] for c in chunks if c.metadata["section_type"] == "introduction"]
    assert intro_types, "Expected at least one chunk tagged 'introduction'"


# ── nexus-jd8fi: HTML tables from MinerU survive the window ──────────────────

def _row(label: str, value: str) -> str:
    return f"<tr><td>{label}</td><td>{value}</td></tr>"


def _table(rows: int, label: str = "Detector") -> str:
    body = "".join(_row(f"{label}-{i}", f"{i * 11}.{i}%") for i in range(rows))
    return f"<table><tr><td>Detector</td><td>FPR</td></tr>{body}</table>"


def test_table_that_fits_is_pushed_whole_into_the_next_chunk() -> None:
    prose = "Prose sentence number one. " * 8  # 216 chars
    table = _table(6)                            # ~330 chars
    text = prose + table + "\nTable 12. Detectors.\n" + "Trailing prose. " * 4
    chunker = PDFChunker(chunk_chars=400, overlap_percent=0.1)
    chunks = chunker.chunk(text, {})
    tables = [c for c in chunks if "<table>" in c.text]
    assert len(tables) == 1
    assert tables[0].text.count("<table>") == 1 and "</table>" in tables[0].text
    # Every cell is in the same chunk as its header.
    assert "Detector-5" in tables[0].text and "<td>FPR</td>" in tables[0].text
    # No chunk carries a torn table.
    for c in chunks:
        assert c.text.count("<table>") == c.text.count("</table>"), c.text


def test_oversized_table_breaks_at_rows_and_repeats_header() -> None:
    table = _table(40)  # ~1800 chars
    text = "Intro. " + table + " Outro sentence."
    chunker = PDFChunker(chunk_chars=500, overlap_percent=0.2)
    chunks = chunker.chunk(text, {})
    table_chunks = [c for c in chunks if "<td>" in c.text]
    assert len(table_chunks) >= 3
    for c in table_chunks:
        # Never cut inside a tag or a cell: the chunk text ends on a row (or
        # the table's own close) and starts on a row or the header.
        assert c.text.rstrip().endswith(("</tr>", "</table>", "Outro sentence.")), c.text[-60:]
        assert "<td>FPR</td>" in c.text, "continuation chunk lost its header row"
    # Every row is present exactly once across the chunks (no overlap
    # duplication of table rows, no dropped rows).
    joined = "".join(c.text for c in table_chunks)
    for i in range(40):
        assert joined.count(f"<td>Detector-{i}</td>") == 1, i
    # Offsets still index the source text: chunk_start_char lands on a row.
    for c in table_chunks[1:]:
        assert text[c.metadata["chunk_start_char"]:].startswith("<tr>")


def test_sentence_boundary_inside_a_table_is_not_used() -> None:
    # A cell containing ". " must not attract the sentence-boundary search.
    table = "<table><tr><td>Note</td></tr><tr><td>See sec. 3 for detail</td></tr></table>"
    text = "Lead in text here. " * 3 + table + " After. " * 3
    chunker = PDFChunker(chunk_chars=len("Lead in text here. " * 3) + len(table) - 10, overlap_percent=0.1)
    chunks = chunker.chunk(text, {})
    for c in chunks:
        assert c.text.count("<table>") == c.text.count("</table>"), c.text


def test_prose_without_tables_is_unchanged_by_table_rules() -> None:
    text = "Sentence one is here. " * 60
    before = PDFChunker(chunk_chars=300, overlap_percent=0.2).chunk(text, {})
    assert all("<table>" not in c.text for c in before)
    assert len(before) > 1
    # Overlap still applies to prose: consecutive chunks share text.
    assert before[1].metadata["chunk_start_char"] < before[0].metadata["chunk_end_char"]


def test_pdf_chunker_post_pass_drops_blank_pieces_and_stays_dense(monkeypatch) -> None:
    """The embedder rejects "" and whitespace. A byte-cap split that cuts a run
    of whitespace into blank pieces must not emit them, and chunk_index (and its
    metadata twin) stays dense after the drop."""
    import nexus.pdf_chunker as pdf_mod
    from nexus.db.limits import SAFE_CHUNK_BYTES

    monkeypatch.setattr(
        pdf_mod, "split_text_to_limits", lambda text, max_bytes, window=None: ["first", "  \n", "", "last"],
    )
    chunks = PDFChunker(chunk_chars=SAFE_CHUNK_BYTES * 2).chunk("a" * (SAFE_CHUNK_BYTES + 100), {})
    assert [c.text for c in chunks] == ["first", "last"]
    assert [c.chunk_index for c in chunks] == [0, 1]
    assert [c.metadata["chunk_index"] for c in chunks] == [0, 1]
