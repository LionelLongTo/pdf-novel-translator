"""Hai agent dùng cho phần đọc sách (chọn nhạc, hỏi chuyện cuốn sách, phân vai, gợi ý sách): Claude Haiku và Gemini Hydrogen."""
import logging
from typing import Any, Dict, Tuple

from app.services.translator_service import TranslatorService

logger = logging.getLogger(__name__)

AGENTS = {
    "haiku": {"label": "Claude Haiku", "model": "claude-haiku-5-5"},
    "hydrogen": {"label": "Gemini Hydrogen", "model": "gemini-4-hydrogen-low"},
}


def other(agent: str) -> str:
    return next(name for name in AGENTS if name != agent)


def ask_json(agent: str, system: str, prompt: str, web_search: bool = False, timeout: int = 180) -> Dict[str, Any]:
    """Hỏi agent, trả về object JSON trong câu trả lời."""
    translator = TranslatorService()
    call = translator._call_claude_cli if agent == "haiku" else translator._call_antigravity_cli
    text = call(system, prompt, model=AGENTS[agent]["model"], web_search=web_search, timeout=timeout)
    answer = translator._clean_and_parse_json(text)
    if not isinstance(answer, dict):
        raise RuntimeError("Agent trả lời sai định dạng.")
    return answer


def ask_json_or_other(agent: str, system: str, prompt: str, timeout: int = 180) -> Tuple[Dict[str, Any], str]:
    """Như ask_json, nhưng agent này từ chối (cảnh máu me) hoặc lỗi thì chuyển sang agent kia. Trả về kèm tên agent đã trả lời."""
    try:
        return ask_json(agent, system, prompt, timeout=timeout), agent
    except Exception as first:
        second = other(agent)
        logger.info(f"Agent {agent} không trả lời được ({str(first)[:200]}), chuyển sang {second}.")
        try:
            return ask_json(second, system, prompt, timeout=timeout), second
        except Exception as e:
            raise RuntimeError(
                f"{AGENTS[agent]['label']}: {str(first)[:140]} · {AGENTS[second]['label']}: {str(e)[:140]}"
            ) from e
