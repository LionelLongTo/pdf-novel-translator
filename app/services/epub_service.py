"""
Đọc sách EPUB để dịch. Có cùng các hàm với PDFService (get_book_info, extract_text_range,
generate_chunks, extract_images) nên phần còn lại của app không cần biết sách gốc là PDF hay EPUB.

EPUB không có trang cố định, nên sách được chia thành các "trang" ảo dài gần bằng một trang PDF.
Mỗi dòng văn bản là một đoạn văn trọn vẹn; tiêu đề mang tiền tố '## ' (chương) hoặc '### ' (mục nhỏ),
chữ nghiêng/đậm được ghi bằng *...* và **...**.
"""
import logging
import posixpath
import re
import warnings
import zipfile
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup, NavigableString, Tag, XMLParsedAsHTMLWarning
from bs4.element import PreformattedString

from app.services.languages import count_cjk, count_words
from app.services.pdf_service import estimate_cost_and_time

logger = logging.getLogger(__name__)

# html.parser được dùng có chủ đích: XHTML trong nhiều sách EPUB sai cú pháp nên bộ đọc XML sẽ báo lỗi
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

PAGE_CHARS = 1800          # độ dài một trang ảo (chữ Hán/Kana tính gấp 3 vì dịch ra dài hơn)
CHUNK_CHARS = 14000        # độ dài một phần dịch, tương đương 8 trang PDF
CHUNK_MAX_PAGES = 16
MAX_UNPACKED_BYTES = 600 * 1024 * 1024

_BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "body", "caption", "center", "dd", "div", "dl", "dt",
    "figcaption", "figure", "footer", "form", "header", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li",
    "main", "nav", "ol", "p", "pre", "section", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}
_SKIP_TAGS = {"head", "script", "style", "template", "rp", "audio", "video", "iframe"}
_HEADING_PREFIX = {"h1": "## ", "h2": "## ", "h3": "## ", "h4": "### ", "h5": "### ", "h6": "### "}
_FONT_OBFUSCATION = ("http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC")
SCENE_BREAK = "* * *"


class EpubPage(NamedTuple):
    text: str
    images: List[str]  # đường dẫn ảnh trong file EPUB, nằm ở cuối trang


class EpubBook(NamedTuple):
    pages: List[EpubPage]
    title: str
    author: str
    cover: Optional[str]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _resolve(base_file: str, href: str) -> str:
    """Đường dẫn trong zip của một liên kết tương đối (bỏ phần #anchor)."""
    path = unquote((href or "").split("#", 1)[0])
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_file), path)) if path else base_file


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", text or "").lower()


