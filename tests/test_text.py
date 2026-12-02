"""text.py 的单元测试：页码范围、单位换算。"""

from __future__ import annotations

import pytest

from pdf2md.text import (
    human_duration,
    human_size,
    pages_text,
    pages_to_marker,
    parse_page_spec,
    shorten,
)


def test_empty_spec_means_all_pages():
    assert parse_page_spec("") == []
    assert parse_page_spec("   ") == []
    assert pages_to_marker([]) == []


def test_simple_ranges():
    assert parse_page_spec("1-5,8") == [(1, 5), (8, 8)]
    assert pages_to_marker(parse_page_spec("1-5,8")) == [0, 1, 2, 3, 4, 7]


def test_single_page_and_separators():
    assert parse_page_spec("3") == [(3, 3)]
    assert parse_page_spec("1，2；3 4") == [(1, 4)]
    assert pages_to_marker(parse_page_spec("4,2,3")) == [1, 2, 3]


def test_overlapping_ranges_are_merged():
    assert parse_page_spec("1-5,3-8") == [(1, 8)]
    assert pages_to_marker(parse_page_spec("1-5,3-8")) == list(range(8))


def test_adjacent_ranges_merge():
    assert parse_page_spec("1-2,3-4") == [(1, 4)]


def test_pages_text_roundtrip():
    spec = "1-5,8"
    assert pages_text(parse_page_spec(spec)) == spec


@pytest.mark.parametrize(
    "spec",
    ["abc", "0", "0-5", "5-1", "-3", "1-", "1-20001"],
)
def test_bad_spec_raises_value_error(spec):
    with pytest.raises(ValueError):
        parse_page_spec(spec)


def test_human_duration():
    assert human_duration(0) == "-"
    assert human_duration(0.4) == "-"
    assert human_duration(9) == "9 秒"
    assert human_duration(65) == "1 分 05 秒"
    assert human_duration(3665) == "1 小时 01 分"


def test_human_size():
    assert human_size(0) == "0 B"
    assert human_size(512) == "512 B"
    assert human_size(1536) == "1.5 KB"
    assert human_size(110 * 1024 * 1024) == "110.0 MB"


def test_shorten():
    assert shorten("a  b\n c") == "a b c"
    assert shorten("x" * 80, limit=10) == "xxxxxxxxx…"
