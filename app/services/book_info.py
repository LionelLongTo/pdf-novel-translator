"""Thông tin để bày sách lên kệ: tên sách, tác giả, ảnh bìa thu nhỏ và màu gáy.

Tên và tác giả lấy theo thứ tự: người dùng tự sửa -> thông tin ghi trong file gốc -> đoán từ tên file.
Bìa và màu gáy tính một lần rồi lưu ở OUTPUT_DIR/covers.
"""
import hashlib
import io
import json
import logging
import re
import threading
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import fitz
from PIL import Image

from app.config import settings
from app.models import TranslationJob
from app.services.book_source import is_epub, source_service

logger = logging.getLogger(__name__)

RGB = Tuple[int, int, int]
CACHE_VERSION = 1
# Gáy cho sách không có bìa: (nền, chữ, sọc)
PLAIN_SPINES = [
    ("#7d3a2b", "#f3e6d3", "#d9a441"), ("#2f4a6b", "#e8e0d1", "#c4553b"), ("#4d6b49", "#f1ebe0", "#d9a441"),
    ("#d3b070", "#2a2012", "#7d3a2b"), ("#5a4a78", "#ece6f3", "#7fa37a"), ("#3a3f4b", "#e8e0d1", "#c4553b"),
]


# ------------------------------------------------------------------ tên sách, tác giả
def display_title(filename: str) -> str:
    """Tên file dễ đọc hơn: bỏ đuôi file và tiền tố watermark kiểu '_OceanofPDF.com_'."""
    stem = Path(filename or "").stem
    stem = re.sub(r"(?i)_*oceanofpdf\.com_*", " ", stem)
    return re.sub(r"[\s_]+", " ", stem.replace("-", " ")).strip() or (filename or "")


def clean_title(raw: Optional[str]) -> str:
    """Bỏ phần quảng cáo sau tên sách ('(A Suspense Novel)', ': A Novel'); trả về '' nếu không phải tên sách."""
    title = re.sub(r"\s+", " ", raw or "").strip()
    if re.match(r"(?i)(microsoft word\b|untitled|unknown|không có tiêu đề|calibre)", title) or \
            re.search(r"(?i)(\.(pdf|epub|docx?|indd|qxd|rtf|txt)$|oceanofpdf|z-?lib|https?:|www\.)", title):
        return ""
    short = re.sub(r"\s*[(\[][^()\[\]]*[)\]]\s*$", "", title)
    short = re.sub(r"(?i)\s*:\s*an? (\w+ )?(novel|thriller|novella|memoir)$", "", short).strip(" -:")
    return short or title


def clean_author(raw: Optional[str]) -> str:
    """'Bates, Jeremy' -> 'Jeremy Bates'; trả về '' nếu không phải tên người."""
    author = re.sub(r"\s+", " ", raw or "").strip()
    if not author or re.search(r"(?i)^(unknown|anonymous|admin|user|calibre|author)\b|oceanofpdf|https?:|www\.|@", author):
        return ""
    parts = [p.strip() for p in author.split(",")]
    # Chỉ đảo khi vế đầu là một họ: 'Stephen King, Peter Straub' là hai tác giả
    if len(parts) == 2 and all(parts) and " " not in parts[0] and "&" not in author and ";" not in author:
        return f"{parts[1]} {parts[0]}"
    return author


@lru_cache(maxsize=512)
def _file_metadata(path: str, mtime: float) -> Tuple[str, str]:
    if is_epub(path):
        from app.services.epub_service import load_epub
        book = load_epub(path)
        return clean_title(book.title), clean_author(book.author)
    with fitz.open(path) as doc:
        meta = doc.metadata or {}
        return clean_title(meta.get("title")), clean_author(meta.get("author"))


def _detected(job: TranslationJob) -> Tuple[str, str]:
    try:
        return _file_metadata(job.file_path, Path(job.file_path).stat().st_mtime)
    except Exception as e:  # mất file gốc hoặc file hỏng: vẫn còn tên file để dùng
        logger.debug(f"Không đọc được thông tin sách của Job {job.id}: {e}")
        return "", ""


def book_title(job: TranslationJob) -> str:
    return job.title or _detected(job)[0] or display_title(job.filename)


def book_author(job: TranslationJob) -> str:
    """Tên tác giả, hoặc '' nếu không biết."""
    return job.author or _detected(job)[1]


# ------------------------------------------------------------------ bìa và màu gáy
def _luminance(c: RGB) -> float:
    r, g, b = ((v / 255) / 12.92 if v / 255 <= 0.03928 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: RGB, b: RGB) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _saturation(c: RGB) -> float:
    return (max(c) - min(c)) / 255


def _hex(c: RGB) -> str:
    return "#%02x%02x%02x" % c


