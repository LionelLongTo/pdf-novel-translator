"""Chơi với cuốn sách: hỏi chuyện, phân vai giọng đọc, gợi ý tối nay đọc gì."""
from typing import List, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.handlers.music_handler import _job
from app.services import ask_service, cast_service, tonight_service

router = APIRouter(tags=["companion"])
Agent = Literal["haiku", "hydrogen"]


class Question(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    index: int = Field(0, ge=0, description="Đoạn cuối cùng người đọc đã thấy; agent không được biết gì sau đó")
    whole: bool = Field(False, description="Đã đọc xong: được hỏi về cả cuốn")
    agent: Agent = "haiku"


class ScanRequest(BaseModel):
    index: int = Field(0, ge=0)
    agent: Agent = "haiku"


class TonightRequest(BaseModel):
    mood: str = Field("", max_length=300)
    skip: List[str] = Field(default_factory=list, max_length=200)
    agent: Agent = "haiku"


def _answer(call, *args):
    try:
        return call(*args)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=f"Agent chưa trả lời được, hãy thử lại. ({str(e)[:300]})")


@router.get("/ask/{job_id}")
def get_questions(job_id: str, db: Session = Depends(get_db)):
    """Các câu đã hỏi về cuốn này, cũ trước."""
    return ask_service.history(_job(job_id, db).id)


@router.post("/ask/{job_id}")
def ask(job_id: str, req: Question, db: Session = Depends(get_db)):
    """Hỏi một câu về phần đã đọc (khoảng 10 giây)."""
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Hãy nhập câu hỏi.")
    return _answer(ask_service.ask, db, _job(job_id, db), question, req.index, req.whole, req.agent)


@router.delete("/ask/{job_id}")
def clear_questions(job_id: str, db: Session = Depends(get_db)):
    ask_service.forget(_job(job_id, db).id)
    return []


@router.get("/cast/{job_id}")
def get_cast(job_id: str, start: int = 0, db: Session = Depends(get_db)):
    """Nhân vật và người nói của các đoạn đã nhận, từ đoạn `start`."""
    return cast_service.state(db, _job(job_id, db), start)


@router.post("/cast/{job_id}")
def scan_cast(job_id: str, req: ScanRequest, db: Session = Depends(get_db)):
    """Nhận người nói cho quãng chưa biết đầu tiên từ đoạn `index` (chạy nền, hỏi lại bằng GET)."""
    return cast_service.scan(db, _job(job_id, db), req.index, req.agent)


@router.post("/tonight")
def tonight(req: TonightRequest, db: Session = Depends(get_db)):
    """Gợi ý một cuốn đã dịch xong trên kệ (khoảng 10 giây)."""
    return _answer(tonight_service.pick, db, req.mood.strip(), req.skip, req.agent)
