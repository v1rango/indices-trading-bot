"""
US Indices Bot (NAS100 & US30) — Continuous Interactive Runner.
"""
import logging
import sys
import threading

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    handlers=[
        logging.FileHandler("bot.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("main")

from bot.formatter import format_market_summary, format_sleep_message, format_startup, format_weekly_report
from bot.listener import start_listener
from bot.telegram_bot import TelegramBot, TokenRedactingFilter, redact_secrets
from config import (
    ENABLE_BTC_SIGNALS,
    ENABLE_NAS100_SIGNALS,
    ENABLE_US30_SIGNALS,
    META_STATE_FILE,
    TELEGRAM_BOT_TOKEN,
    validate_telegram_config,
)
from data.btc import get_btc_price
from data.indices import get_index_price
from data.news import fetch_usd_calendar
from data.tracker import compute_daily_summary_bundle, compute_weekly_summary_bundle, get_ny_session_window_utc, load_history
from scan_once import send_sleep_if_needed, send_weekly_report_if_needed
from scheduler.runner import setup_scheduler
from strategies.scan_runner import run_btc_scan, run_index_scan
from strategies.state import load_state

bot: TelegramBot | None = None


def scan_market(symbol: str = "ALL", is_manual: bool = False, target_chat_id: str | None = None) -> None:
    try:
        assert bot is not None
        targets = []
        if symbol in ("ALL", "NAS100") and ENABLE_NAS100_SIGNALS:
            targets.append("NAS100")
        if symbol in ("ALL", "US30") and ENABLE_US30_SIGNALS:
            targets.append("US30")
        for sym in targets:
            run_index_scan(sym, bot, is_manual=is_manual, target_chat_id=target_chat_id)
        if symbol in ("ALL", "BTCUSD") and ENABLE_BTC_SIGNALS:
            run_btc_scan(bot, is_manual=is_manual, target_chat_id=target_chat_id)
    except Exception as exc:
        safe_err = redact_secrets(exc, TELEGRAM_BOT_TOKEN)
        logger.error(f"Scan error: {safe_err}", exc_info=True)
        if is_manual and bot is not None:
            bot.send_message(f"⚠️ خطا در اسکن شاخص‌ها:\n{safe_err[:200]}", chat_id=target_chat_id)


def market_summary(target_chat_id: str | None = None) -> None:
    try:
        assert bot is not None
        prices = {}
        active_idx = []
        if ENABLE_NAS100_SIGNALS:
            active_idx.append("NAS100")
        if ENABLE_US30_SIGNALS:
            active_idx.append("US30")
        for sym in active_idx:
            try:
                prices[sym] = get_index_price(sym)
            except Exception:
                pass
        if ENABLE_BTC_SIGNALS:
            try:
                prices["BTCUSD"] = get_btc_price()
            except Exception:
                pass
        news = fetch_usd_calendar(load_history().get("news"))
        bot.send_message(format_market_summary(prices, news), chat_id=target_chat_id)
    except Exception as exc:
        logger.error(f"Summary error: {redact_secrets(exc, TELEGRAM_BOT_TOKEN)}", exc_info=True)


def send_sleep() -> None:
    assert bot is not None
    send_sleep_if_needed(bot)


def send_weekly(target_chat_id: str | None = None) -> None:
    assert bot is not None
    if target_chat_id:
        signals = load_history().get("signals", [])
        bundle = compute_weekly_summary_bundle(signals)
        bot.send_message(format_weekly_report(bundle), chat_id=target_chat_id)
    else:
        send_weekly_report_if_needed(bot)


def main() -> None:
    global bot
    token, chat_ids = validate_telegram_config()
    token_filter = TokenRedactingFilter(token)
    for h in logging.getLogger().handlers:
        h.addFilter(token_filter)

    bot = TelegramBot(token, chat_ids)
    if not bot.test_connection():
        logger.critical("Telegram connection failed.")
        sys.exit(1)

    bot.send_message(format_startup(), reply_markup=bot.get_main_keyboard())

    listener_thread = threading.Thread(
        target=start_listener,
        args=(token, chat_ids, scan_market, market_summary, send_weekly),
        daemon=True,
    )
    listener_thread.start()

    scheduler = setup_scheduler(lambda: scan_market("ALL", is_manual=False), send_sleep, send_weekly)
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        scheduler.shutdown(wait=False)


if __name__ == "__main__":
    main()
