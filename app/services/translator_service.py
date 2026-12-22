import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from typing import Dict, List, Optional, Tuple, Any
from openai import OpenAI
from app.config import settings
from app.services.languages import LANGUAGES, DEFAULT_LANGUAGE, count_cjk, normalize as normalize_language

logger = logging.getLogger(__name__)


class NonRetryableTranslationError(RuntimeError):
    """Lỗi mà thử lại cũng vô ích: tài khoản bị khóa, chưa đăng nhập, sai model..."""


class TranslationRefusedError(RuntimeError):
    """Model từ chối dịch hoặc trả về nội dung không phải bản dịch (quá ngắn, thiếu thẻ, lời xin lỗi...)."""


# Dấu hiệu lỗi không thể thử lại trong thông báo lỗi của CLI
_NON_RETRYABLE_MARKERS = (
    "permission_denied", "code 403", "(403)", "violation of terms", "disabled in this account",
    "authentication required", "failed to authenticate", "not logged in", "please run /login",
    "oauth session expired", "invalid model", "invalid api key",
)

# Câu mở đầu thường gặp khi model từ chối
_REFUSAL_PATTERNS = re.compile(
    r"\bI can(?:not|'t|’t)\b|\bI(?:'m|’m| am) (?:not able|unable|sorry)\b|\bI won(?:'t|’t)\b|"
    r"\bI must decline\b|Tôi không thể|Mình không thể|Xin lỗi,? (?:tôi|mình)",
    re.IGNORECASE,
)


def _is_non_retryable(message: str) -> bool:
    msg = (message or "").lower()
    return any(marker in msg for marker in _NON_RETRYABLE_MARKERS)

TONE_STYLES = {
    "literary": "Văn học (mượt mà, uyển chuyển, giàu tính hình tượng và cảm xúc)",
    "detective": "Trinh thám / Kịch tính (ngắn gọn, hồi hộp, câu văn sắc sảo, tập trung vào chi tiết)",
    "modern": "Hiện đại (tự nhiên, gần gũi, đời thường, ngôn ngữ trẻ trung nếu phù hợp)",
    "classic": "Cổ điển (trang trọng, cổ kính, sử dụng từ Hán-Việt phù hợp với bối cảnh lịch sử hoặc giả tưởng kiếm hiệp)",
    "horror": (
        "Kinh dị / Giật gân, kiểu Stephen King, Jeremy Bates (u ám, ngột ngạt, căng thẳng tăng dần). "
        "Câu ngắn, dồn dập ở cảnh hành động và hoảng loạn; câu dài, chậm, ám ảnh khi tả không khí và nỗi sợ len lỏi. "
        "Tả máu me, xác chết, bạo lực và nỗi đau thể xác trần trụi, cụ thể, đúng mức độ nguyên tác, không giảm nhẹ. "
        "Giữ giọng độc thoại nội tâm hoảng loạn, những dòng suy nghĩ chen ngang (thường in nghiêng), câu bị cắt cụt, lặp từ có chủ đích. "
        "Dùng từ tượng thanh, tượng hình gợi cảm giác ghê rợn (rợn gáy, lạnh toát, nhầy nhụa, răng rắc, ken két). "
        "Lời thoại tự nhiên, đời thường, giữ nguyên tiếng lóng và chửi thề của nhân vật."
    ),
}

# Hướng dẫn dịch chửi thề / tục tĩu: áp dụng cho mọi phong cách và mọi provider (ví dụ theo từng ngôn ngữ nguồn)
PROFANITY_GUIDE = """Profanity and slurs: keep exactly the same intensity as the original. Never soften, euphemize or drop them (do NOT turn a crude curse into "làm ơn đi" or "trời ơi"). Use natural Vietnamese equivalents of the same strength, e.g.:
{examples}
Mild original = mild Vietnamese; crude original = crude Vietnamese. Write swear words in full, never masked with asterisks. Match each character's voice (a priest swears differently from a biker)."""

