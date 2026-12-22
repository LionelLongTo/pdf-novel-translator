"""
Giọng đọc truyện bằng VieNeu-TTS (chạy trên máy, miễn phí).

VieNeu được cài trong một môi trường Python riêng (VIENEU_PYTHON). Backend mở một tiến trình
app/tts/vieneu_worker.py bằng Python đó, giữ model trong bộ nhớ, và gửi yêu cầu lần lượt qua stdin/stdout.
File âm thanh được lưu đệm trong TTS_CACHE_DIR theo (model, giọng, câu) để đọc lại không phải tạo lại.
"""
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from app.config import settings

logger = logging.getLogger(__name__)

WORKER_SCRIPT = Path(__file__).resolve().parent.parent / "tts" / "vieneu_worker.py"

# Các "engine" người dùng chọn được -> chế độ model của VieNeu
ENGINES = {
    "vieneu-nano": {
        "mode": "v3nano",
        "label": "VieNeu Nano",
        "description": "Chạy trên máy, nhanh gấp ~5 lần tốc độ nghe; chất lượng khá. Hợp để nghe liên tục.",
    },
    "vieneu-turbo": {
        "mode": "v3turbo",
        "label": "VieNeu Turbo",
        "description": "Chạy trên máy (CPU), giọng hay hơn nhưng chỉ vừa kịp tốc độ nghe; máy bận có thể bị ngắt quãng.",
        "description_gpu": "Chạy trên GPU, giọng hay hơn Nano và nhanh gấp ~4 lần tốc độ nghe. Khuyên dùng.",
    },
}

# Phong cách kể chuyện / đọc truyện: gợi ý cho truyện kinh dị
HORROR_STYLES = {"doc_truyen"}
HORROR_WORDS = ("kể chuyện", "đọc truyện")


class VieneuWorker:
    def __init__(self):
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._next_id = 0
        self._voices_cache: dict = {}
        self._gpu: dict = {}

    @staticmethod
    def available() -> bool:
        return bool(settings.VIENEU_PYTHON) and Path(settings.VIENEU_PYTHON).is_file()

    def _ensure(self):
        if self._proc and self._proc.poll() is None:
            return
        if not self.available():
            raise RuntimeError("Chưa cấu hình VIENEU_PYTHON (Python của môi trường đã cài vieneu) trong file .env.")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        env = dict(os.environ, PYTHONIOENCODING="utf-8", HF_HUB_DISABLE_SYMLINKS_WARNING="1")
        logger.info(f"Khởi động tiến trình VieNeu: {settings.VIENEU_PYTHON}")
        self._proc = subprocess.Popen(
            [settings.VIENEU_PYTHON, str(WORKER_SCRIPT)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", bufsize=1, creationflags=creationflags, env=env,
        )
        ready = self._proc.stdout.readline()
        if not ready or '"ready"' not in ready:
            self._proc.kill()
            self._proc = None
            raise RuntimeError("Tiến trình VieNeu không khởi động được (kiểm tra VIENEU_PYTHON và gói vieneu).")

    def call(self, payload: dict) -> dict:
        with self._lock:
            self._ensure()
            self._next_id += 1
            payload = dict(payload, id=self._next_id)
            try:
                self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                self._proc.stdin.flush()
                while True:
                    line = self._proc.stdout.readline()
                    if not line:
                        raise RuntimeError("Tiến trình VieNeu đã dừng đột ngột.")
                    try:
                        resp = json.loads(line)
                    except json.JSONDecodeError:
                        continue  # bỏ qua dòng in thừa của thư viện
                    if resp.get("id") == payload["id"]:
                        break
            except Exception:
                if self._proc and self._proc.poll() is None:
                    self._proc.kill()
                self._proc = None
                raise
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error") or "VieNeu báo lỗi không rõ.")
        return resp

    def voices(self, mode: str) -> list:
        if mode not in self._voices_cache:
            resp = self.call({"cmd": "voices", "mode": mode})
            self._voices_cache[mode] = resp["voices"]
            self._gpu[mode] = bool(resp.get("gpu"))
        return self._voices_cache[mode]

    def on_gpu(self, mode: str) -> bool:
        return self._gpu.get(mode, False)

    def stop(self):
        if self._proc and self._proc.poll() is None:
            self._proc.kill()
        self._proc = None


_worker = VieneuWorker()


def _clean_text(text: str) -> str:
    """Bỏ ký hiệu markdown (*nghiêng*, **đậm**) và khoảng trắng thừa trước khi đọc."""
    text = re.sub(r"\*{1,2}([^*\n]+)\*{1,2}", r"\1", text or "")
    text = text.replace("*", "").replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def list_engines() -> list:
    available = VieneuWorker.available()
    result = []
    for key, info in ENGINES.items():
        entry = {"id": key, "label": info["label"], "description": info["description"],
                 "available": available, "voices": []}
        if available:
            try:
                for v in _worker.voices(info["mode"]):
                    horror = v.get("style") in HORROR_STYLES or any(w in (v.get("description") or "").lower() for w in HORROR_WORDS)
                    entry["voices"].append({**v, "recommended_horror": horror})
                entry["gpu"] = _worker.on_gpu(info["mode"])
                if entry["gpu"] and info.get("description_gpu"):
                    entry["description"] = info["description_gpu"]
            except Exception as e:
                entry["available"] = False
                entry["error"] = str(e)
        result.append(entry)
    return result


def _cache_path(engine: str, voice: str, text: str) -> Path:
    key = hashlib.sha1(f"{engine}|{voice}|{text}".encode("utf-8")).hexdigest()
    return settings.TTS_CACHE_DIR / key[:2] / f"{key}.wav"


def _trim_cache():
    """Giữ thư mục đệm dưới TTS_CACHE_MAX_MB: xóa file cũ nhất trước."""
    try:
        files = [p for p in settings.TTS_CACHE_DIR.rglob("*.wav")]
        total = sum(p.stat().st_size for p in files)
        limit = settings.TTS_CACHE_MAX_MB * 1024 * 1024
        if total <= limit:
            return
        for p in sorted(files, key=lambda f: f.stat().st_atime):
            total -= p.stat().st_size
            p.unlink(missing_ok=True)
            if total <= limit * 0.85:
                break
    except Exception as e:
        logger.warning(f"Không dọn được thư mục đệm giọng đọc: {e}")


def speak(engine: str, voice: str, text: str) -> Path:
    """Trả về đường dẫn file WAV của câu (tạo mới nếu chưa có trong bộ đệm)."""
    if engine not in ENGINES:
        raise ValueError(f"Engine giọng đọc không hợp lệ: {engine}")
    text = _clean_text(text)
    if not text:
        raise ValueError("Không có nội dung để đọc.")
    if len(text) > 3000:
        raise ValueError("Đoạn văn quá dài để đọc một lần (tối đa 3000 ký tự).")
    out = _cache_path(engine, voice, text)
    if out.exists():
        os.utime(out, None)
        return out
    started = time.time()
    resp = _worker.call({"cmd": "speak", "mode": ENGINES[engine]["mode"], "voice": voice, "text": text, "out": str(out)})
    logger.info(f"VieNeu ({engine}, {voice}): {resp.get('duration')}s giọng đọc trong {time.time() - started:.1f}s")
    _trim_cache()
    return out


def shutdown():
    _worker.stop()
