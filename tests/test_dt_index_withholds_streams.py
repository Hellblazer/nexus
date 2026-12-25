# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the silencing of a withheld record does to the process around it (nexus-1gmnm).

These need a process of their own: a library that is first imported while the streams are silenced keeps
the stream it saw, and one imported earlier holds the real one. Real PyMuPDF does both. The child runs
``nx dt index`` on fake records, with the real pymupdf extractor as the indexer.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

UUID_A = "8EDC855D-213F-40AD-A9CF-9543CC76476B"
UUID_B = "1F05B518-6F8C-4020-B511-40EE0FF79EDD"

_DRIVER = '''
import json, pathlib, sys
import nexus.commands.dt as dtcmd
import nexus.doc_sensitivity as ds
import nexus.sensitive_write as sw
from nexus import pdf_stack
from nexus.devonthink import DtRecord

spec = json.loads(sys.argv[1])

class Catalog:
    def by_source_uri(self, uri):
        return None
    def resolve_many(self, tumblers):
        return {}

ds._catalog_reader = lambda: Catalog()
sw.require_sensitive_engine = lambda what: None
pdf_stack.ensure_or_exit = lambda *a, **k: None
pdf_stack.refuse_bad_mineru_bounds = lambda *a, **k: None
dtcmd._gather_records = lambda **kw: [DtRecord(u, p, excluded=e) for u, p, e in spec["records"]]
dtcmd._dt_record_facts = lambda uuid: None
dtcmd._stamp_page_gap = lambda *a, **k: False
dtcmd.sensitive_write_kwargs = lambda *a, **k: {}

def index(uuid, path, **kw):
    from nexus.pdf_extractor import PDFExtractor
    assert uuid != spec["records"][0][0] or "pymupdf" not in sys.modules, "pymupdf was imported before the run"
    text = PDFExtractor().extract(pathlib.Path(path), extractor="pymupdf").text
    (pathlib.Path(spec["out"]) / uuid).write_text(text)
    return True, 1, [1, 2]

dtcmd._index_record = index
from nexus.cli import main
sys.argv = ["nx", "dt", "index", "--uuid", spec["records"][0][0],
            "--collection", "docs__withhold__bge-base-en-v15-768__v1", "--extractor", "pymupdf"]
main()
'''

_GOOD = [b"BT /F1 12 Tf 10 100 Td (page two text) Tj ET"]
#: Page 1 has an operator MuPDF reports, quoting it: content of the document in a diagnostic.
_BAD = [b"BT /F1 12 Tf 10 100 Td (page one text) Tj ET zanzibar_op ) ] >>", *_GOOD]


def _pdf(path: Path, pages: list[bytes]) -> str:
    kids = b" ".join(b"%d 0 R" % (3 + 2 * i) for i in range(len(pages)))
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % len(pages)]
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    for i, content in enumerate(pages):
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << /Font << /F1 " + font
                    + b" >> >> /Contents %d 0 R >>" % (4 + 2 * i))
        objs.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
    out = b"%PDF-1.7\n"
    for number, obj in enumerate(objs, 1):
        out += b"%d 0 obj\n" % number + obj + b"\nendobj\n"
    path.write_bytes(out + b"trailer\n<< /Root 1 0 R /Size %d >>\n%%%%EOF\n" % (len(objs) + 1))
    return str(path)


def _run(tmp_path: Path, records: list[tuple[str, str, bool]], *, claude_code: bool = True):
    out = tmp_path / ("cc" if claude_code else "terminal")
    out.mkdir()
    driver = tmp_path / "driver.py"
    driver.write_text(_DRIVER)
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "NX_SERVICE_URL", "NX_SERVICE_TOKEN")}
    env |= {"NX_LOCAL": "1", "HOME": str(tmp_path), "NEXUS_CONFIG_DIR": str(tmp_path / "cfg")}
    if claude_code:
        env["CLAUDECODE"] = "1"
    done = subprocess.run(
        [sys.executable, str(driver), json.dumps({"records": records, "out": str(out)})],
        env=env, capture_output=True, text=True, timeout=90, check=False,
    )
    return done, out


def test_a_library_first_imported_under_a_withheld_record_still_works_for_the_next(tmp_path):
    secret = _pdf(tmp_path / "secret.pdf", _GOOD)
    plain = _pdf(tmp_path / "plain.pdf", _BAD)

    done, out = _run(tmp_path, [(UUID_A, secret, True), (UUID_B, plain, False)])

    said = done.stdout + done.stderr
    assert done.returncode == 0, said
    text = (out / UUID_B).read_text()
    assert "page one text" in text and "page two text" in text, said
    assert "closed file" not in said and "SystemError" not in said, said
    assert f"  {UUID_A}: indexed (page coverage not checked)" in done.stdout.splitlines(), said


def test_a_library_already_holding_the_real_streams_says_nothing_of_a_withheld_record(tmp_path):
    plain = _pdf(tmp_path / "plain.pdf", _GOOD)
    secret = _pdf(tmp_path / "secret.pdf", _BAD)
    records = [(UUID_A, plain, False), (UUID_B, secret, True)]

    terminal, _ = _run(tmp_path, records, claude_code=False)
    done, out = _run(tmp_path, records)

    assert "zanzibar_op" in terminal.stdout + terminal.stderr, "the diagnostic this test hides is not printed at all"
    assert done.returncode == 0, done.stdout + done.stderr
    assert "page one text" in (out / UUID_B).read_text()
    assert "zanzibar_op" not in done.stdout + done.stderr, done.stdout + done.stderr
