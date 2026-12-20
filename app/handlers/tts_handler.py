from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.services import tts_service

router = APIRouter(prefix="/tts", tags=["tts"])


class SpeakRequest(BaseModel):
    engine: str = Field("vieneu-nano", description="vieneu-nano hoặc vieneu-turbo")
    voice: str = Field(..., description="Tên giọng, lấy từ GET /api/tts/engines")
    text: str = Field(..., max_length=3000)


@router.get("/engines")
async def get_engines():
    """Các engine giọng đọc, giọng của từng engine và gợi ý giọng hợp truyện kinh dị (lần đầu có thể mất vài chục giây để nạp model)."""
    return await run_in_threadpool(tts_service.list_engines)


@router.post("/speak")
async def speak(req: SpeakRequest):
    """Đọc một đoạn văn, trả về file WAV (có lưu đệm)."""
    try:
        path = await run_in_threadpool(tts_service.speak, req.engine, req.voice, req.text)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "private, max-age=86400"})
