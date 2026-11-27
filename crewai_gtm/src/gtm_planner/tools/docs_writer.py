"""Export the GTM plan to Google Docs (+ PDF) with post-write validation.

- markdown_to_docs_requests() turns our Markdown into Google Docs API batchUpdate
  requests (headings -> HEADING_1/2/3, bullets, aligned monospace tables).
  It has no Google imports, so it is unit-tested with a mocked service.
- GoogleDocsWriter.create() makes the doc; validate() reads it back and checks the
  template headings are present (mitigates formatting drift); export_pdf() uses
  the Drive API export endpoint.

Auth: OAuth "Desktop app" client -> credentials.json; first run opens a browser
and saves token.json. Scopes are limited to files this app creates.
"""
from __future__ import annotations

import re
from pathlib import Path

SCOPES = ["https://www.googleapis.com/auth/documents", "https://www.googleapis.com/auth/drive.file"]
HEADING_STYLES = {1: "HEADING_1", 2: "HEADING_2", 3: "HEADING_3"}


def utf16_len(s: str) -> int:
    """Google Docs indexes are UTF-16 code units, not Python characters."""
    return len(s.encode("utf-16-le")) // 2


def _clean_inline(s: str) -> str:
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    s = re.sub(r"`(.+?)`", r"\1", s)
    return re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 (\2)", s)


def _align_table(rows: list[str]) -> list[str]:
    cells = [[_clean_inline(c.strip()) for c in r.strip().strip("|").split("|")] for r in rows
             if not set(r.strip()) <= set("|-: ")]
    width = max(len(r) for r in cells)
    cells = [r + [""] * (width - len(r)) for r in cells]
    col_w = [min(max(len(r[i]) for r in cells), 40) for i in range(width)]
    out = []
    for n, r in enumerate(cells):
        out.append(" | ".join(c[:40].ljust(col_w[i]) for i, c in enumerate(r)).rstrip())
        if n == 0:
            out.append("-+-".join("-" * w for w in col_w))
    return out


def markdown_to_docs_requests(markdown: str) -> tuple[str, list[dict]]:
    """Return (plain_text, requests) for documents.batchUpdate on an empty doc."""
    lines = markdown.splitlines()
    blocks: list[tuple[str, str]] = []  # (kind, text) kind in heading1-3 / bullet / table / para
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("|"):
            tbl = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                tbl.append(lines[i]); i += 1
            blocks += [("table", r) for r in _align_table(tbl)]
            continue
        m = re.match(r"^(#{1,6})\s+(.*)", line)
        if m:
            blocks.append((f"heading{min(len(m.group(1)), 3)}", _clean_inline(m.group(2))))
        elif re.match(r"^\s*[-*]\s+", line):
            blocks.append(("bullet", "• " + _clean_inline(re.sub(r"^\s*[-*]\s+", "", line))))
        else:
            blocks.append(("para", _clean_inline(line)))
        i += 1

    text_parts, requests, idx = [], [], 1  # body starts at index 1
    style_reqs = []
    for kind, txt in blocks:
        chunk = txt + "\n"
        start, end = idx, idx + utf16_len(chunk)
        if kind.startswith("heading"):
            style_reqs.append({"updateParagraphStyle": {
                "range": {"startIndex": start, "endIndex": end},
                "paragraphStyle": {"namedStyleType": HEADING_STYLES[int(kind[-1])]},
                "fields": "namedStyleType"}})
        elif kind == "table" and txt:
            style_reqs.append({"updateTextStyle": {
                "range": {"startIndex": start, "endIndex": end - 1},
                "textStyle": {"weightedFontFamily": {"fontFamily": "Roboto Mono"}, "fontSize": {"magnitude": 8, "unit": "PT"}},
                "fields": "weightedFontFamily,fontSize"}})
        text_parts.append(chunk)
        idx = end
    text = "".join(text_parts)
    requests.append({"insertText": {"location": {"index": 1}, "text": text}})
    return text, requests + style_reqs


def doc_text(document: dict) -> str:
    """Concatenate all text runs from a documents.get response."""
    out = []
    for el in document.get("body", {}).get("content", []):
        for pe in el.get("paragraph", {}).get("elements", []):
            out.append(pe.get("textRun", {}).get("content", ""))
    return "".join(out)


def get_google_services(credentials_path: str = "credentials.json", token_path: str = "token.json"):
    """Build Docs + Drive API clients, running the OAuth browser flow on first use."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    if Path(token_path).exists():
        creds = Credentials.from_authorized_user_file(token_path, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(credentials_path, SCOPES)
            creds = flow.run_local_server(port=0)
        Path(token_path).write_text(creds.to_json())
    return build("docs", "v1", credentials=creds), build("drive", "v3", credentials=creds)


class GoogleDocsWriter:
    def __init__(self, docs_service, drive_service=None):
        self.docs = docs_service
        self.drive = drive_service

    def create(self, title: str, markdown: str) -> dict:
        doc = self.docs.documents().create(body={"title": title}).execute()
        doc_id = doc["documentId"]
        _, requests = markdown_to_docs_requests(markdown)
        self.docs.documents().batchUpdate(documentId=doc_id, body={"requests": requests}).execute()
        return {"document_id": doc_id, "url": f"https://docs.google.com/document/d/{doc_id}/edit"}

    def validate(self, doc_id: str, required_headings: list[str]) -> dict:
        text = doc_text(self.docs.documents().get(documentId=doc_id).execute()).lower()
        missing = [h for h in required_headings if h.lower() not in text]
        return {"valid": not missing, "missing_headings": missing, "characters": len(text)}

    def export_pdf(self, doc_id: str, out_path: Path) -> Path:
        if self.drive is None:
            raise RuntimeError("Drive service required for PDF export")
        data = self.drive.files().export(fileId=doc_id, mimeType="application/pdf").execute()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
        return out_path
