"""office_read 只读解析入口：固定参数形态、拒绝写选项、docx 附带 Word 批注。"""

from __future__ import annotations

import sys
import zipfile
from types import SimpleNamespace

import pytest

from vega import office_read


def _docx(path, comments: str | None = None) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        if comments is not None:
            zf.writestr("word/comments.xml", comments)


def test_main_rejects_extra_args_options_and_unknown_kind(tmp_path, capsys):
    docx = tmp_path / "a.docx"
    _docx(docx)
    assert office_read.main([]) == 2
    assert office_read.main(["docx", str(docx), "-o", str(tmp_path / "x")]) == 2
    assert office_read.main(["docx", "-o"]) == 2
    assert office_read.main(["exe", str(docx)]) == 2
    assert office_read.main(["docx", str(tmp_path / "missing.docx")]) == 1
    err = capsys.readouterr().err
    assert "用法" in err and "文件不存在" in err
    assert not (tmp_path / "x").exists()


def test_docx_runs_pandoc_on_stdin_and_appends_word_comments(tmp_path, monkeypatch, capsys):
    docx = tmp_path / "PRD.docx"
    comments = (
        '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:comment w:id="1" w:author="张三" w:date="2026-12-17T10:00:00Z">'
        "<w:p><w:r><w:t>1221新增：缓存命中率</w:t></w:r></w:p></w:comment></w:comments>"
    )
    _docx(docx, comments)
    seen: dict = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        seen.update(kw)
        return SimpleNamespace(returncode=0, stdout=b"# Title\n\nbody\n", stderr=b"")

    monkeypatch.setattr(office_read.subprocess, "run", fake_run)
    assert office_read.main(["docx", str(docx)]) == 0
    out = capsys.readouterr().out
    assert seen["cmd"] == ["pandoc", "-f", "docx", "-t", "markdown"]
    assert seen["input"] == docx.read_bytes()
    assert "# Title" in out and "## Word 批注" in out
    assert "1221新增：缓存命中率" in out and "张三" in out


def test_docx_without_comments_prints_markdown_only(tmp_path, monkeypatch, capsys):
    docx = tmp_path / "plain.docx"
    _docx(docx)
    monkeypatch.setattr(
        office_read.subprocess,
        "run",
        lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=b"hello", stderr=b""),
    )
    assert office_read.main(["docx", str(docx)]) == 0
    assert capsys.readouterr().out == "hello\n"


def test_xlsx_uses_markitdown_stdout_api(tmp_path, monkeypatch, capsys):
    xlsx = tmp_path / "t.xlsx"
    xlsx.write_bytes(b"PK\x03\x04")
    seen: dict = {}

    class FakeMD:
        def convert(self, path):
            seen["path"] = path
            return SimpleNamespace(text_content="| a |\n| 1 |\n")

    monkeypatch.setitem(sys.modules, "markitdown", SimpleNamespace(MarkItDown=FakeMD))
    assert office_read.main(["xlsx", str(xlsx)]) == 0
    assert seen["path"] == str(xlsx.resolve())
    assert "| a |" in capsys.readouterr().out


def test_pptx_and_pdf_call_read_only_commands(tmp_path, monkeypatch, capsys):
    deck = tmp_path / "d.pptx"
    deck.write_bytes(b"PK\x03\x04")
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF")
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=f"OUT-{len(calls)}".encode(), stderr=b"")

    monkeypatch.setattr(office_read.subprocess, "run", fake_run)
    assert office_read.main(["pptx", str(deck)]) == 0
    assert office_read.main(["pdf", str(pdf)]) == 0
    assert "OUT-1" in capsys.readouterr().out
    assert calls[0][0] == sys.executable and calls[0][1].endswith("scripts/slide_text.py")
    assert calls[0][2] == str(deck.resolve())
    assert calls[1] == ["pdftotext", "-layout", str(pdf.resolve()), "-"]


def test_parse_failure_returns_error_without_traceback(tmp_path, monkeypatch, capsys):
    pdf = tmp_path / "bad.pdf"
    pdf.write_bytes(b"x")
    monkeypatch.setattr(
        office_read.subprocess,
        "run",
        lambda cmd, **kw: SimpleNamespace(returncode=1, stdout=b"", stderr=b"boom"),
    )
    assert office_read.main(["pdf", str(pdf)]) == 1
    cap = capsys.readouterr()
    assert cap.out == "" and "boom" in cap.err


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pptx", "pdf"])
def test_kind_is_required(kind):
    assert kind in office_read._KINDS
