from typing import List, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.services import runtime_settings

router = APIRouter(prefix="/shelf", tags=["shelf"])


class ShelfTier(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    name: str = Field(default="", max_length=60)
    books: List[str] = Field(default_factory=list, max_length=5000)  # mã sách, từ trái sang phải


class ShelfLayout(BaseModel):
    tiers: Optional[List[ShelfTier]] = Field(default=None, max_length=100)  # None: chưa tự xếp lần nào


@router.get("", response_model=ShelfLayout)
def get_shelf():
    """Cách người dùng xếp tủ sách: các tầng từ trên xuống."""
    return {"tiers": runtime_settings.get_value("shelf")}


@router.put("", response_model=ShelfLayout)
def save_shelf(layout: ShelfLayout):
    runtime_settings.set_value("shelf", layout.model_dump()["tiers"])
    return layout
