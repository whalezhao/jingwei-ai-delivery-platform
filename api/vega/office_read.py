"""需求对话的只读 Office/PDF 解析入口（`python -m vega.office_read <类型> <路径>`）。

为什么不用裸 pandoc/markitdown 命令做白名单：Claude Code 的 Bash 权限模式只支持
前缀通配，`pandoc -t markdown *` 仍能匹配后面追加 `-o 文件` 的写命令。这里把参数
收窄成「类型 + 单个文件路径」，所有输出固定到 stdout，不接受任何额外参数/选项，
内部再调用 document-skills 对应的 pandoc / markitdown / slide_text.py / pdftotext。
docx 额外把 word/comments.xml 的 Word 批注附在末尾（pandoc 读不到批注）。
"""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree

_KINDS = ("docx", "xlsx", "pptx", "pdf")
_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _run(cmd: list[str], *, input_bytes: bytes | None = None, timeout: int = 120) -> str:
    proc = subprocess.run(cmd, input=input_bytes, capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"{cmd[0]} 解析失败（退出码 {proc.returncode}）：{err[-500:]}")
    return proc.stdout.decode("utf-8", errors="replace")


def _docx_comments(markdown: str, path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/comments.xml")
    except (KeyError, zipfile.BadZipFile):
        return markdown
    root = ElementTree.fromstring(xml)
    lines: list[str] = []
    for c in root.findall(f"{_W_NS}comment"):
        text = "".join(t.text or "" for t in c.iter(f"{_W_NS}t")).strip()
        if not text:
            continue
        meta = " ".join(x for x in (c.get(f"{_W_NS}author"), c.get(f"{_W_NS}date")) if x)
        lines.append(f"- {f'[{meta}] ' if meta else ''}{text}")
    if not lines:
        return markdown
    return f"{markdown.rstrip()}\n\n## Word 批注\n" + "\n".join(lines) + "\n"


def _read_docx(path: Path) -> str:
    md = _run(["pandoc", "-f", "docx", "-t", "markdown"], input_bytes=path.read_bytes())
    return _docx_comments(md, path)


def _read_xlsx(path: Path) -> str:
    from markitdown import MarkItDown  # 延迟导入：未装 markitdown 的环境仍可跑单测

    result = MarkItDown().convert(str(path))
    return result.text_content or ""


def _slide_text_script() -> str:
    installed = Path("/opt/document-skills/pptx/scripts/slide_text.py")
    if installed.is_file():
        return str(installed)
    # 本地开发（未构建镜像）退回仓库 vendored 脚本
    return str(Path(__file__).resolve().parent.parent / "vendor/document-skills/pptx/scripts/slide_text.py")


def _read_pptx(path: Path) -> str:
    return _run([sys.executable, _slide_text_script(), str(path)])


def _read_pdf(path: Path) -> str:
    return _run(["pdftotext", "-layout", str(path), "-"])


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] not in _KINDS or args[1].startswith("-"):
        print(f"用法: python -m vega.office_read {{{'|'.join(_KINDS)}}} <文件路径>", file=sys.stderr)
        return 2
    kind, raw = args
    path = Path(raw).expanduser().resolve()
    if not path.is_file():
        print(f"文件不存在: {path}", file=sys.stderr)
        return 1
    try:
        text = {
            "docx": _read_docx,
            "xlsx": _read_xlsx,
            "pptx": _read_pptx,
            "pdf": _read_pdf,
        }[kind](path)
    except Exception as e:  # noqa: BLE001 解析失败把原因直接反馈给模型
        print(str(e), file=sys.stderr)
        return 1
    sys.stdout.write(text)
    if text and not text.endswith("\n"):
        sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