class _DocExtractor:
    """Đổi một file XHTML thành danh sách ('text', dòng) / ('img', đường dẫn) theo đúng thứ tự."""

    def __init__(self, doc_path: str, italic_classes: set, bold_classes: set):
        self.doc_path = doc_path
        self.italic_classes = italic_classes
        self.bold_classes = bold_classes
        self.items: List[tuple] = []
        self.runs: List[list] = []  # [chữ, nghiêng, đậm]
        self.prefix = ""

    def extract(self, root: Tag) -> List[tuple]:
        self._walk(root, False, False)
        self._flush()
        return self.items

    def _add(self, text: str, italic: bool, bold: bool) -> None:
        if self.runs and self.runs[-1][1:] == [italic, bold]:
            self.runs[-1][0] += text
        else:
            self.runs.append([text, italic, bold])

    def _flush(self) -> None:
        runs, self.runs = self.runs, []
        line, plain_heading = "", bool(self.prefix)
        for text, italic, bold in runs:
            text = re.sub(r"\s+", " ", text)
            core = text.strip()
            mark = "" if plain_heading else ("*" if italic else "") + ("**" if bold else "")
            if core and mark and re.search(r"\w", core) and "*" not in core:
                lead, tail = text[: len(text) - len(text.lstrip())], text[len(text.rstrip()):]
                text = f"{lead}{mark}{core}{mark[::-1]}{tail}"
            line += text
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            self.items.append(("text", self.prefix + line))

    def _walk(self, node: Tag, italic: bool, bold: bool) -> None:
        for child in node.children:
            if isinstance(child, NavigableString):
                if not isinstance(child, PreformattedString):  # bỏ comment, CDATA, doctype
                    self._add(str(child), italic, bold)
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name.lower().rsplit(":", 1)[-1]
            if name in _SKIP_TAGS or child.has_attr("hidden"):
                continue
            if name == "br":
                self._flush()
            elif name == "hr":
                self._flush()
                self.items.append(("text", SCENE_BREAK))
            elif name in ("img", "image"):
                src = child.get("src") or child.get("xlink:href") or child.get("href")
                if src and not src.startswith(("data:", "http:", "https:")):
                    self.items.append(("img", _resolve(self.doc_path, src)))
            elif name == "rt":  # furigana: ghi cách đọc trong ngoặc ngay sau chữ Hán
                self._add(f"({child.get_text().strip()})", italic, bold)
            elif name == "sup" and re.fullmatch(r"\s*[\[(]?(\d{1,3}|\*)[\])]?\s*", child.get_text()):
                self._add("[" + child.get_text().strip(" \n\t[]()") + "]", italic, bold)
            elif name in _BLOCK_TAGS:
                self._flush()
                old_prefix = self.prefix
                self.prefix = _HEADING_PREFIX.get(name, old_prefix)
                classes = set(child.get("class") or [])
                self._walk(child, italic or bool(classes & self.italic_classes), bold)
                self._flush()
                self.prefix = old_prefix
            else:
                classes = set(child.get("class") or [])
                self._walk(
                    child,
                    italic or name in ("i", "em", "cite") or bool(classes & self.italic_classes),
                    bold or name in ("b", "strong") or bool(classes & self.bold_classes),
                )


def _style_classes(archive: zipfile.ZipFile, css_paths: List[str]) -> tuple:
    """Tên class CSS dùng để in nghiêng / in đậm (sách chuyển bằng Calibre dùng class thay cho <i>, <b>)."""
    italic, bold = set(), set()
    for path in css_paths:
        try:
            css = re.sub(r"/\*.*?\*/", "", archive.read(path).decode("utf-8", "replace"), flags=re.S)
        except KeyError:
            continue
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            names = re.findall(r"(?:^|,)\s*[a-zA-Z0-9]*\.([\w-]+)\s*(?=,|$)", selectors.strip())
            if re.search(r"font-style\s*:\s*(italic|oblique)", body):
                italic.update(names)
            if re.search(r"font-weight\s*:\s*(bold|[6-9]00)", body):
                bold.update(names)
    return italic, bold


def _toc_labels(archive: zipfile.ZipFile, paths: List[str]) -> Dict[str, List[str]]:
    """Tên các mục trong mục lục (nav.xhtml / toc.ncx), gom theo file mà mục đó trỏ tới."""
    labels: Dict[str, List[str]] = {}
    for path in paths:
        try:
            soup = BeautifulSoup(archive.read(path), "html.parser")
        except KeyError:
            continue
        for point in soup.find_all("navpoint"):
            label, content = point.find("navlabel"), point.find("content")
            if label and content and content.get("src"):
                labels.setdefault(_resolve(path, content["src"]), []).append(_norm(label.get_text()))
        for nav in soup.find_all("nav"):
            if "toc" in (nav.get("epub:type") or "toc"):
                for link in nav.find_all("a", href=True):
                    labels.setdefault(_resolve(path, link["href"]), []).append(_norm(link.get_text()))
    return labels


def _mark_headings_from_toc(items: List[tuple], labels: List[str]) -> None:
    """File không có thẻ h1–h6: các dòng đầu trùng với tên trong mục lục được coi là tiêu đề chương."""
    if not labels or any(kind == "text" and value.startswith("#") for kind, value in items):
        return
    seen = 0
    for i, (kind, value) in enumerate(items):
        if kind != "text":
            continue
        text = _norm(value)
        if len(value) > 120 or not text or not any(text in label for label in labels):
            break
        items[i] = ("text", "## " + value.replace("*", ""))
        seen += 1
        if seen == 3:
            break


def _weight(text: str) -> int:
    return len(text) + 2 * count_cjk(text)


