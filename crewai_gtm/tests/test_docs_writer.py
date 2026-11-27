from unittest.mock import MagicMock

from gtm_planner.tools.docs_writer import GoogleDocsWriter, markdown_to_docs_requests, utf16_len

MD = "# Title\n## Executive Summary\nText with **bold** é\n- bullet\n| A | B |\n|---|---|\n| 1 | 2 |"


def test_requests_indices_and_styles():
    text, reqs = markdown_to_docs_requests(MD)
    assert reqs[0]["insertText"]["location"]["index"] == 1
    assert "bold" in text and "**" not in text and "• bullet" in text
    heads = [r["updateParagraphStyle"] for r in reqs if "updateParagraphStyle" in r]
    assert [h["paragraphStyle"]["namedStyleType"] for h in heads] == ["HEADING_1", "HEADING_2"]
    # second heading starts right after "Title\n" (6 UTF-16 units) at index 1
    assert heads[1]["range"]["startIndex"] == 1 + utf16_len("Title\n")
    assert any("updateTextStyle" in r for r in reqs)  # monospace table rows
    assert text.endswith("\n")


def test_utf16_len_counts_emoji_as_two():
    assert utf16_len("a😀") == 3


def test_writer_create_validate_export(tmp_path):
    docs, drive = MagicMock(), MagicMock()
    docs.documents().create().execute.return_value = {"documentId": "doc123"}
    docs.documents().get().execute.return_value = {"body": {"content": [
        {"paragraph": {"elements": [{"textRun": {"content": "Executive Summary\n"}}]}}]}}
    drive.files().export().execute.return_value = b"%PDF-1.4"
    w = GoogleDocsWriter(docs, drive)
    created = w.create("T", MD)
    assert created["url"] == "https://docs.google.com/document/d/doc123/edit"
    v = w.validate("doc123", ["Executive Summary", "Launch Plan"])
    assert v == {"valid": False, "missing_headings": ["Launch Plan"], "characters": 18}
    assert w.export_pdf("doc123", tmp_path / "p.pdf").read_bytes() == b"%PDF-1.4"
