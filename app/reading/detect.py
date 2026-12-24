"""Decide what a file is from its content. The name and the client's MIME type are not trusted."""

import zipfile
from pathlib import Path

from .errors import UnreadableFile

MAX_UNZIPPED_BYTES = 1_000_000_000
MAX_ZIP_RATIO = 200


def detect_kind(path: Path, filename: str) -> str:
    with path.open("rb") as f:
        head = f.read(8192)
    if not head:
        raise UnreadableFile("The file is empty.")
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"II*\x00", b"MM\x00*")):
        return "image"
    if head.startswith(b"PK\x03\x04"):
        _check_workbook_zip(path)
        return "xlsx"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "xls"
    if filename.lower().endswith(".csv") and _looks_like_text(head):
        return "csv"
    raise UnreadableFile("Unsupported or corrupted file. Use PDF, JPG, PNG, TIFF, XLSX, XLS or CSV.")


def _looks_like_text(head: bytes) -> bool:
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True
    return b"\x00" not in head


def _check_workbook_zip(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            names = {i.filename for i in infos}
    except zipfile.BadZipFile:
        raise UnreadableFile("The Excel file is corrupted.") from None
    if "xl/workbook.xml" not in names:
        raise UnreadableFile("This zip file is not an Excel workbook.")
    unzipped = sum(i.file_size for i in infos)
    packed = sum(i.compress_size for i in infos) or 1
    if unzipped > MAX_UNZIPPED_BYTES or (unzipped > 50_000_000 and unzipped / packed > MAX_ZIP_RATIO):
        raise UnreadableFile("The Excel file expands to an unsafe size.")
