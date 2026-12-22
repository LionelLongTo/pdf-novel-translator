from sqlalchemy import create_engine, event
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from app.config import settings

# Đối với SQLite, cần check_same_thread=False
connect_args = {}
if settings.DATABASE_URL.startswith("sqlite"):
    # timeout: nhiều cuốn dịch cùng lúc -> chờ lượt ghi thay vì báo "database is locked"
    connect_args = {"check_same_thread": False, "timeout": 30}

engine_kwargs = {}
if not settings.DATABASE_URL.startswith("sqlite"):
    # PostgreSQL từ xa (Neon): server tự đóng kết nối nhàn rỗi / khi mạng chập chờn
    # -> kiểm tra kết nối trước khi dùng và thay kết nối cũ định kỳ, tránh lỗi "SSL connection has been closed unexpectedly"
    engine_kwargs = {"pool_pre_ping": True, "pool_recycle": 300}
    # Mạng nghẽn: báo lỗi sau vài giây (tính cho mỗi địa chỉ của server) thay vì treo mãi
    connect_args = {"connect_timeout": 8}

engine = create_engine(
    settings.DATABASE_URL, connect_args=connect_args, **engine_kwargs
)

if settings.DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def enable_wal(dbapi_connection, _record):
        """WAL: giao diện vẫn đọc được trong lúc các luồng dịch đang ghi."""
        dbapi_connection.execute("PRAGMA journal_mode=WAL")

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
