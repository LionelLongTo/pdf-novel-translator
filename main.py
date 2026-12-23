import threading
import time

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import logging
from sqlalchemy import inspect, text
from sqlalchemy.exc import OperationalError

from app.database import engine, Base
from app.config import settings
from app.handlers import translate_router, glossary_router, queue_router, tts_router, phone_router, shelf_router, music_router, companion_router

# Cấu hình logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Đã kết nối và nâng cấp xong cơ sở dữ liệu chưa (khi chưa xong, API trả lỗi 503 rõ ràng thay vì treo)
db_ready = threading.Event()
DB_RETRY_SECONDS = 10

# Các cột được thêm sau này, để nâng cấp cơ sở dữ liệu cũ (SQLite / PostgreSQL)
ADDED_COLUMNS = {
    "translator_provider": "VARCHAR(50) DEFAULT 'openrouter'",
    "translator_model": "VARCHAR(100) DEFAULT 'deepseek-v4-pro'",
    "source_language": "VARCHAR(10) DEFAULT 'en'",
    "queued_at": "TIMESTAMP NULL",
    "title": "VARCHAR(255) NULL",
    "author": "VARCHAR(255) NULL",
}


def init_database():
    """Tạo bảng nếu chưa có và thêm các cột còn thiếu. Báo lỗi nếu không kết nối được."""
    logger.info("Đang khởi tạo các bảng cơ sở dữ liệu...")
    Base.metadata.create_all(bind=engine)
    columns = {col["name"] for col in inspect(engine).get_columns("translation_jobs")}
    for name, definition in ADDED_COLUMNS.items():
        if name not in columns:
            logger.info(f"Đang nâng cấp database: thêm cột {name} vào bảng translation_jobs...")
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE translation_jobs ADD COLUMN {name} {definition}"))
    db_ready.set()
    logger.info("Khởi tạo cơ sở dữ liệu thành công.")


def connect_database_and_resume_queue():
    """Thử kết nối tới khi được (mạng chập chờn), rồi cho các cuốn đang chờ trong hàng đợi chạy tiếp."""
    from app.services import phone_server
    from app.services.translation_manager import TranslationManager
    while not db_ready.is_set():
        try:
            init_database()
        except Exception as e:
            logger.error(f"Chưa kết nối được cơ sở dữ liệu, thử lại sau {DB_RETRY_SECONDS} giây: {str(e).splitlines()[0]}")
            time.sleep(DB_RETRY_SECONDS)
    phone_server.start_if_enabled()
    TranslationManager.dispatch_queue()


app = FastAPI(
    title="AI Book Translator API",
    description="Backend FastAPI dịch thuật sách PDF/EPUB tiếng Anh, Pháp, Tây Ban Nha, Đức, Ý, Nga, Hà Lan, Nhật, Trung sang tiếng Việt sử dụng AI (Gemini qua OpenRouter) với ngữ cảnh cuộn chiếu.",
    version="1.0.0"
)

DB_UNAVAILABLE = "Chưa kết nối được cơ sở dữ liệu. Hãy kiểm tra mạng; app sẽ tự thử lại."


# Khai báo trước CORSMiddleware để phản hồi lỗi vẫn có header CORS cho frontend đọc được
@app.middleware("http")
async def require_database(request: Request, call_next):
    needs_db = request.url.path.startswith("/api/") and not request.url.path.startswith("/api/tts/")
    if needs_db and not db_ready.is_set() and request.method != "OPTIONS":
        return JSONResponse(status_code=503, content={"detail": DB_UNAVAILABLE})
    return await call_next(request)


@app.exception_handler(OperationalError)
async def database_error(request: Request, exc: OperationalError):
    logger.error(f"Mất kết nối cơ sở dữ liệu: {str(exc).splitlines()[0]}")
    return JSONResponse(status_code=503, content={"detail": DB_UNAVAILABLE})


# Cấu hình CORS
app.add_middleware(
    CORSMiddleware,
    # Chỉ giao diện chạy trên máy này: trang web khác không đọc được mã truy cập của điện thoại hay điều khiển app
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Đăng ký các router
app.include_router(translate_router, prefix="/api")
app.include_router(glossary_router, prefix="/api")
app.include_router(queue_router, prefix="/api")
app.include_router(tts_router, prefix="/api")
app.include_router(phone_router, prefix="/api")
app.include_router(shelf_router, prefix="/api")
app.include_router(music_router, prefix="/api")
app.include_router(companion_router, prefix="/api")


@app.on_event("shutdown")
def stop_helpers():
    """Tắt trang đọc cho điện thoại và tiến trình đọc giọng VieNeu khi server dừng."""
    from app.services import phone_server, tts_service
    phone_server.stop()
    tts_service.shutdown()


@app.on_event("startup")
def start_database_connection():
    """Kết nối cơ sở dữ liệu ở luồng nền để server lên ngay cả khi mạng chưa thông."""
    threading.Thread(target=connect_database_and_resume_queue, daemon=True, name="db-init").start()

@app.get("/")
def read_root():
    return {
        "message": "AI Book Translator API is running smoothly.",
        "docs": "/docs",
        "supported_formats": ["PDF", "EPUB"]
    }

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG
    )