class TranslatorService:
    def __init__(self):
        self.api_key = settings.OPENROUTER_API_KEY
        self.model = settings.OPENROUTER_MODEL
        self._current_key_idx = 0
        
        self.client = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=self.api_key or "mock",
            default_headers={
                "HTTP-Referer": "https://github.com/google-gemini",
                "X-Title": "PDF Novel AI Translator"
            }
        )

    def _clean_and_parse_json(self, response_text: str) -> Dict[str, Any]:
        text = response_text.strip()
        if text.startswith("```json"):
            text = text[7:]
        elif text.startswith("```"):
            text = text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
        
        # Thử parse toàn bộ văn bản trước
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            logger.warning(f"Lỗi phân giải JSON trực tiếp (đang thử trích xuất thông minh): {e}")
            
            # Thử trích xuất bằng raw_decode bắt đầu từ dấu '{' đầu tiên
            start_idx = text.find('{')
            if start_idx != -1:
                try:
                    obj, _ = json.JSONDecoder().raw_decode(text[start_idx:])
                    return obj
                except json.JSONDecodeError:
                    pass
                    
            # Fallback cuối cùng dùng regex greedy
            match = re.search(r"\{.*\}", text, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
                except json.JSONDecodeError:
                    pass
                    
            logger.error(f"Thất bại hoàn toàn khi phân giải JSON. Nội dung thô: {response_text}")
            raise e

    @staticmethod
    def _resolve_openrouter_model(model: Optional[str]) -> str:
        """Model của OpenRouter có dạng 'hãng/model'; tên khác (model của cổng dịch khác) thì lấy từ .env."""
        return model if model and "/" in model else settings.OPENROUTER_MODEL

    @staticmethod
    def _resolve_gemini_model(model: Optional[str]) -> str:
        """Chỉ dùng model của job nếu là model Gemini API (không phải slug của agy như 'gemini-4-neon-medium')."""
        is_agy_slug = bool(model) and model.endswith(("-low", "-medium", "-high", "-xhigh"))
        if model and model.startswith("gemini-") and not is_agy_slug:
            return model
        return settings.GEMINI_MODEL

    def _call_gemini_api(self, system_prompt: str, user_content: str, json_mode: bool = False, model: Optional[str] = None) -> str:
        """
        Gọi trực tiếp Google Gemini API sử dụng cơ chế xoay vòng 5 API key.
        - Nếu lỗi 429: Chuyển ngay sang key kế tiếp.
        - Nếu lỗi khác: Thử lại tối đa 3 lần trên key hiện tại trước khi chuyển key.
        """
        import httpx
        keys = [k.strip() for k in settings.GEMINI_API_KEYS.split(",") if k.strip()]
        if not keys:
            raise ValueError("Không có GEMINI_API_KEYS nào được cấu hình trong file .env.")

        num_keys = len(keys)
        
        # Thử tối đa 3 keys khác nhau (mỗi key thử đúng 1 lần). Nếu lỗi, chuyển sang key tiếp theo ngay lập tức.
        max_attempts = min(num_keys, 3)
        for key_attempt in range(max_attempts):
            idx = (self._current_key_idx + key_attempt) % num_keys
            api_key = keys[idx]
            
            try:
                logger.info(f"Đang gọi Gemini API sử dụng Key số {idx+1}/{num_keys}...")
                
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{self._resolve_gemini_model(model)}:generateContent?key={api_key}"
                
                payload = {
                    "contents": [
                        {
                            "role": "user",
                            "parts": [{"text": user_content}]
                        }
                    ]
                }
                
                if system_prompt:
                    payload["systemInstruction"] = {
                        "parts": [{"text": system_prompt}]
                    }
                    
                generation_config = {}
                if json_mode:
                    generation_config["responseMimeType"] = "application/json"
                
                if generation_config:
                    payload["generationConfig"] = generation_config

                # Model lớn dịch một phần dài có thể mất vài phút
                with httpx.Client(timeout=300.0) as client:
                    response = client.post(url, json=payload)
                    response.raise_for_status()
                    
                    data = response.json()
                    candidates = data.get("candidates", [])
                    if not candidates:
                        raise ValueError(f"Không nhận được candidates từ Gemini API. Response: {data}")
                        
                    content_parts = candidates[0].get("content", {}).get("parts", [])
                    if not content_parts:
                        raise ValueError(f"Không nhận được parts text từ Gemini API. Response: {data}")
                        
                    self._current_key_idx = idx
                    return content_parts[0].get("text", "")
                    
            except httpx.HTTPStatusError as e:
                status_code = e.response.status_code
                response_text = e.response.text
                logger.warning(f"Key {idx+1} trả về lỗi HTTP {status_code}: {response_text}. Đang chuyển sang key tiếp theo ngay lập tức...")
            except Exception as e:
                logger.warning(f"Gặp lỗi kết nối/hệ thống với Key {idx+1}: {e}. Đang chuyển sang key tiếp theo ngay lập tức...")
                
        raise RuntimeError("TẤT CẢ các API Key Gemini được thử đều gặp lỗi và không thể hoàn thành yêu cầu.")

    def _call_openrouter_api(self, system_prompt: str, user_content: str, json_mode: bool = False, model: Optional[str] = None) -> str:
        """
        Gọi OpenRouter API sử dụng client cấu hình mặc định.
        """
        if not self.api_key or self.api_key == "your_openrouter_api_key_here":
            raise ValueError("Không cấu hình OpenRouter API Key hợp lệ.")
            
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_content})
        
        response_format = None
        if json_mode:
            response_format = {"type": "json_object"}
            
        response = self.client.chat.completions.create(
            model=self._resolve_openrouter_model(model),
            messages=messages,
            response_format=response_format,
            temperature=0.2 if json_mode else 0.3,
            extra_body={
                "provider": {
                    "allow_fallbacks": settings.OPENROUTER_ALLOW_FALLBACKS
                }
            }
        )
        return response.choices[0].message.content

    def _call_alibaba_api(self, system_prompt: str, user_content: str, model: str = "deepseek-v4-pro", json_mode: bool = False) -> str:
        """
        Gọi trực tiếp Alibaba Model Studio sử dụng OpenAI-compatible SDK client.
        """
        api_key = settings.ALIBABA_API_KEY
        base_url = settings.ALIBABA_BASE_URL
        if not api_key:
            raise ValueError("Không tìm thấy ALIBABA_API_KEY nào được cấu hình trong file .env.")

        # Sử dụng API tương thích OpenAI
        client = OpenAI(
            api_key=api_key,
            base_url=base_url
        )

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_content})

        response_format = None
        if json_mode:
            response_format = {"type": "json_object"}

        response = client.chat.completions.create(
            model=model or "deepseek-v4-pro",
            messages=messages,
            response_format=response_format,
            temperature=0.2 if json_mode else 0.3
        )
        return response.choices[0].message.content

    @staticmethod
    def _resolve_antigravity_model(model: Optional[str]) -> str:
        """
        Job lưu translator_model chung cho mọi provider (mặc định 'deepseek-v4-pro').
        Chỉ dùng model của job nếu nó là slug của agy (gemini-...), nếu không thì lấy từ .env.
        """
        if model and model.lower().startswith("gemini"):
            return model
        return settings.ANTIGRAVITY_MODEL

    def _call_antigravity_cli(self, system_prompt: str, user_content: str, model: Optional[str] = None, json_mode: bool = False,
                              web_search: bool = False, timeout: Optional[int] = None) -> str:
        """
        Gọi Antigravity CLI (`agy`) ở chế độ headless.
        Prompt được gửi qua stdin dạng stream-json (tránh giới hạn độ dài dòng lệnh của Windows),
        kết quả đọc từ event `result` trong NDJSON trả về ở stdout.
        Yêu cầu: đã cài `agy` và đăng nhập một lần bằng phiên `agy` tương tác.
        web_search: cho agent tìm trên web (chạy trong sandbox, vẫn không được đụng tới file hay lệnh).
        """
        cli = settings.ANTIGRAVITY_CLI_PATH
        exe = shutil.which(cli) or (cli if os.path.isfile(cli) else None)
        if not exe:
            raise RuntimeError(
                f"Không tìm thấy Antigravity CLI ('{cli}'). Hãy cài agy và/hoặc đặt ANTIGRAVITY_CLI_PATH trong file .env."
            )

        cmd = [exe, "--input-format", "stream-json", "--output-format", "stream-json"]
        model_slug = self._resolve_antigravity_model(model)
        if model_slug:
            cmd += ["--model", model_slug]
        if settings.ANTIGRAVITY_EFFORT:
            cmd += ["--effort", settings.ANTIGRAVITY_EFFORT]

        # agy không có cờ system prompt riêng: ghép hướng dẫn hệ thống vào đầu tin nhắn
        guard = (
            "IMPORTANT: This is a pure text task. Do NOT use any tools, do NOT read, create or edit files, "
            "do NOT run commands. Answer directly in your reply."
        )
        if web_search:
            cmd.append("--sandbox")
            guard = (
                "IMPORTANT: The only tool you may use is web search. Do NOT read, create or edit files, "
                "do NOT run commands. Give the result directly in your reply."
            )
        if json_mode:
            guard += " Reply with a single valid JSON object only, no markdown fences, no extra text."
        parts = [guard]
        if system_prompt:
            parts.append(system_prompt)
        parts.append(user_content)
        prompt = "\n\n".join(parts)

        stdin_payload = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"

        workdir = settings.ANTIGRAVITY_WORKDIR
        workdir.mkdir(parents=True, exist_ok=True)

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        logger.info(f"Đang gọi Antigravity CLI (model: {model_slug or 'mặc định'}, {len(prompt)} ký tự)...")
        try:
            proc = subprocess.run(
                cmd,
                input=stdin_payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout or settings.ANTIGRAVITY_TIMEOUT,
                cwd=str(workdir),
                creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Antigravity CLI quá thời gian chờ ({timeout or settings.ANTIGRAVITY_TIMEOUT}s).")

        result_event = None
        deltas: List[str] = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("event") == "result":
                result_event = event.get("result") or {}
            elif event.get("event") == "step_update":
                step = event.get("step_update") or {}
                if step.get("step_type") == "agent_response" and step.get("text_delta"):
                    deltas.append(step["text_delta"])

        stderr_tail = (proc.stderr or "").strip()[-1000:]
        if result_event is not None:
            status = result_event.get("status")
            if status != "SUCCESS":
                message = f"Antigravity CLI trả về status={status}: {result_event.get('error') or stderr_tail}"
                if _is_non_retryable(message) or _is_non_retryable(stderr_tail):
                    raise NonRetryableTranslationError(message)
                raise RuntimeError(message)
            response = result_event.get("response") or ""
            if response.strip():
                return response

        if proc.returncode != 0:
            message = f"Antigravity CLI lỗi (exit {proc.returncode}): {stderr_tail}"
            if _is_non_retryable(stderr_tail):
                raise NonRetryableTranslationError(message)
            raise RuntimeError(message)
        if deltas:
            return "".join(deltas)
        raise RuntimeError(f"Antigravity CLI không trả về nội dung. stderr: {stderr_tail}")

    @staticmethod
    def _resolve_claude_model(model: Optional[str]) -> str:
        """Chỉ dùng model của job nếu là alias/tên model Claude, nếu không thì lấy CLAUDE_MODEL trong .env."""
        if model and (model.lower() in ("sonnet", "opus", "haiku") or model.lower().startswith("claude")):
            return model
        return settings.CLAUDE_MODEL

    @staticmethod
    def _claude_cli_env() -> Dict[str, str]:
        """
        Nếu backend được chạy từ bên trong một phiên Claude Code (vd. ứng dụng Claude desktop),
        các biến CLAUDE_* / ANTHROPIC_BASE_URL của phiên đó sẽ làm `claude` bỏ qua đăng nhập của người dùng.
        Bỏ các biến đó để CLI dùng tài khoản đã đăng nhập bằng `claude auth login`.
        """
        env = dict(os.environ)
        if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT"):
            for key in list(env):
                if (key.startswith("CLAUDE") and key != "CLAUDE_CONFIG_DIR") or key == "ANTHROPIC_BASE_URL":
                    env.pop(key, None)
        return env

    def _call_claude_cli(self, system_prompt: str, user_content: str, model: Optional[str] = None, json_mode: bool = False,
                         web_search: bool = False, timeout: Optional[int] = None) -> str:
        """
        Gọi Claude Code CLI (`claude -p`) ở chế độ headless, dùng tài khoản đã đăng nhập.
        - Tắt toàn bộ công cụ (--tools ""), trừ tìm trên web khi web_search=True, bỏ qua CLAUDE.md/plugin/hook (--safe-mode).
        - System prompt đi qua file tạm, nội dung chunk đi qua stdin (không bị giới hạn độ dài dòng lệnh).
        Raise TranslationRefusedError nếu Claude từ chối (stop_reason = refusal).
        """
        cli = settings.CLAUDE_CLI_PATH
        exe = shutil.which(cli) or (cli if os.path.isfile(cli) else None)
        if not exe:
            raise NonRetryableTranslationError(
                f"Không tìm thấy Claude CLI ('{cli}'). Hãy cài Claude Code và/hoặc đặt CLAUDE_CLI_PATH trong file .env."
            )

        model_name = self._resolve_claude_model(model)
        workdir = settings.CLAUDE_WORKDIR
        workdir.mkdir(parents=True, exist_ok=True)

        if json_mode:
            system_prompt = (system_prompt + "\n\n" if system_prompt else "") + \
                "Reply with a single valid JSON object only, no markdown fences, no extra text."

        prompt_file = None
        cmd = [exe, "-p", "--model", model_name, "--tools", "WebSearch" if web_search else "", "--safe-mode",
               "--no-session-persistence", "--output-format", "json"]
        if web_search:
            cmd += ["--allowedTools", "WebSearch"]
        if system_prompt:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", dir=str(workdir), delete=False) as f:
                f.write(system_prompt)
                prompt_file = f.name
            cmd += ["--system-prompt-file", prompt_file]

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        logger.info(f"Đang gọi Claude CLI (model: {model_name}, {len(user_content)} ký tự)...")
        try:
            proc = subprocess.run(
                cmd,
                input=user_content,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout or settings.CLAUDE_TIMEOUT,
                cwd=str(workdir),
                env=self._claude_cli_env(),
                creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Claude CLI quá thời gian chờ ({timeout or settings.CLAUDE_TIMEOUT}s).")
        finally:
            if prompt_file:
                try:
                    os.remove(prompt_file)
                except OSError:
                    pass

        stderr_tail = (proc.stderr or "").strip()[-1000:]
        data = None
        for line in reversed((proc.stdout or "").strip().splitlines()):
            try:
                data = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
        if data is None:
            message = f"Claude CLI không trả về JSON (exit {proc.returncode}): {stderr_tail or proc.stdout[-500:]}"
            if _is_non_retryable(message):
                raise NonRetryableTranslationError(message)
            raise RuntimeError(message)

        result_text = data.get("result") or ""
        if data.get("stop_reason") == "refusal":
            raise TranslationRefusedError(f"Claude từ chối dịch: {result_text[:300]}")
        if data.get("is_error"):
            message = f"Claude CLI lỗi: {result_text or stderr_tail}"
            if _is_non_retryable(message):
                raise NonRetryableTranslationError(message)
            raise RuntimeError(message)
        if not result_text.strip():
            raise RuntimeError(f"Claude CLI không trả về nội dung. stderr: {stderr_tail}")
        return result_text

    @staticmethod
    def _parse_translation_output(content: str, source_text: str) -> Tuple[str, str]:
        """
        Tách bản dịch và tóm tắt từ phản hồi có thẻ [START_TRANSLATION]/[START_SUMMARY].
        Raise TranslationRefusedError khi phản hồi không giống một bản dịch (lời từ chối, quá ngắn so với bản gốc),
        để không lưu lời từ chối thành bản dịch.
        """
        translated_text = ""
        summary_updates = ""

        translation_match = re.search(r'\[START_TRANSLATION\](.*?)\[END_TRANSLATION\]', content, re.DOTALL | re.IGNORECASE)
        summary_match = re.search(r'\[START_SUMMARY\](.*?)\[END_SUMMARY\]', content, re.DOTALL | re.IGNORECASE)

        if translation_match:
            translated_text = translation_match.group(1).strip()
        else:
            idx = content.find("[START_TRANSLATION]")
            if idx != -1:
                end_idx = content.find("[START_SUMMARY]")
                if end_idx != -1:
                    translated_text = content[idx + len("[START_TRANSLATION]"):end_idx].strip()
                else:
                    translated_text = content[idx + len("[START_TRANSLATION]"):].strip()

        if summary_match:
            summary_updates = summary_match.group(1).strip()
        else:
            idx = content.find("[START_SUMMARY]")
            if idx != -1:
                end_idx = content.find("[END_SUMMARY]")
                if end_idx != -1:
                    summary_updates = content[idx + len("[START_SUMMARY]"):end_idx].strip()
                else:
                    summary_updates = content[idx + len("[START_SUMMARY]"):].strip()

        # Độ dài bản gốc (bỏ marker trang) để so: bản dịch tiếng Việt thường không ngắn hơn bản gốc nhiều
        source_body = re.sub(r"--- PAGE \d+ ---", "", source_text or "").strip()
        # Mỗi chữ Hán/Kana dịch ra khoảng 3 ký tự tiếng Việt: tính gấp đôi để vẫn phát hiện được bản dịch bị cắt
        source_len = len(source_body) + count_cjk(source_body)
        min_len = 0.35 * source_len if source_len > 300 else 0

        if not translated_text and not summary_updates:
            # AI không dùng thẻ ranh giới: chỉ chấp nhận khi trông giống một bản dịch thật
            raw = content.strip()
            looks_refused = bool(_REFUSAL_PATTERNS.search(raw[:400])) and len(raw) < 0.6 * max(source_len, 1)
            if looks_refused or len(raw) < min_len:
                raise TranslationRefusedError(f"Phản hồi không phải bản dịch (có thể là lời từ chối): {raw[:300]}")
            logger.warning("Không tìm thấy thẻ định dạng ranh giới trong phản hồi của AI. Coi toàn bộ là bản dịch.")
            translated_text = raw
        elif len(translated_text) < min_len:
            raise TranslationRefusedError(
                f"Bản dịch quá ngắn so với bản gốc ({len(translated_text)}/{source_len} ký tự), có thể bị từ chối hoặc cắt bớt: "
                f"{(translated_text or content)[:300]}"
            )

        # Model bỏ marker của vài trang: chấp nhận nếu nội dung vẫn đủ (thường là gộp trang), coi là dịch thiếu nếu ngắn hẳn
        page_re = re.compile(r"(?i)-+\s*(?:page|trang)\s*(\d+)\s*-+")
        source_pages = page_re.split(source_text or "")
        pages_with_text = {source_pages[i] for i in range(1, len(source_pages), 2) if source_pages[i + 1].strip()}
        missing_pages = sorted(pages_with_text - set(page_re.findall(translated_text)), key=int)
        if missing_pages:
            translated_len = len(page_re.sub("", translated_text).strip())
            if source_len > 300 and translated_len < 0.7 * source_len:
                raise TranslationRefusedError(
                    f"Bản dịch thiếu trang {', '.join(missing_pages)} ({translated_len}/{source_len} ký tự), có thể bị bỏ sót nội dung."
                )
            logger.warning(f"Bản dịch thiếu marker trang {', '.join(missing_pages)} nhưng đủ nội dung (có thể đã gộp trang).")

        return translated_text, summary_updates

    def scan_glossary_suggestions(self, text: str, provider: str = "openrouter", model: str = "deepseek-v4-pro", source_language: str = DEFAULT_LANGUAGE) -> List[Dict[str, str]]:
        """
        Quét văn bản để tự động gợi ý nhân vật và thuật ngữ bản dịch.
        """
        language = LANGUAGES[normalize_language(source_language)]["name"]
        prompt = f"""You are a professional literary translator and editor.
Analyze the following introductory text from a novel written in {language}. Extract key character names, unique terminology, place names, or specialized vocabulary, and suggest their optimal Vietnamese translations or representation, keeping in mind the literary tone.
Output your response as a valid JSON object matching the following structure:
{{
  "glossary": [
    {{
      "term_en": "Character name or term exactly as written in the {language} text",
      "term_vi": "Suggested Vietnamese translation (e.g. John or hắn/chàng nếu dịch ngữ cảnh, hoặc giữ nguyên tên riêng)",
      "description": "Mô tả ngắn bằng tiếng Việt: đây là ai/cái gì, và lưu ý khi dịch"
    }}
  ]
}}
Write every "description" in Vietnamese.

Introductory Text:
{text}
"""

        if provider == "google":
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    logger.info(f"Đang quét Glossary từ Google Gemini (Lượt thử {attempt+1}/{max_retries})...")
                    content = self._call_gemini_api(
                        system_prompt="",
                        user_content=prompt,
                        json_mode=True,
                        model=model
                    )
                    parsed = self._clean_and_parse_json(content)
                    return parsed.get("glossary", [])
                except Exception as e:
                    logger.warning(f"Lỗi khi quét/phân tích Glossary từ Google Gemini API ở lượt thử {attempt+1}: {e}")
                    if attempt == max_retries - 1:
                        logger.warning("Tất cả các Gemini keys quét Glossary đều thất bại. Thử quét bằng OpenRouter làm dự phòng cuối cùng...")
                        try:
                            content = self._call_openrouter_api(
                                system_prompt="",
                                user_content=prompt,
                                json_mode=True
                            )
                            parsed = self._clean_and_parse_json(content)
                            return parsed.get("glossary", [])
                        except Exception as openrouter_err:
                            logger.error(f"Lỗi quét bằng OpenRouter dự phòng: {openrouter_err}")
                            raise e

        if provider == "alibaba":
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    logger.info(f"Đang quét Glossary từ Alibaba Cloud ({model}) (Lượt thử {attempt+1}/{max_retries})...")
                    content = self._call_alibaba_api(
                        system_prompt="",
                        user_content=prompt,
                        model=model,
                        json_mode=True
                    )
                    parsed = self._clean_and_parse_json(content)
                    return parsed.get("glossary", [])
                except Exception as e:
                    logger.warning(f"Lỗi khi quét/phân tích Glossary từ Alibaba Cloud API ở lượt thử {attempt+1}: {e}")
                    logger.warning("Bộ lọc an toàn Alibaba kích hoạt hoặc lỗi API. Tự động chuyển hướng sang quét bằng Google Gemini dự phòng...")
                    try:
                        content = self._call_gemini_api(
                            system_prompt="",
                            user_content=prompt,
                            json_mode=True
                        )
                        parsed = self._clean_and_parse_json(content)
                        return parsed.get("glossary", [])
                    except Exception as gemini_err:
                        logger.warning(f"Lỗi khi quét dự phòng bằng Google Gemini: {gemini_err}. Thử quét bằng OpenRouter dự phòng cuối cùng...")
                        try:
                            content = self._call_openrouter_api(
                                system_prompt="",
                                user_content=prompt,
                                json_mode=True
                            )
                            parsed = self._clean_and_parse_json(content)
                            return parsed.get("glossary", [])
                        except Exception as openrouter_err:
                            logger.error(f"Lỗi quét bằng OpenRouter dự phòng cuối cùng: {openrouter_err}")
                            if attempt == max_retries - 1:
                                raise e

        if provider == "antigravity":
            max_retries = 2
            for attempt in range(max_retries):
                try:
                    logger.info(f"Đang quét Glossary bằng Antigravity CLI (Lượt thử {attempt+1}/{max_retries})...")
                    content = self._call_antigravity_cli(
                        system_prompt="",
                        user_content=prompt,
                        model=model,
                        json_mode=True
                    )
                    parsed = self._clean_and_parse_json(content)
                    return parsed.get("glossary", [])
                except Exception as e:
                    logger.warning(f"Lỗi khi quét Glossary bằng Antigravity CLI ở lượt thử {attempt+1}: {e}")
                    if attempt == max_retries - 1 or isinstance(e, NonRetryableTranslationError):
                        raise e

        if provider == "claude":
            try:
                logger.info("Đang quét Glossary bằng Claude CLI...")
                content = self._call_claude_cli(
                    system_prompt="",
                    user_content=prompt,
                    model=model,
                    json_mode=True
                )
                parsed = self._clean_and_parse_json(content)
                return parsed.get("glossary", [])
            except Exception as e:
                if isinstance(e, NonRetryableTranslationError) or not settings.CLAUDE_REFUSAL_FALLBACK:
                    raise e
                logger.warning(f"Claude CLI không quét được Glossary ({e}). Chuyển sang Antigravity CLI...")
                content = self._call_antigravity_cli(
                    system_prompt="",
                    user_content=prompt,
                    json_mode=True
                )
                parsed = self._clean_and_parse_json(content)
                return parsed.get("glossary", [])

        if not self.api_key or self.api_key == "your_openrouter_api_key_here":
            return [
                {"term_en": "Example Character", "term_vi": "Nhân vật mẫu", "description": "Tên nhân vật gợi ý từ chế độ chạy thử."}
            ]

        max_retries = 3
        for attempt in range(max_retries):
            try:
                logger.info(f"Đang quét Glossary từ OpenRouter (Lượt thử {attempt+1}/{max_retries})...")
                response = self.client.chat.completions.create(
                    model=self._resolve_openrouter_model(model),
                    messages=[{"role": "user", "content": prompt}],
                    response_format={"type": "json_object"},
                    temperature=0.2,
                    extra_body={
                        "provider": {
                            "allow_fallbacks": settings.OPENROUTER_ALLOW_FALLBACKS
                        }
                    }
                )
                content = response.choices[0].message.content
                parsed = self._clean_and_parse_json(content)
                return parsed.get("glossary", [])
            except Exception as e:
                logger.warning(f"Lỗi khi quét/phân tích Glossary từ OpenRouter ở lượt thử {attempt+1}: {e}")
                if attempt == max_retries - 1:
                    logger.error(f"Đã thử quét {max_retries} lần từ OpenRouter nhưng đều thất bại: {e}")
                    raise e


    def translate_chunk(
        self,
        text: str,
        running_summary: str,
        glossary_list: List[Dict[str, Any]],
        tone_style: str,
        custom_instructions: str,
        translator_provider: str = "openrouter",
        translator_model: str = "deepseek-v4-pro",
        source_language: str = DEFAULT_LANGUAGE
    ) -> Tuple[str, str]:
        """
        Dịch một chunk text bằng cách gọi API OpenRouter hoặc Google Gemini.
        """
        no_openrouter_key = not self.api_key or self.api_key == "your_openrouter_api_key_here"
        if no_openrouter_key and translator_provider not in ("antigravity", "claude"):
            pages = re.findall(r"--- PAGE (\d+) ---", text)
            page_info = f"Pages: {', '.join(pages)}" if pages else "chunk"
            mock_translation = f"--- BẢN DỊCH DEMO ({page_info}) ---\nĐây là bản dịch mẫu vì chưa có API Key OpenRouter. Văn bản gốc bắt đầu bằng: '{text[:100]}...'"
            return mock_translation, f"Tóm tắt cập nhật cho trang {', '.join(pages) if pages else ''}."

        glossary_str = ""
        if glossary_list:
            glossary_str = "\n".join([
                f"- '{g['term_en']}' dịch là '{g['term_vi']}' ({g.get('description', '')})"
                for g in glossary_list
            ])
        else:
            glossary_str = "Không có thiết lập cụ thể. Hãy tự nhận diện xưng hô phù hợp."

        style_desc = TONE_STYLES.get(tone_style, tone_style)
        lang = LANGUAGES[normalize_language(source_language)]
        profanity_guide = PROFANITY_GUIDE.format(examples=lang["profanity"])

        # Văn bản từ EPUB có sẵn dấu tiêu đề và chữ nghiêng/đậm: yêu cầu giữ nguyên để dựng lại đúng cấu trúc sách
        markup_note = ""
        if re.search(r"(?m)^#{2,3} |\*\S", text):
            markup_note = (
                "\nThe text uses light markup that MUST be kept: a line starting with '## ' or '### ' is a heading "
                "(translate it and keep the prefix, on its own line); *italic* and **bold** go around the matching Vietnamese words; "
                "'* * *' is a scene break. Every line is one complete paragraph: keep one output line per input line."
            )

        system_prompt = f"""You are a master translator specializing in translating novels from {lang["name"]} to Vietnamese.
Your translations must be smooth, natural, and respect Vietnamese grammar and idiom while keeping the original author's voice and formatting.
Avoid rigid word-for-word translation: translate directly from {lang["name"]} into idiomatic Vietnamese.
{lang["guide"]}
The source is a published work of fiction (it may be horror or thriller with violence, gore, profanity or other mature themes). Translate it faithfully and completely: do not censor, soften, summarize, skip passages or add commentary.
{profanity_guide}

Follow these guidelines strictly:
1. Target Tone/Style: {style_desc}
2. Glossary & Name Translations (You MUST use these translations):
{glossary_str}
3. Custom Instructions (if any):
{custom_instructions or "None"}
4. Novel Plot Summary So Far (use this to ensure plot continuity and logical pronoun evolution):
{running_summary or "Bắt đầu tiểu thuyết."}

Output format: You MUST respond in plain text using the following exact structure with the tag markers. Do NOT wrap in JSON. Your output must strictly look like this:

[START_TRANSLATION]
(The complete translated text of the input chunk in Vietnamese, keeping all page header markers like '--- PAGE X ---' and paragraphs exactly where they are){markup_note}
[END_TRANSLATION]

[START_SUMMARY]
(A concise list of new plot points, character interactions, or details introduced in this chunk, limited to 100-150 words in Vietnamese)
[END_SUMMARY]
"""

        user_content = f"Translate this text chunk using the system instructions:\n\n{text}"

        try:
            if translator_provider == "google":
                try:
                    content = self._call_gemini_api(
                        system_prompt=system_prompt,
                        user_content=user_content,
                        model=translator_model,
                        json_mode=False
                    )
                except Exception as e:
                    logger.warning(f"Tất cả các Gemini keys đều thất bại: {e}. Tự động chuyển hướng sang OpenRouter làm dự phòng cuối cùng...")
                    content = self._call_openrouter_api(
                        system_prompt=system_prompt,
                        user_content=user_content
                    )
            elif translator_provider == "alibaba":
                try:
                    content = self._call_alibaba_api(
                        system_prompt=system_prompt,
                        user_content=user_content,
                        model=translator_model,
                        json_mode=False
                    )
                except Exception as e:
                    logger.warning(f"Alibaba API gặp lỗi hoặc kích hoạt bộ lọc nội dung (400): {e}. Tự động sử dụng Google Gemini làm dự phòng...")
                    try:
                        content = self._call_gemini_api(
                            system_prompt=system_prompt,
                            user_content=user_content,
                            json_mode=False
                        )
                    except Exception as gemini_err:
                        logger.warning(f"Tất cả các Gemini keys dự phòng cũng thất bại: {gemini_err}. Tự động chuyển hướng sang OpenRouter làm dự phòng cuối cùng...")
                        content = self._call_openrouter_api(
                            system_prompt=system_prompt,
                            user_content=user_content
                        )
            elif translator_provider == "antigravity":
                # Không tự chuyển sang provider khác: lỗi sẽ được translation_manager thử lại
                content = self._call_antigravity_cli(
                    system_prompt=system_prompt,
                    user_content=user_content,
                    model=translator_model,
                    json_mode=False
                )
            elif translator_provider == "claude":
                # Claude từ chối (hoặc trả về thứ không phải bản dịch) -> dịch lại đúng chunk này bằng Antigravity CLI
                try:
                    content = self._call_claude_cli(
                        system_prompt=system_prompt,
                        user_content=user_content,
                        model=translator_model,
                        json_mode=False
                    )
                    return self._parse_translation_output(content, text)
                except TranslationRefusedError as refusal:
                    if not settings.CLAUDE_REFUSAL_FALLBACK:
                        raise
                    logger.warning(f"Claude từ chối dịch chunk này ({refusal}). Chuyển sang Antigravity CLI...")
                    content = self._call_antigravity_cli(
                        system_prompt=system_prompt,
                        user_content=user_content,
                        json_mode=False
                    )
            else:
                content = self._call_openrouter_api(
                    system_prompt=system_prompt,
                    user_content=user_content,
                    model=translator_model
                )

            # Parse text bằng tag ranh giới; raise TranslationRefusedError nếu phản hồi không phải bản dịch
            return self._parse_translation_output(content, text)

        except Exception as e:
            logger.error(f"Lỗi khi thực hiện dịch thuật: {e}")
            raise e