@lru_cache(maxsize=4)
def _load_cached(epub_path: str, mtime: float) -> EpubBook:
    try:
        archive = zipfile.ZipFile(epub_path)
    except zipfile.BadZipFile:
        raise ValueError("File EPUB bị hỏng hoặc không đúng định dạng.")
    with archive:
        names = set(archive.namelist())
        if sum(info.file_size for info in archive.infolist()) > MAX_UNPACKED_BYTES:
            raise ValueError("File EPUB quá lớn sau khi giải nén.")
        if "META-INF/encryption.xml" in names:
            algorithms = re.findall(
                r"EncryptionMethod[^>]*Algorithm=[\"']([^\"']+)", archive.read("META-INF/encryption.xml").decode("utf-8", "replace")
            )
            if any(a not in _FONT_OBFUSCATION for a in algorithms):
                raise ValueError("File EPUB này có khóa bản quyền (DRM) nên không đọc được nội dung.")
        try:
            container = ET.fromstring(archive.read("META-INF/container.xml"))
            opf_path = next(e.attrib["full-path"] for e in container.iter() if _local(e.tag) == "rootfile")
            opf = ET.fromstring(archive.read(opf_path))
        except (KeyError, StopIteration, ET.ParseError):
            raise ValueError("File EPUB bị hỏng hoặc không đúng định dạng.")

        manifest, meta, spine, cover_id = {}, {"title": "", "creator": []}, [], None
        for e in opf.iter():
            tag = _local(e.tag)
            if tag == "item" and e.get("id") and e.get("href"):
                manifest[e.get("id")] = (
                    _resolve(opf_path, e.get("href")), e.get("media-type") or "", (e.get("properties") or "").split()
                )
            elif tag == "itemref":
                spine.append(e.get("idref"))
            elif tag == "title" and not meta["title"]:
                meta["title"] = (e.text or "").strip()
            elif tag == "creator" and (e.text or "").strip():
                meta["creator"].append(e.text.strip())
            elif tag == "meta" and e.get("name") == "cover":
                cover_id = e.get("content")

        cover = next((p for p, _, props in manifest.values() if "cover-image" in props), None)
        if not cover and cover_id in manifest and manifest[cover_id][1].startswith("image/"):
            cover = manifest[cover_id][0]
        nav_paths = [p for p, _, props in manifest.values() if "nav" in props]
        toc_paths = nav_paths + [p for p, mt, _ in manifest.values() if mt == "application/x-dtbncx+xml"]
        labels = _toc_labels(archive, toc_paths)
        italic, bold = _style_classes(archive, [p for p, mt, _ in manifest.values() if mt == "text/css"])

        docs = []
        for idref in spine:
            path, media_type, _ = manifest.get(idref, ("", "", []))
            if path not in names or path in nav_paths or "html" not in media_type:
                continue
            soup = BeautifulSoup(archive.read(path), "html.parser")
            items = _DocExtractor(path, italic, bold).extract(soup.body or soup)
            _mark_headings_from_toc(items, labels.get(path, []))
            if items:
                docs.append(items)

    # Ảnh lặp lại nhiều lần là hoa văn trang trí (ngắt cảnh), không phải minh họa
    uses: Dict[str, int] = {}
    for items in docs:
        for kind, value in items:
            if kind == "img":
                uses[value] = uses.get(value, 0) + 1

    pages: List[EpubPage] = []
    for items in docs:
        lines: List[str] = []
        images: List[str] = []
        weight = 0

        def close_page():
            nonlocal lines, images, weight
            if lines or images:
                pages.append(EpubPage("\n".join(lines), images))
            lines, images, weight = [], [], 0

        for kind, value in items:
            if kind == "img":
                if uses[value] >= 4:
                    if lines and lines[-1] != SCENE_BREAK:
                        lines.append(SCENE_BREAK)
                elif value in names:
                    images.append(value)
                continue
            # Ảnh được in ở cuối trang ảo, nên chữ đứng sau ảnh phải sang trang mới để đúng vị trí
            if images or (lines and weight + _weight(value) > PAGE_CHARS):
                close_page()
            lines.append(value)
            weight += _weight(value)
        close_page()

    if not any(p.text for p in pages):
        raise ValueError("File EPUB này không có chữ để dịch (có thể là truyện tranh hoặc sách chỉ gồm ảnh).")
    return EpubBook(pages, meta["title"], ", ".join(meta["creator"]), cover if cover in names else None)


