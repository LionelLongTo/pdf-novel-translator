from fastapi import APIRouter
from pydantic import BaseModel

from app.services import phone_server

router = APIRouter(prefix="/phone", tags=["phone"])


class PhoneUpdate(BaseModel):
    enabled: bool


@router.get("")
def get_phone_access():
    """Trạng thái trang đọc cho điện thoại, kèm địa chỉ và mã QR khi đang bật."""
    return phone_server.state()


@router.put("")
def set_phone_access(update: PhoneUpdate):
    return phone_server.set_enabled(update.enabled)


@router.post("/reset-key")
def reset_phone_key():
    """Đổi mã truy cập: các điện thoại cũ phải quét lại."""
    return phone_server.reset_key()
