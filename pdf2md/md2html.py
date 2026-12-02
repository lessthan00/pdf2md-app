"""零依赖 Markdown → HTML 渲染器。

marker 的输出是 GitHub 风格 Markdown（标题/表格/列表/代码/图片，公式保留为 TeX）。
这里自己实现一个够用的子集，避免为了一个 HTML 预览再往安装包里塞依赖。

支持：ATX 标题、围栏代码、GFM 表格、有序/无序嵌套列表、任务列表、引用、
分割线、图片（可内嵌 base64）、链接、粗体/斜体/删除线/行内代码、$TeX$ 公式、
自动生成侧边目录、<br> 与 <sup>/<sub> 少量 HTML 白名单。
"""

from __future__ import annotations

import base64
import html
import re
from pathlib import Path

__all__ = ["render_html", "render_fragment"]

_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*([^`~]*)$")
_LIST_RE = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$")
_QUOTE_RE = re.compile(r"^\s{0,3}>\s?(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
_MATH_BLOCK_OPEN_RE = re.compile(r"^\s*\$\$\s*$")
_MATH_BLOCK_ONE_RE = re.compile(r"^\s*\$\$(.+?)\$\$\s*$")
_HTML_TAG_RE = re.compile(r"^\s*</?(br|sup|sub|b|i|em|strong|u|s|mark|small|kbd|code|span|div)\b[^>]*>", re.I)

_INLINE_RE = re.compile(
    r"""
    (?P<code>`([^`\n]+)`)
  | (?P<img>!\[(?P<img_alt>[^\]]*)\]\(\s*(?P<img_src><[^>]*>|[^)\s]+)(?:\s+["'](?P<img_title>[^"']*)["'])?\s*\))
  | (?P<link>\[(?P<link_text>[^\]]*)\]\(\s*(?P<link_href><[^>]*>|(?:[^()\s]|\([^)]*\))+)(?:\s+["'](?P<link_title>[^"']*)["'])?\s*\))
  | (?P<math>\$\$(?P<math_block>[^$]+?)\$\$|\$(?P<math_inline>[^$\n]+?)\$)
  | (?P<strong>\*\*(?P<strong_star>[^*]+?)\*\*|__(?P<strong_bar>[^_]+?)__)
  | (?P<del>~~(?P<del_text>[^~]+?)~~)
  | (?P<em>(?<![\w*])\*(?P<em_star>[^*\n]+?)\*(?![\w*])|(?<![\w_])_(?P<em_bar>[^_\n]+?)_(?![\w_]))
    """,
    re.X,
)

_TASK_RE = re.compile(r"^\[([ xX])\]\s+(.*)$")


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def _esc_attr(text: str) -> str:
    return html.escape(text, quote=True)


def _slug(text: str, used: set[str]) -> str:
    base = re.sub(r"[^\w\u3400-\u9fff\- ]+", "", text, flags=re.UNICODE).strip().lower()
    base = re.sub(r"\s+", "-", base) or "section"
    slug = base
    index = 2
    while slug in used:
        slug = f"{base}-{index}"
        index += 1
    used.add(slug)
    return slug


class _ImageInliner:
    def __init__(self, base_dir: Path | None, enabled: bool) -> None:
        self.base_dir = base_dir
        self.enabled = enabled
        self.parent = ""

    def src(self, raw: str) -> str:
        src = raw.strip()
        if src.startswith("<") and src.endswith(">"):
            src = src[1:-1]
        if not self.enabled or not self.base_dir:
            return _esc_attr(src)
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", src) or src.startswith("data:"):
            return _esc_attr(src)
        candidate = (self.base_dir / src).resolve()
        try:
            if not candidate.is_file() or candidate.stat().st_size > 8 * 1024 * 1024:
                return _esc_attr(src)
            mime = _MIME.get(candidate.suffix.lower(), "application/octet-stream")
            data = base64.b64encode(candidate.read_bytes()).decode("ascii")
        except OSError:
            return _esc_attr(src)
        return f"data:{mime};base64,{data}"


def _inline(text: str, images: _ImageInliner | None = None) -> str:
    out: list[str] = []
    pos = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > pos:
            out.append(_esc(text[pos:match.start()]))
        kind = match.lastgroup
        # lastgroup 指到最内层分组，这里用几个显式判断更稳
        if match.group("code") is not None:
            out.append(f"<code>{_esc(match.group(2))}</code>")
        elif match.group("img") is not None:
            alt = match.group("img_alt") or ""
            src = (images.src(match.group("img_src")) if images else _esc_attr(match.group("img_src")))
            title = match.group("img_title")
            title_attr = f' title="{_esc_attr(title)}"' if title else ""
            out.append(f'<img src="{src}" alt="{_esc_attr(alt)}" loading="lazy"{title_attr}>')
        elif match.group("link") is not None:
            href = match.group("link_href").strip("<>")
            label = _inline(match.group("link_text"), images) or _esc(href)
            title = match.group("link_title")
            title_attr = f' title="{_esc_attr(title)}"' if title else ""
            out.append(f'<a href="{_esc_attr(href)}"{title_attr}>{label}</a>')
        elif match.group("math") is not None:
            if match.group("math_block") is not None:
                out.append(f'<span class="math math-block">{_esc(match.group("math_block"))}</span>')
            else:
                out.append(f'<span class="math">{_esc(match.group("math_inline"))}</span>')
        elif match.group("strong") is not None:
            inner = match.group("strong_star") or match.group("strong_bar") or ""
            out.append(f"<strong>{_inline(inner, images)}</strong>")
        elif match.group("del") is not None:
            out.append(f"<del>{_inline(match.group('del_text'), images)}</del>")
        elif match.group("em") is not None:
            inner = match.group("em_star") or match.group("em_bar") or ""
            out.append(f"<em>{_inline(inner, images)}</em>")
        else:  # pragma: no cover - 兜底
            out.append(_esc(match.group(0)))
        pos = match.end()
    if pos < len(text):
        out.append(_esc(text[pos:]))
    return "".join(out)


def _split_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith("\\|"):
        stripped = stripped[:-1]
    cells = re.split(r"(?<!\\)\|", stripped)
    return [cell.strip().replace("\\|", "|") for cell in cells]


def _table_align(sep: str) -> list[str]:
    aligns = []
    for cell in _split_row(sep):
        cell = cell.strip()
        left, right = cell.startswith(":"), cell.endswith(":")
        aligns.append("center" if left and right else "right" if right else "left" if left else "")
    return aligns


class _Renderer:
    def __init__(self, images: _ImageInliner | None = None) -> None:
        self.images = images
        self.headings: list[tuple[int, str, str]] = []
        self._used_slugs: set[str] = set()

    # ---------------------------------------------------------------- blocks
    def render(self, text: str) -> str:
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        return "\n".join(self._blocks(lines))

    def _blocks(self, lines: list[str]) -> list[str]:
        out: list[str] = []
        i = 0
        total = len(lines)
        while i < total:
            line = lines[i]

            if not line.strip():
                i += 1
                continue

            fence = _FENCE_RE.match(line)
            if fence:
                marker = fence.group(1)
                info = (fence.group(2) or "").strip().split(" ")[0]
                i += 1
                body: list[str] = []
                while i < total and not lines[i].strip().startswith(marker[0] * len(marker)):
                    body.append(lines[i])
                    i += 1
                i += 1  # 跳过结束围栏
                lang = f' class="language-{_esc_attr(info)}"' if info else ""
                out.append(f"<pre><code{lang}>{_esc(chr(10).join(body))}</code></pre>")
                continue

            heading = _HEADING_RE.match(line)
            if heading:
                level = len(heading.group(1))
                text_value = heading.group(2).strip()
                slug = _slug(text_value, self._used_slugs)
                self.headings.append((level, text_value, slug))
                out.append(f'<h{level} id="{slug}">{_inline(text_value, self.images)}</h{level}>')
                i += 1
                continue

            if _HR_RE.match(line):
                out.append("<hr>")
                i += 1
                continue

            if i + 1 < total and "|" in line and _TABLE_SEP_RE.match(lines[i + 1] or ""):
                i = self._table(lines, i, out)
                continue

            if _QUOTE_RE.match(line):
                body: list[str] = []
                while i < total and _QUOTE_RE.match(lines[i]):
                    body.append(_QUOTE_RE.match(lines[i]).group(1))
                    i += 1
                inner = "\n".join(self._blocks(body))
                out.append(f"<blockquote>\n{inner}\n</blockquote>")
                continue

            if _LIST_RE.match(line):
                i = self._list(lines, i, out)
                continue

            one_line_math = _MATH_BLOCK_ONE_RE.match(line)
            if one_line_math:
                out.append(f'<div class="math math-display">{_esc(one_line_math.group(1).strip())}</div>')
                i += 1
                continue

            if _MATH_BLOCK_OPEN_RE.match(line):
                i += 1
                body = []
                while i < total and not _MATH_BLOCK_OPEN_RE.match(lines[i]):
                    body.append(lines[i])
                    i += 1
                i += 1
                out.append(f'<div class="math math-display">{_esc(chr(10).join(body).strip())}</div>')
                continue

            if _HTML_TAG_RE.match(line):
                out.append(line)
                i += 1
                continue

            i = self._paragraph(lines, i, out)

        return out

    def _paragraph(self, lines: list[str], i: int, out: list[str]) -> int:
        parts: list[str] = []
        while i < len(lines):
            line = lines[i]
            if not line.strip():
                break
            if _HEADING_RE.match(line) or _HR_RE.match(line) or _FENCE_RE.match(line):
                break
            if _LIST_RE.match(line) or _QUOTE_RE.match(line):
                break
            if _MATH_BLOCK_OPEN_RE.match(line) or _MATH_BLOCK_ONE_RE.match(line):
                break
            hard_break = line.endswith("  ") or line.endswith("\\")
            parts.append((line.rstrip()[:-1] if line.rstrip().endswith("\\") else line.rstrip()) + ("\x00" if hard_break else ""))
            i += 1

        text = ""
        for index, part in enumerate(parts):
            if part.endswith("\x00"):
                # \x02 占位，交给 _inline 之后替换成 <br>，免得被转义
                text += part[:-1] + "\x02"
            else:
                text += part + (" " if index < len(parts) - 1 else "")
        body = _inline(text, self.images).replace("\x02", "<br>")
        out.append(f"<p>{body}</p>")
        return i

    def _table(self, lines: list[str], i: int, out: list[str]) -> int:
        header = _split_row(lines[i])
        aligns = _table_align(lines[i + 1])
        i += 2
        rows: list[list[str]] = []
        while i < len(lines) and "|" in lines[i] and lines[i].strip():
            rows.append(_split_row(lines[i]))
            i += 1

        def cell(tag: str, value: str, col: int) -> str:
            align = aligns[col] if col < len(aligns) and aligns[col] else ""
            attr = f' style="text-align:{align}"' if align else ""
            return f"<{tag}{attr}>{_inline(value, self.images)}</{tag}>"

        thead = "".join(cell("th", value, col) for col, value in enumerate(header))
        body_rows = []
        for row in rows:
            body_rows.append("".join(cell("td", value, col) for col, value in enumerate(row)))
        html_rows = "\n".join(f"<tr>{row}</tr>" for row in body_rows)
        out.append(
            f"<table>\n<thead><tr>{thead}</tr></thead>\n<tbody>\n{html_rows}\n</tbody>\n</table>"
        )
        return i

    def _list(self, lines: list[str], i: int, out: list[str]) -> int:
        items: list[tuple[int, bool, str]] = []
        while i < len(lines):
            match = _LIST_RE.match(lines[i])
            if not match:
                break
            indent = len(match.group(1).replace("\t", "    "))
            ordered = match.group(2)[0].isdigit()
            body = match.group(3).strip()
            task = _TASK_RE.match(body)
            if task:
                box = "☑" if task.group(1).lower() == "x" else "☐"
                body = f'<span class="task">{box}</span> {_inline(task.group(2), self.images)}'
            else:
                body = _inline(body, self.images)
            items.append((indent, ordered, body))
            i += 1
        out.append(self._nested_list(items))
        return i

    @staticmethod
    def _nested_list(items: list[tuple[int, bool, str]]) -> str:
        html_parts: list[str] = []
        stack: list[dict] = []

        def close(node: dict) -> None:
            if node["open_li"]:
                html_parts.append("</li>")
            html_parts.append(f"</{node['tag']}>")

        for indent, ordered, body in items:
            tag = "ol" if ordered else "ul"
            while stack and indent < stack[-1]["indent"]:
                close(stack.pop())
            if not stack or indent > stack[-1]["indent"]:
                html_parts.append(f"<{tag}>")
                stack.append({"indent": indent, "tag": tag, "open_li": False})
            elif stack[-1]["tag"] != tag:
                node = stack.pop()
                close(node)
                html_parts.append(f"<{tag}>")
                stack.append({"indent": indent, "tag": tag, "open_li": False})
            if stack[-1]["open_li"]:
                html_parts.append("</li>")
            html_parts.append(f"<li>{body}")
            stack[-1]["open_li"] = True
        while stack:
            close(stack.pop())
        return "\n".join(html_parts)


def render_fragment(text: str, base_dir: Path | str | None = None,
                    inline_images: bool = False) -> tuple[str, list[tuple[int, str, str]]]:
    """只渲染正文，返回 (html, headings)。"""
    images = _ImageInliner(Path(base_dir) if base_dir else None, inline_images)
    renderer = _Renderer(images)
    body = renderer.render(text)
    return body, renderer.headings


_CSS = """
:root {
  --ink: #1f2328; --muted: #6b7280; --line: #e6e8eb; --bg: #ffffff;
  --card: #f6f8fa; --accent: #2f6fed; --accent-soft: #eef3fe;
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--bg); color: var(--ink);
  font: 16px/1.75 "Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", sans-serif;
}
.layout { display: flex; align-items: flex-start; max-width: 1180px; margin: 0 auto; padding: 40px 28px 80px; }
.toc {
  position: sticky; top: 24px; flex: 0 0 232px; margin-right: 40px;
  max-height: calc(100vh - 64px); overflow: auto; font-size: 13px; line-height: 1.6;
  border-right: 1px solid var(--line); padding-right: 16px;
}
.toc .toc-title { font-size: 11px; letter-spacing: .12em; color: var(--muted); text-transform: uppercase; margin: 0 0 10px; }
.toc a { color: var(--muted); text-decoration: none; display: block; padding: 2px 0; border-left: 2px solid transparent; padding-left: 8px; margin-left: -10px; }
.toc a:hover { color: var(--accent); border-left-color: var(--accent); }
.toc a.lv3 { padding-left: 20px; }
.toc a.lv4 { padding-left: 32px; font-size: 12px; }
main { flex: 1; min-width: 0; max-width: 820px; }
h1, h2, h3, h4, h5, h6 { line-height: 1.3; margin: 2em 0 .6em; font-weight: 700; scroll-margin-top: 24px; }
h1 { font-size: 1.9em; margin-top: 0; }
h2 { font-size: 1.45em; padding-bottom: .25em; border-bottom: 1px solid var(--line); }
h3 { font-size: 1.18em; }
h4 { font-size: 1.04em; }
p { margin: 0 0 1.1em; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
strong { font-weight: 650; }
hr { border: 0; border-top: 1px solid var(--line); margin: 2.2em 0; }
blockquote {
  margin: 1.2em 0; padding: .4em 1.1em; color: #4b5563;
  background: var(--card); border-left: 3px solid var(--accent);
}
blockquote p:last-child { margin-bottom: 0; }
code {
  font-family: "Cascadia Mono", Consolas, "SF Mono", monospace; font-size: .875em;
  background: var(--card); padding: .15em .38em; border-radius: 4px;
}
pre {
  background: #0f172a; color: #e2e8f0; padding: 16px 18px; border-radius: 10px;
  overflow: auto; line-height: 1.6; margin: 1.3em 0;
}
pre code { background: none; padding: 0; color: inherit; font-size: .86em; }
table { border-collapse: collapse; width: 100%; margin: 1.4em 0; font-size: .94em; }
th, td { border: 1px solid var(--line); padding: 8px 12px; vertical-align: top; }
th { background: var(--card); font-weight: 650; text-align: left; }
tbody tr:nth-child(even) { background: #fcfcfd; }
img { max-width: 100%; height: auto; border-radius: 6px; margin: .4em 0; }
ul, ol { padding-left: 1.5em; margin: 0 0 1.1em; }
li { margin: .3em 0; }
li > ul, li > ol { margin: .3em 0 .3em; }
.task { color: var(--muted); margin-right: .2em; }
.math { font-family: "Cambria Math", "Times New Roman", serif; }
.math-display { display: block; text-align: center; margin: 1.2em 0; overflow-x: auto; }
.math-block { display: block; }
mark { background: #fff3bf; }
.page-footer {
  margin-top: 64px; padding-top: 14px; border-top: 1px solid var(--line);
  color: var(--muted); font-size: 12px;
}
@media (max-width: 900px) {
  .layout { display: block; padding: 24px 18px 60px; }
  .toc { position: static; max-height: none; border-right: 0; border-bottom: 1px solid var(--line); padding: 0 0 14px; margin: 0 0 24px; }
}
@media print {
  .toc { display: none; } .layout { display: block; padding: 0; } main { max-width: none; }
  pre { background: #f5f5f5; color: #111; border: 1px solid var(--line); }
  a { color: inherit; }
}
"""

_MATHJAX = (
    '<script>window.MathJax={tex:{inlineMath:[["$","$"]],displayMath:[["$$","$$"]],'
    "processEscapes:true},chtml:{scale:1.02},options:{skipHtmlTags:['script','noscript','style','textarea','pre','code']}};</script>\n"
    '<script defer src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-mml-chtml.js"></script>'
)


def _toc_html(headings: list[tuple[int, str, str]]) -> str:
    if len(headings) < 2:
        return ""
    items = []
    for level, text, slug in headings:
        if level <= 1 or level > 4:
            continue
        css = f"lv{level}"
        items.append(f'<a class="{css}" href="#{slug}">{_esc(text)}</a>')
    if not items:
        return ""
    return '<nav class="toc">\n<p class="toc-title">目录</p>\n' + "\n".join(items) + "\n</nav>"


def render_html(
    text: str,
    title: str = "",
    md_dir: Path | str | None = None,
    inline_images: bool = False,
    footer: str | None = None,
) -> str:
    """把 Markdown 正文渲染成一整份自带样式、带目录的 HTML 文档。"""
    body, headings = render_fragment(text, md_dir, inline_images)
    toc = _toc_html(headings)
    title_text = title or (headings[0][1] if headings else "PDF2MD")
    footer_html = (
        f'\n<footer class="page-footer">{_esc(footer)}</footer>' if footer else ""
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_esc(title_text)}</title>\n"
        f"<style>{_CSS}</style>\n{_MATHJAX}\n</head>\n<body>\n"
        f'<div class="layout">\n{toc}\n<main>\n{body}{footer_html}\n</main>\n</div>\n'
        "</body>\n</html>\n"
    )