def spine_colors(cover: Image.Image) -> Dict[str, str]:
    """Màu nền gáy, màu chữ (luôn đủ tương phản để đọc) và màu sọc, lấy từ ảnh bìa."""
    small = cover.convert("RGB").resize((60, 90)).quantize(8)
    raw = small.getpalette()
    palette: List[Tuple[float, RGB]] = [
        (count / 5400, tuple(raw[i * 3:i * 3 + 3])) for count, i in small.getcolors()
    ]
    # Nền: màu chiếm nhiều diện tích, ưu tiên màu rõ sắc hơn đen/xám
    bg = max(palette, key=lambda p: p[0] * (0.35 + 2 * _saturation(p[1])))[1]
    if _luminance(bg) > 0.85:  # trắng tinh / đen tuyền trông như lỗ hổng trên kệ
        bg = (239, 234, 224)
    elif _luminance(bg) < 0.006:
        bg = (24, 22, 26)
    inks = [c for _, c in palette if contrast(c, bg) >= 4.5]
    if inks:
        fg = max(inks, key=lambda c: _saturation(c) + contrast(c, bg) / 14)
    else:
        fg = max(((244, 237, 224), (23, 18, 14)), key=lambda c: contrast(c, bg))
        while contrast(fg, bg) < 4.5:  # nền trung tính: chỉnh nền đậm/nhạt dần tới khi đọc được chữ
            light_text = _luminance(fg) > 0.5
            bg = tuple(int(v * 0.93) if light_text else min(255, int(v + (255 - v) * 0.07) + 1) for v in bg)
    rest = [c for _, c in palette if contrast(c, bg) >= 1.35] or [fg]
    return {"bg": _hex(bg), "fg": _hex(fg), "accent": _hex(max(rest, key=_saturation))}


def _covers_dir() -> Path:
    return settings.OUTPUT_DIR / "covers"


def cover_path(job_id: str) -> Path:
    return _covers_dir() / f"{job_id}.jpg"


_shelf_cache: Dict[str, Dict[str, Any]] = {}
_shelf_lock = threading.Lock()
_prepare_lock = threading.Lock()
_preparing = False


def _plain_info(job_id: str) -> Dict[str, Any]:
    colors = PLAIN_SPINES[int(hashlib.md5(job_id.encode()).hexdigest(), 16) % len(PLAIN_SPINES)]
    return {"version": CACHE_VERSION, "cover_ratio": None, "spine": dict(zip(("bg", "fg", "accent"), colors))}


def _build_shelf_info(job: TranslationJob) -> Dict[str, Any]:
    info = _plain_info(job.id)
    cover = source_service(job.file_path).get_cover(job.file_path)
    if cover:
        with Image.open(io.BytesIO(cover[0])) as opened:
            image = opened.convert("RGB")
        image.thumbnail((640, 800))
        info["spine"] = spine_colors(image)
        info["cover_ratio"] = round(image.width / image.height, 3)
        image.save(cover_path(job.id), "JPEG", quality=85)
    return info


def shelf_info_if_ready(job_id: str) -> Optional[Dict[str, Any]]:
    return _shelf_cache.get(job_id)


def prepare_in_background(jobs: List[TranslationJob]) -> None:
    """Lấy bìa cho các cuốn chưa có (khoảng nửa giây mỗi cuốn) mà không bắt danh sách sách phải chờ."""
    global _preparing
    todo = [SimpleNamespace(id=j.id, file_path=j.file_path) for j in jobs if j.id not in _shelf_cache]
    with _prepare_lock:
        if not todo or _preparing:
            return
        _preparing = True

    def run():
        global _preparing
        try:
            for item in todo:
                shelf_info(item)
        finally:
            _preparing = False

    threading.Thread(target=run, daemon=True, name="book-covers").start()


def shelf_info(job: TranslationJob) -> Dict[str, Any]:
    """{'spine': {bg, fg, accent}, 'cover_ratio': rộng/cao hoặc None nếu sách không có bìa}"""
    info = _shelf_cache.get(job.id)
    if info:
        return info
    with _shelf_lock:
        if job.id in _shelf_cache:
            return _shelf_cache[job.id]
        saved = _covers_dir() / f"{job.id}.json"
        try:
            info = json.loads(saved.read_text(encoding="utf-8"))
            if info.get("version") != CACHE_VERSION or (info["cover_ratio"] and not cover_path(job.id).exists()):
                info = None
        except (OSError, ValueError, KeyError):
            info = None
        if not info:
            _covers_dir().mkdir(parents=True, exist_ok=True)
            try:
                info = _build_shelf_info(job)
                saved.write_text(json.dumps(info), encoding="utf-8")
            except Exception as e:  # mất file gốc hoặc ảnh hỏng: dùng gáy trơn, lần mở app sau thử lại
                logger.warning(f"Không lấy được bìa sách cho Job {job.id}: {e}")
                info = _plain_info(job.id)
        _shelf_cache[job.id] = info
        return info


def forget(job_id: str) -> None:
    """Xóa bìa đã lưu khi xóa sách."""
    _shelf_cache.pop(job_id, None)
    for f in (cover_path(job_id), _covers_dir() / f"{job_id}.json"):
        try:
            f.unlink(missing_ok=True)
        except OSError as e:
            logger.warning(f"Không xóa được file {f}: {e}")
