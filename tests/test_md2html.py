"""md2html.py 的单元测试：块级/行内语法、目录、图片内嵌、转义。"""

from __future__ import annotations

import base64

from pdf2md.md2html import render_fragment, render_html


def test_headings_and_toc():
    body, headings = render_fragment("# 一级\n\n## 二级\n\n### 三级\n")
    assert '<h1 id="一级">一级</h1>' in body
    assert [h[0] for h in headings] == [1, 2, 3]

    html = render_html("# 一级\n\n## 二级\n\n正文\n")
    assert '<nav class="toc">' in html
    assert 'href="#二级"' in html
    assert '<title>一级</title>' in html


def test_no_toc_with_single_heading():
    html = render_html("# 只有一级\n\n正文\n")
    assert '<nav class="toc">' not in html


def test_paragraph_soft_and_hard_breaks():
    body, _ = render_fragment("第一行\n第二行  \n第三行\n")
    assert "第一行 第二行<br>第三行" in body


def test_inline_formatting():
    body, _ = render_fragment("**粗** *斜* `代码` ~~删~~ [链](https://a.b)\n")
    assert "<strong>粗</strong>" in body
    assert "<em>斜</em>" in body
    assert "<code>代码</code>" in body
    assert "<del>删</del>" in body
    assert '<a href="https://a.b">链</a>' in body


def test_escaping():
    body, _ = render_fragment("a < b & c > d\n")
    assert "a &lt; b &amp; c &gt; d" in body


def test_table_with_alignment():
    md = "| 名 | 数量 |\n|:---|----:|\n| 甲 | 3 |\n"
    body, _ = render_fragment(md)
    assert '<th style="text-align:left">名</th>' in body
    assert '<td style="text-align:right">3</td>' in body


def test_nested_lists():
    md = "- 一\n  - 一甲\n  - 一乙\n- 二\n"
    body, _ = render_fragment(md)
    assert body.count("<ul>") == 2
    assert "<li>一甲" in body


def test_task_list():
    body, _ = render_fragment("- [x] 做了\n- [ ] 没做\n")
    assert "☑" in body and "☐" in body


def test_code_fence_is_escaped():
    body, _ = render_fragment("```python\nif a < b: pass\n```\n")
    assert 'class="language-python"' in body
    assert "if a &lt; b: pass" in body


def test_blockquote_and_hr():
    body, _ = render_fragment("> 引用\n\n---\n")
    assert "<blockquote>" in body
    assert "<hr>" in body


def test_math_kept_as_tex():
    body, _ = render_fragment("行内 $a^2$ 与块\n\n$$\nE=mc^2\n$$\n")
    assert '<span class="math">a^2</span>' in body
    assert '<div class="math math-display">E=mc^2</div>' in body


def test_image_inline_as_data_uri(tmp_path):
    image = tmp_path / "pic.png"
    image.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    ))
    body, _ = render_fragment("![图](pic.png)\n", base_dir=tmp_path, inline_images=True)
    assert "data:image/png;base64," in body

    # 不开内嵌时保持相对路径
    body2, _ = render_fragment("![图](pic.png)\n", base_dir=tmp_path, inline_images=False)
    assert 'src="pic.png"' in body2


def test_footer_and_language():
    html = render_html("正文", title="标题", footer="由 PDF2MD 转换")
    assert '<footer class="page-footer">由 PDF2MD 转换</footer>' in html
    assert 'lang="zh-CN"' in html
    assert "MathJax" in html
