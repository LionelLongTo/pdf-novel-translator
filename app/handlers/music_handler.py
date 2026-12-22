from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import TranslationJob
from app.services import music_service

router = APIRouter(prefix="/music", tags=["music"])


class MusicRequest(BaseModel):
    agent: Literal["haiku", "hydrogen"] = "haiku"
    wish: str = Field(default="", max_length=200, description="Ý muốn thêm của người đọc, ví dụ 'chỉ piano'")


def _job(job_id: str, db: Session) -> TranslationJob:
    job = db.get(TranslationJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy sách.")
    return job


@router.get("/{job_id}")
def get_music(job_id: str, db: Session = Depends(get_db)):
    """Nhạc đã chọn cho cuốn này và agent có đang chọn hay không."""
    return music_service.state(_job(job_id, db).id)


@router.post("/{job_id}")
def pick_music(job_id: str, req: MusicRequest, db: Session = Depends(get_db)):
    """Bắt đầu cho agent chọn nhạc (chạy nền); hỏi lại bằng GET tới khi `picking` là null."""
    return music_service.start(db, _job(job_id, db), req.agent, req.wish)
