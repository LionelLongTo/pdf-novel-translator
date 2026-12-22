from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.config import settings
from app.services import runtime_settings
from app.services.translation_manager import TranslationManager

router = APIRouter(prefix="/queue", tags=["queue"])


class QueueSettingsUpdate(BaseModel):
    max_concurrent: int = Field(..., ge=runtime_settings.MIN_CONCURRENT, le=runtime_settings.MAX_CONCURRENT,
                                description="Số cuốn được dịch cùng lúc")


def _state():
    return {
        "max_concurrent": runtime_settings.get_max_concurrent(),
        "running": TranslationManager.running_count(),
        "min": runtime_settings.MIN_CONCURRENT,
        "max": runtime_settings.MAX_CONCURRENT,
        "provider_speed": runtime_settings.all_speeds(),
        # Model trong .env, dùng khi người dùng chưa chọn model
        "default_models": {"openrouter": settings.OPENROUTER_MODEL, "google": settings.GEMINI_MODEL},
    }


@router.get("/settings")
def get_queue_settings():
    """Số cuốn chạy cùng lúc, số cuốn đang chạy và tốc độ dịch đã đo của từng provider."""
    return _state()


@router.put("/settings")
def update_queue_settings(update: QueueSettingsUpdate):
    """Đổi số cuốn chạy cùng lúc; nếu tăng lên thì cho các cuốn đang chờ chạy ngay."""
    runtime_settings.set_max_concurrent(update.max_concurrent)
    TranslationManager.dispatch_queue()
    return _state()
