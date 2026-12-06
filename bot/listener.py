"""
Telegram Updates Listener for indices_bot.
"""
import logging
import threading
import time
from typing import Callable, List, Optional, Union

import requests

from bot.telegram_bot import redact_secrets

logger = logging.getLogger("listener")


def start_listener(
    token: str,
    chat_ids: Union[str, List[str]],
    on_scan_request: Callable,
    on_summary_request: Callable,
    on_weekly_report: Optional[Callable] = None,
):
    allowed_ids = (
        {c.strip() for c in chat_ids.split(",") if c.strip()}
        if isinstance(chat_ids, str)
        else {str(c).strip() for c in chat_ids if str(c).strip()}
    )
    base_url = f"https://api.telegram.org/bot{token}"
    offset = None

    while True:
        try:
            params = {"timeout": 20}
            if offset is not None:
                params["offset"] = offset
            resp = requests.get(f"{base_url}/getUpdates", params=params, timeout=25)
            if resp.status_code != 200:
                time.sleep(3)
                continue
            data = resp.json()
            if not data.get("ok"):
                time.sleep(2)
                continue

            for update in data.get("result", []):
                offset = update["update_id"] + 1
                if "callback_query" in update:
                    cb = update["callback_query"]
                    sender_id = str(cb.get("message", {}).get("chat", {}).get("id", ""))
                    if sender_id not in allowed_ids:
                        continue
                    try:
                        requests.post(
                            f"{base_url}/answerCallbackQuery",
                            json={"callback_query_id": cb.get("id"), "text": "در حال اسکن بازار..."},
                            timeout=10,
                        )
                    except Exception:
                        pass
                    dval = cb.get("data", "")
                    sym = dval.split(":", 1)[1] if ":" in dval else "ALL"
                    threading.Thread(
                        target=on_scan_request,
                        kwargs={"symbol": sym, "is_manual": True, "target_chat_id": sender_id},
                        daemon=True,
                    ).start()
                elif "message" in update:
                    msg = update["message"]
                    sender_id = str(msg.get("chat", {}).get("id"))
                    text = msg.get("text", "").strip()
                    if sender_id not in allowed_ids:
                        continue

                    if text in ("🔍 اسکن NAS100", "/nas100"):
                        threading.Thread(
                            target=on_scan_request,
                            kwargs={"symbol": "NAS100", "is_manual": True, "target_chat_id": sender_id},
                            daemon=True,
                        ).start()
                    elif text in ("🔍 اسکن US30", "/us30"):
                        threading.Thread(
                            target=on_scan_request,
                            kwargs={"symbol": "US30", "is_manual": True, "target_chat_id": sender_id},
                            daemon=True,
                        ).start()
                    elif text in ("🔍 اسکن BTCUSD", "/btc", "/btcusd"):
                        threading.Thread(
                            target=on_scan_request,
                            kwargs={"symbol": "BTCUSD", "is_manual": True, "target_chat_id": sender_id},
                            daemon=True,
                        ).start()
                    elif text in ("/scan", "اسکن"):
                        threading.Thread(
                            target=on_scan_request,
                            kwargs={"symbol": "ALL", "is_manual": True, "target_chat_id": sender_id},
                            daemon=True,
                        ).start()
                    elif text in ("📊 خلاصه وضعیت بازار", "/summary"):
                        threading.Thread(
                            target=on_summary_request,
                            kwargs={"target_chat_id": sender_id},
                            daemon=True,
                        ).start()
                    elif text in ("📈 گزارش هفتگی", "/report", "/weekly") and on_weekly_report:
                        threading.Thread(
                            target=on_weekly_report,
                            kwargs={"target_chat_id": sender_id},
                            daemon=True,
                        ).start()
                    elif text in ("/start", "ℹ️ راهنما", "/help"):
                        welcome = (
                            "👋 ربات سیگنال شاخص‌های آمریکا + بیت‌کوین\n"
                            "━━━━━━━━━━━━━━\n"
                            "رصد خودکار هر ۵ دقیقه انجام می‌شود.\n\n"
                            "• 🔍 اسکن NAS100 — وضعیت و سیگنال نزدک\n"
                            "• 🔍 اسکن US30 — وضعیت و سیگنال داوجونز\n"
                            "• 🔍 اسکن BTCUSD — استراتژی 1H جذب نقدینگی بیت‌کوین\n"
                            "• 📊 خلاصه وضعیت بازار — قیمت‌ها و اخبار مهم USD\n"
                            "• 📈 گزارش هفتگی — خلاصه عملکرد و R"
                        )
                        requests.post(
                            f"{base_url}/sendMessage",
                            json={"chat_id": sender_id, "text": welcome},
                            timeout=10,
                        )
        except Exception as e:
            logger.warning(f"Listener error: {redact_secrets(e, token)}")
            time.sleep(3)
