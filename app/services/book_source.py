"""Chọn bộ đọc phù hợp với định dạng sách gốc (PDF hoặc EPUB)."""
from pathlib import Path

from app.services.epub_service import EpubService
from app.services.pdf_service import PDFService

SUPPORTED_EXTENSIONS = (".pdf", ".epub")


def is_epub(file_path: str) -> bool:
    return Path(file_path or "").suffix.lower() == ".epub"


def source_service(file_path: str):
    """EpubService hoặc PDFService: cùng các hàm get_book_info, extract_text_range, generate_chunks, extract_images, get_cover."""
    return EpubService if is_epub(file_path) else PDFService
