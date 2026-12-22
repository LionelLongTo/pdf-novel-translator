import os
from pathlib import Path
from dotenv import load_dotenv

# Tải file .env từ thư mục gốc của dự án
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

class Settings:
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    OPENROUTER_MODEL: str = os.getenv("OPENROUTER_MODEL", "google/gemini-2.5-flash")
    OPENROUTER_ALLOW_FALLBACKS: bool = os.getenv("OPENROUTER_ALLOW_FALLBACKS", "False").lower() in ("true", "1", "yes")
    
    
    TRANSLATOR_PROVIDER: str = os.getenv("TRANSLATOR_PROVIDER", "openrouter")
    GEMINI_API_KEYS: str = os.getenv("GEMINI_API_KEYS", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    
    ALIBABA_API_KEY: str = os.getenv("ALIBABA_API_KEY", "")
    # Mặc định sử dụng URL Singapore International hoặc URL được cấu hình từ .env
    ALIBABA_BASE_URL: str = os.getenv("ALIBABA_BASE_URL", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")
    
    # Antigravity CLI (agy) - chạy headless qua subprocess, dùng tài khoản Google đã đăng nhập sẵn bằng `agy`
    ANTIGRAVITY_CLI_PATH: str = os.getenv("ANTIGRAVITY_CLI_PATH", "agy")
    # Để trống = dùng model mặc định của agy. Xem danh sách bằng lệnh `agy models`
    ANTIGRAVITY_MODEL: str = os.getenv("ANTIGRAVITY_MODEL", "")
    ANTIGRAVITY_EFFORT: str = os.getenv("ANTIGRAVITY_EFFORT", "")
    ANTIGRAVITY_TIMEOUT: int = int(os.getenv("ANTIGRAVITY_TIMEOUT", "600"))
    # Thư mục làm việc riêng (trống) cho agent, tránh để agent đụng vào source dự án
    ANTIGRAVITY_WORKDIR: Path = Path(os.getenv("ANTIGRAVITY_WORKDIR", str(BASE_DIR / ".agy_workspace")))

    # Claude Code CLI (`claude -p`) - dùng tài khoản đã đăng nhập bằng `claude auth login`
    CLAUDE_CLI_PATH: str = os.getenv("CLAUDE_CLI_PATH", "claude")
    # sonnet / opus / haiku hoặc tên model đầy đủ
    CLAUDE_MODEL: str = os.getenv("CLAUDE_MODEL", "sonnet")
    CLAUDE_TIMEOUT: int = int(os.getenv("CLAUDE_TIMEOUT", "900"))
    CLAUDE_WORKDIR: Path = Path(os.getenv("CLAUDE_WORKDIR", str(BASE_DIR / ".claude_workspace")))
    # Claude từ chối dịch một chunk -> dịch lại chunk đó bằng Antigravity CLI (đặt False để tắt)
    CLAUDE_REFUSAL_FALLBACK: bool = os.getenv("CLAUDE_REFUSAL_FALLBACK", "True").lower() in ("true", "1", "yes")

    # Giọng đọc truyện VieNeu-TTS: Python của môi trường đã cài `pip install vieneu`
    VIENEU_PYTHON: str = os.getenv("VIENEU_PYTHON", "")
    TTS_CACHE_DIR: Path = Path(os.getenv("TTS_CACHE_DIR", str(BASE_DIR / "tts_cache")))
    TTS_CACHE_MAX_MB: int = int(os.getenv("TTS_CACHE_MAX_MB", "2048"))

    # Hàng đợi dịch: số cuốn chạy cùng lúc mặc định (đổi được trên giao diện, lưu ở RUNTIME_SETTINGS_FILE)
    MAX_CONCURRENT_JOBS: int = int(os.getenv("MAX_CONCURRENT_JOBS", "2"))
    RUNTIME_SETTINGS_FILE: Path = Path(os.getenv("RUNTIME_SETTINGS_FILE", str(BASE_DIR / "runtime_settings.json")))

    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./pdf_translator.db")
    
    UPLOAD_DIR: Path = Path(os.getenv("UPLOAD_DIR", str(BASE_DIR / "uploads")))
    OUTPUT_DIR: Path = Path(os.getenv("OUTPUT_DIR", str(BASE_DIR / "outputs")))
    
    HOST: str = os.getenv("HOST", "127.0.0.1")
    PORT: int = int(os.getenv("PORT", "8000"))
    # Cổng của trang đọc trên điện thoại (chỉ mở khi bật tính năng này trên giao diện)
    PHONE_PORT: int = int(os.getenv("PHONE_PORT", "8090"))
    DEBUG: bool = os.getenv("DEBUG", "True").lower() in ("true", "1", "yes")

settings = Settings()

# Đảm bảo các thư mục upload/output được tạo
settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
settings.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