def load_epub(epub_path: str) -> EpubBook:
    path = Path(epub_path)
    if not path.exists():
        raise FileNotFoundError(f"Không tìm thấy file EPUB tại: {epub_path}")
    return _load_cached(str(path), path.stat().st_mtime)


def image_for_output(data: bytes, ext: str) -> Optional[tuple]:
    """Trả về (dữ liệu, đuôi file) dùng được cho cả PDF và EPUB; None nếu ảnh hỏng, quá nhỏ hoặc không hỗ trợ (SVG)."""
    from PIL import Image
    try:
        with Image.open(BytesIO(data)) as im:
            if min(im.size) < 40:
                return None
            if ext in (".jpg", ".jpeg", ".png", ".gif"):
                return data, ext
            out = BytesIO()
            im.convert("RGBA" if "A" in im.getbands() else "RGB").save(out, "PNG")
            return out.getvalue(), ".png"
    except Exception as e:
        logger.warning(f"Bỏ qua ảnh không đọc được ({ext}): {e}")
        return None


class EpubService:
    @staticmethod
    def get_book_info(epub_path: str) -> Dict[str, Any]:
        pages = load_epub(epub_path).pages
        total_words = sum(count_words(p.text) for p in pages)
        return {
            "total_pages": len(pages),
            "total_words": total_words,
            **estimate_cost_and_time(total_words, len(EpubService.generate_chunks(epub_path))),
        }

    @staticmethod
    def extract_text_range(epub_path: str, start_page: int, end_page: int) -> str:
        pages = load_epub(epub_path).pages
        return "\n\n".join(
            f"--- PAGE {i} ---\n{pages[i - 1].text}"
            for i in range(max(1, start_page), min(len(pages), end_page) + 1)
        )

    @staticmethod
    def generate_chunks(epub_path: str, chunk_size: int = 8) -> List[Dict[str, Any]]:
        """
        Gom các trang ảo thành phần dịch theo độ dài chữ (trang EPUB dài ngắn khác nhau
        nên không dùng số trang cố định chunk_size như PDF).
        """
        chunks, start, weight = [], 1, 0
        pages = load_epub(epub_path).pages
        for number, page in enumerate(pages, 1):
            page_weight = _weight(page.text)
            if number > start and (weight + page_weight > CHUNK_CHARS or number - start >= CHUNK_MAX_PAGES):
                chunks.append({"start_page": start, "end_page": number - 1, "status": "pending"})
                start, weight = number, 0
            weight += page_weight
        chunks.append({"start_page": start, "end_page": len(pages), "status": "pending"})
        return chunks

    @staticmethod
    def extract_images(epub_path: str, job_id: str) -> int:
        """Lưu ảnh minh họa vào app/resources/images/{job_id}/ với cùng cách đặt tên như PDF (page_{trang}_{thứ tự})."""
        output_dir = Path(__file__).resolve().parent.parent / "resources" / "images" / job_id
        output_dir.mkdir(parents=True, exist_ok=True)
        count = 0
        book = load_epub(epub_path)
        with zipfile.ZipFile(epub_path) as archive:
            for number, page in enumerate(book.pages, 1):
                for idx, name in enumerate(page.images, 1):
                    converted = image_for_output(archive.read(name), Path(name).suffix.lower())
                    if converted:
                        (output_dir / f"page_{number}_{idx}{converted[1]}").write_bytes(converted[0])
                        count += 1
        return count

    @staticmethod
    def get_cover(epub_path: str) -> Optional[tuple]:
        """Ảnh bìa (dữ liệu, đuôi file) hoặc None."""
        cover = load_epub(epub_path).cover
        if not cover:
            return None
        with zipfile.ZipFile(epub_path) as archive:
            return image_for_output(archive.read(cover), Path(cover).suffix.lower())
