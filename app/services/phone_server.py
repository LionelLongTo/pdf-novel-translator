"""
Trang đọc truyện cho điện thoại trong cùng Wi-Fi.

Chạy thành một server riêng (cổng PHONE_PORT, mở ra mạng nội bộ), tách khỏi API chính (chỉ nghe ở máy này):
điện thoại chỉ xem được sách đã dịch, tải PDF/EPUB và lưu vị trí đọc; không xóa, tải lên hay bắt đầu dịch được.
Muốn vào phải có mã bí mật nằm trong mã QR (sau lần đầu lưu vào cookie). Mặc định tắt, bật trên giao diện.
"""
import logging
import secrets
import socket
import threading
from pathlib import Path
from typing import List, Optional

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.repositories import JobRepository
from app.schemas import ReadingPositionUpdate
from app.services import runtime_settings
from app.services.reading_service import ReadingService
from app.services.translation_manager import TranslationManager

logger = logging.getLogger(__name__)

PAGE_DIR = Path(__file__).resolve().parent.parent / "phone"
COOKIE = "nt_phone_key"

phone_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

_lock = threading.RLock()
_server: Optional[uvicorn.Server] = None
_thread: Optional[threading.Thread] = None
_error: Optional[str] = None

NEED_KEY_PAGE = """<!DOCTYPE html><html lang="vi"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>NovelTrans</title>
<body style="font:17px/1.6 system-ui;background:#f1ebe0;color:#22304a;padding:15vh 24px;text-align:center">
<h1 style="font-size:24px">Hãy quét lại mã QR</h1>
<p>Trên máy tính, mở NovelTrans, bấm "Đọc trên điện thoại" rồi quét mã QR bằng camera.</p>"""


# ------------------------------------------------------------------ các trang cho điện thoại
def _valid_key(value: Optional[str]) -> bool:
    key = runtime_settings.get_value("phone_key")
    return bool(key and value) and secrets.compare_digest(value.encode(), key.encode())


@phone_app.middleware("http")
async def require_key(request: Request, call_next):
    if request.url.path == "/" and "k" in request.query_params:
        if _valid_key(request.query_params["k"]):
            response = RedirectResponse("/", status_code=303)
            response.set_cookie(COOKIE, request.query_params["k"], max_age=365 * 86400, httponly=True, samesite="lax")
            return response
        return HTMLResponse(NEED_KEY_PAGE, status_code=401)
    if not _valid_key(request.cookies.get(COOKIE)):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Mã truy cập không còn đúng. Hãy quét lại mã QR trên máy tính."}, status_code=401)
        return HTMLResponse(NEED_KEY_PAGE, status_code=401)
    response = await call_next(request)
    response.headers.setdefault("Cache-Control", "no-cache")
    return response


@phone_app.get("/")
def index():
    return FileResponse(PAGE_DIR / "index.html")


@phone_app.get("/phone.js")
def script():
    return FileResponse(PAGE_DIR / "phone.js", media_type="text/javascript")


@phone_app.get("/phone.css")
def style():
    return FileResponse(PAGE_DIR / "phone.css", media_type="text/css")


def _job(job_id: str, db: Session = Depends(get_db)):
    job = JobRepository.get_by_id(db, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy cuốn sách này.")
    return job


@phone_app.get("/api/books")
def list_books(db: Session = Depends(get_db)):
    return ReadingService.list_books(db)


@phone_app.get("/api/books/{job_id}")
def read_book(job=Depends(_job), db: Session = Depends(get_db)):
    return ReadingService.content(db, job)


@phone_app.get("/api/books/{job_id}/position")
def get_position(job=Depends(_job), db: Session = Depends(get_db)):
    return ReadingService.get_position(db, job.id)


@phone_app.put("/api/books/{job_id}/position")
def put_position(update: ReadingPositionUpdate, job=Depends(_job), db: Session = Depends(get_db)):
    return ReadingService.save_position(db, job.id, update.index, update.percent, "phone")


@phone_app.get("/api/books/{job_id}/pdf")
def download_pdf(job=Depends(_job), db: Session = Depends(get_db)):
    path = TranslationManager.ensure_pdf(db, job)
    if not path:
        raise HTTPException(status_code=400, detail="Sách chưa dịch xong hoặc chưa tạo được file PDF.")
    return FileResponse(str(path), media_type="application/pdf", filename=f"dich_{Path(job.filename).stem}.pdf")


@phone_app.get("/api/books/{job_id}/epub")
def download_epub(job=Depends(_job), db: Session = Depends(get_db)):
    if not ReadingService.is_finished(job):
        raise HTTPException(status_code=400, detail="Sách chưa dịch xong nên chưa tải được EPUB.")
    path = TranslationManager.export_epub(db, job)
    return FileResponse(str(path), media_type="application/epub+zip", filename=f"dich_{Path(job.filename).stem}.epub")


# ------------------------------------------------------------------ bật / tắt server
def _addresses() -> List[str]:
    """Địa chỉ của máy này trong mạng nội bộ, địa chỉ đang ra Internet đứng đầu."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))  # UDP: không gửi gì, chỉ để hệ điều hành chọn card mạng
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    return [ip for ip in dict.fromkeys(found) if not ip.startswith(("127.", "169.254."))]


def _qr(url: str) -> Optional[str]:
    try:
        import segno
    except ImportError:
        logger.warning("Chưa cài segno nên không tạo được mã QR (pip install segno).")
        return None
    return segno.make(url, error="m").svg_data_uri(scale=6, border=2, dark="#22304a", light="#ffffff")


def _running() -> bool:
    return bool(_thread and _thread.is_alive())


def _start() -> None:
    global _server, _thread, _error
    if _running():
        return
    _error = None
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("0.0.0.0", settings.PHONE_PORT))
    except OSError as e:
        sock.close()
        _error = f"Không mở được cổng {settings.PHONE_PORT}: {e.strerror or e}. Đổi PHONE_PORT trong .env rồi mở lại app."
        logger.error(_error)
        return
    # access_log tắt để mã bí mật trong địa chỉ không lọt vào file log
    _server = uvicorn.Server(uvicorn.Config(phone_app, log_config=None, access_log=False, timeout_graceful_shutdown=2))
    _thread = threading.Thread(target=_server.run, kwargs={"sockets": [sock]}, daemon=True, name="phone-server")
    _thread.start()
    logger.info(f"Đã mở trang đọc cho điện thoại ở cổng {settings.PHONE_PORT}.")


def stop() -> None:
    with _lock:
        if _running():
            _server.should_exit = True
            _thread.join(timeout=5)


def start_if_enabled() -> None:
    with _lock:
        if runtime_settings.get_value("phone_enabled"):
            _start()


def set_enabled(enabled: bool) -> dict:
    with _lock:
        if enabled:
            if not runtime_settings.get_value("phone_key"):
                reset_key()
            _start()
        else:
            stop()
        runtime_settings.set_value("phone_enabled", enabled)
        return state()


def reset_key() -> dict:
    """Đổi mã: mọi điện thoại đã quét trước đó phải quét lại."""
    runtime_settings.set_value("phone_key", secrets.token_urlsafe(18))
    return state()


def state() -> dict:
    running = _running()
    key = runtime_settings.get_value("phone_key")
    urls = [f"http://{ip}:{settings.PHONE_PORT}/?k={key}" for ip in _addresses()] if running and key else []
    return {
        "enabled": bool(runtime_settings.get_value("phone_enabled")),
        "running": running,
        "error": _error,
        "addresses": [{"url": url, "qr": _qr(url)} for url in urls],
    }
