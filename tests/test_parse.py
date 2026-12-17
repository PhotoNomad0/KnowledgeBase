import os
from pathlib import Path

import pytest

from knowledgebase.onenote import iter_one_files, parse_one_file
from knowledgebase.onenote.parse import _clean, _decode_ascii


def test_decode_ascii_hex_and_misdecoded_utf16():
    assert _decode_ascii("4f6e654e6f7465") == "OneNote"
    # ASCII bytes that pyOneNote decoded as UTF-16LE
    assert _decode_ascii(b"10/4/25 ok".decode("utf-16-le")) == "10/4/25 ok"


def test_clean_hyperlinks_and_breaks():
    s = '﷟HYPERLINK "https://example.com"Example\x0bnext\x00'
    assert _clean(s) == "<https://example.com> Example\nnext"
    assert _clean('﷟HYPERLINK "onenote:#Page"Page') == "Page"


SAMPLE = os.environ.get("KB_SAMPLE_NOTEBOOK")


@pytest.mark.skipif(not SAMPLE, reason="set KB_SAMPLE_NOTEBOOK to a OneNote notebook folder")
def test_parse_sample_notebook():
    sections = list(iter_one_files(Path(SAMPLE)))
    assert sections
    total = 0
    for sf in sections:
        pages = parse_one_file(sf.path)
        total += len(pages)
        for p in pages:
            assert p.title
    assert total > 0
