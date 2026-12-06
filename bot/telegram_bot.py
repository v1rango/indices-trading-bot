import logging
import re
from typing import Any, Dict, List, Optional, Union

import requests

logger = logging.getLogger(__name__)

_TOKEN_URL_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
_MONGO_URI_RE = re.compile(r"mongodb(?:\+srv)?://[^@\s]+@")


def redact_secrets(text: Any, token: str = "") -> str:
    s = str(text)
    if token:
        s = s.replace(token, "[REDACTED_TOKEN]")
    s = _TOKEN_URL_RE.sub("bot[REDACTED_TOKEN]", s)
    return _MONGO_URI_RE.sub("mongodb+srv://[REDACTED_CREDENTIALS]@", s)


class TokenRedactingFilter(logging.Filter):
    def __init__(self, token: str = ""):
        super().__init__()
        self.token = token

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        cleaned = redact_secrets(rendered, self.token)
        if cleaned != rendered:
            record.msg = cleaned
            record.args = ()
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            if hasattr(exc, "args") and exc.args:
                exc.args = tuple(redact_secrets(a, self.token) for a in exc.args)
        return True


class TelegramBot:
    def __init__(self, token: str, chat_ids: Union[str, List[str]]):
        self.token = (token or "").strip()
        if not self.token:
            raise ValueError("TELEGRAM_BOT_TOKEN is missing.")
        if isinstance(chat_ids, str):
            self.chat_ids = [c.strip() for c in chat_ids.split(",") if c.strip()]
        else:
            self.chat_ids = [str(c).strip() for c in chat_ids if str(c).strip()]
        self.base_url = f"https://api.telegram.org/bot{self.token}"

    def get_main_keyboard(self) -> Dict[str, Any]:
        return {
            "keyboard": [
                [{"text": "🔍 اسکن NAS100"}, {"text": "🔍 اسکن US30"}],
                [{"text": "🔍 اسکن BTCUSD"}, {"text": "📊 خلاصه وضعیت بازار"}],
                [{"text": "📈 گزارش هفتگی"}, {"text": "ℹ️ راهنما"}],
            ],
            "resize_keyboard": True,
            "persistent": True,
        }

    def get_scan_inline_keyboard(self, symbol: str = "ALL") -> Dict[str, Any]:
        return {
            "inline_keyboard": [
                [{"text": f"🔄 اسکن مجدد {symbol}", "callback_data": f"scan:{symbol}"}]
            ]
        }

    def _send_to_chat(
        self,
        chat_id: str,
        text: str,
        parse_mode: Optional[str],
        reply_markup: Dict[str, Any],
    ) -> bool:
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": True,
            "reply_markup": reply_markup,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode

        try:
            resp = requests.post(f"{self.base_url}/sendMessage", json=payload, timeout=15)
            if resp.status_code == 200:
                return True
            err_body = redact_secrets(resp.text, self.token)
            logger.warning(f"Telegram send to {chat_id} failed ({resp.status_code}): {err_body}")
            if parse_mode is not None and resp.status_code == 400 and "parse entities" in err_body.lower():
                payload.pop("parse_mode", None)
                payload["text"] = text.replace("*", "").replace("`", "").replace("_", "")
                resp2 = requests.post(f"{self.base_url}/sendMessage", json=payload, timeout=15)
                if resp2.status_code == 200:
                    return True
            return False
        except Exception as e:
            logger.error(f"Telegram request error for {chat_id}: {redact_secrets(e, self.token)}")
            return False

    def send_message(
        self,
        text: str,
        parse_mode: Optional[str] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
        chat_id: Optional[str] = None,
    ) -> bool:
        markup = reply_markup or self.get_main_keyboard()
        targets = [str(chat_id)] if chat_id else self.chat_ids
        results = [self._send_to_chat(cid, text, parse_mode, markup) for cid in targets]
        return any(results)

    def test_connection(self) -> bool:
        try:
            r = requests.get(f"{self.base_url}/getMe", timeout=10)
            if r.status_code == 200 and r.json().get("ok"):
                logger.info(f"Connected to Telegram bot @{r.json()['result']['username']}")
                return True
        except Exception as e:
            logger.error(f"Telegram connection error: {redact_secrets(e, self.token)}")
        return False
