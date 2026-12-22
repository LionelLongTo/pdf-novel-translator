"""
Cài đặt lúc chạy được lưu ra file JSON (không cần database):
- max_concurrent_jobs: số cuốn được dịch cùng lúc, phần còn lại xếp hàng đợi.
- provider_speed: tốc độ dịch đo được của từng provider/model (giây cho mỗi trang),
  dùng để ước tính thời gian còn lại.
- phone_enabled, phone_key: trang đọc trên điện thoại có bật không và mã truy cập của nó.
- shelf: cách xếp tủ sách, [{id, name, books: [mã sách]}] từ tầng trên xuống.
"""
import json
import logging
import threading
from typing import Optional

from app.config import settings

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_cache: Optional[dict] = None

MIN_CONCURRENT, MAX_CONCURRENT = 1, 6
_EMA_ALPHA = 0.3  # trọng số cho lần đo mới nhất


def _load() -> dict:
    global _cache
    if _cache is None:
        data = {}
        try:
            if settings.RUNTIME_SETTINGS_FILE.exists():
                data = json.loads(settings.RUNTIME_SETTINGS_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"Không đọc được {settings.RUNTIME_SETTINGS_FILE}: {e}. Dùng giá trị mặc định.")
        data.setdefault("max_concurrent_jobs", settings.MAX_CONCURRENT_JOBS)
        data.setdefault("provider_speed", {})
        _cache = data
    return _cache


def _save() -> None:
    try:
        settings.RUNTIME_SETTINGS_FILE.write_text(json.dumps(_cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning(f"Không ghi được {settings.RUNTIME_SETTINGS_FILE}: {e}")


def get_value(name: str):
    with _lock:
        return _load().get(name)


def set_value(name: str, value) -> None:
    with _lock:
        _load()[name] = value
        _save()


def get_max_concurrent() -> int:
    with _lock:
        value = int(_load().get("max_concurrent_jobs") or settings.MAX_CONCURRENT_JOBS)
    return max(MIN_CONCURRENT, min(MAX_CONCURRENT, value))


def set_max_concurrent(value: int) -> int:
    value = max(MIN_CONCURRENT, min(MAX_CONCURRENT, int(value)))
    with _lock:
        _load()["max_concurrent_jobs"] = value
        _save()
    return value


def speed_key(provider: Optional[str], model: Optional[str]) -> str:
    return f"{provider or 'openrouter'}:{model or ''}"


def record_speed(key: str, seconds: float, pages: int) -> None:
    """Ghi nhận một phân đoạn đã dịch xong: cập nhật trung bình động (giây/trang) của provider."""
    if pages <= 0 or seconds <= 0:
        return
    sec_per_page = seconds / pages
    with _lock:
        speeds = _load()["provider_speed"]
        entry = speeds.get(key)
        if entry and entry.get("samples"):
            entry["sec_per_page"] = round(_EMA_ALPHA * sec_per_page + (1 - _EMA_ALPHA) * entry["sec_per_page"], 2)
            entry["samples"] = entry["samples"] + 1
        else:
            speeds[key] = {"sec_per_page": round(sec_per_page, 2), "samples": 1}
        _save()


def get_speed(key: str) -> Optional[float]:
    with _lock:
        entry = _load()["provider_speed"].get(key)
    return entry["sec_per_page"] if entry else None


def all_speeds() -> dict:
    with _lock:
        return json.loads(json.dumps(_load()["provider_speed"]))
