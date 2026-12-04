"""
Scan pipeline for NAS100 & US30.
"""
from datetime import datetime, timezone
import logging
import threading
from typing import Optional

from bot.formatter import format_lifecycle_event, format_manual_status, format_signal
from bot.telegram_bot import TelegramBot
from config import (
    ENABLE_NAS100_SIGNALS,
    ENABLE_US30_SIGNALS,
    INDICES_DECIMALS,
    INDICES_NEWS_AFTER_MIN,
    INDICES_NEWS_BEFORE_MIN,
    NAS100_MAX_SPREAD_PTS,
    NAS100_STATE_FILE,
    US30_MAX_SPREAD_PTS,
    US30_STATE_FILE,
)
from data.indices import get_index_candles, get_index_price
from data.news import fetch_usd_calendar
from data.tracker import load_history, record_and_evaluate
from strategies.indicators import calculate_indicators
from strategies.indices_engine import (
    can_send_index_signal,
    get_index_htf_bias,
    normalize_index_symbol,
    record_index_signal,
    scan_index_engines,
)
from strategies.risk_guard import assess_index_risk
from strategies.state import load_state, save_state

logger = logging.getLogger("scanner")
_STATE_LOCK = threading.Lock()


def run_index_scan(
    symbol: str,
    bot: TelegramBot,
    is_manual: bool = False,
    target_chat_id: Optional[str] = None,
    state: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> None:
    key = normalize_index_symbol(symbol)
    if key == "NAS100":
        enabled = ENABLE_NAS100_SIGNALS
        max_spread = NAS100_MAX_SPREAD_PTS
        default_state_file = NAS100_STATE_FILE
    else:
        enabled = ENABLE_US30_SIGNALS
        max_spread = US30_MAX_SPREAD_PTS
        default_state_file = US30_STATE_FILE

    df4h = calculate_indicators(get_index_candles(key, "4h", 350))
    df1h = calculate_indicators(get_index_candles(key, "1h", 350))
    df30m = calculate_indicators(get_index_candles(key, "30m", 350))
    df15m = calculate_indicators(get_index_candles(key, "15m", 350))
    df5m = calculate_indicators(get_index_candles(key, "5m", 400))
    price = get_index_price(key)

    _, htf_text = get_index_htf_bias(df1h, symbol_label=key)

    now_utc = (
        now.astimezone(timezone.utc)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=timezone.utc) if now is not None else None)
    )

    try:
        cached_news = load_history().get("news")
        news_items = fetch_usd_calendar(cached_news)
    except Exception:
        news_items = []

    risk_info = assess_index_risk(
        price,
        news_items,
        now_utc=now_utc,
        news_window_before_min=INDICES_NEWS_BEFORE_MIN,
        news_window_after_min=INDICES_NEWS_AFTER_MIN,
        max_spread_pts=max_spread,
    )

    if not enabled:
        candidates = []
        reason = f"سیگنال‌دهی {key} موقتاً غیرفعال است"
    elif risk_info.get("blocked"):
        candidates = []
        reason = f"ورود مسدود شد: {risk_info['block_reason']}"
        logger.info(f"{key} scan blocked by risk guard: {risk_info['block_reason']}")
    else:
        candidates, htf_text, reason = scan_index_engines(
            key, df4h, df1h, df30m, df15m, df5m, live_price=price["price"], now_utc=now_utc,
        )

    with _STATE_LOCK:
        if state is None:
            state = load_state(default_state_file)

        sent_any = False
        emitted_signals = []

        for sig in candidates:
            session_key = getattr(sig, "session_key", "")
            same_bar_dup = bool(
                (sig.candle_ts and state.get("last_engine_bar", {}).get(sig.strategy_name) == sig.candle_ts)
                or (session_key and session_key in state.get("fired_sessions", []))
            )
            if is_manual:
                allowed = not same_bar_dup
            else:
                allowed, skip_msg = can_send_index_signal(sig, state, now_utc=now_utc)

            if not allowed:
                if is_manual:
                    preview_msg = (
                        "📋 پیش‌نمایش اسکن دستی (قبلاً ثبت شده)\n"
                        "━━━━━━━━━━━━━━\n"
                        + format_signal(sig, price, risk_info=risk_info)
                    )
                    bot.send_message(preview_msg, reply_markup=bot.get_scan_inline_keyboard(key), chat_id=target_chat_id)
                    sent_any = True
                    break
                logger.info(f"Skipped {key} {sig.strategy_name} ({sig.direction}): {skip_msg}")
                continue

            next_num = int(state.get("last_signal_num", 0)) + 1
            sig.signal_num = next_num
            msg = format_signal(sig, price, risk_info=risk_info)
            if bot.send_message(msg, reply_markup=bot.get_scan_inline_keyboard(key), chat_id=target_chat_id):
                state["last_signal_num"] = next_num
                record_index_signal(sig, state, now_utc=now_utc)
                emitted_signals.append(sig)
                sent_any = True
                if is_manual:
                    break

        save_state(state, default_state_file)
        lifecycle_events = record_and_evaluate(
            symbol=key,
            df5m=df5m,
            emitted_signals=emitted_signals,
            news_items=news_items,
        )

    for ev in lifecycle_events:
        try:
            bot.send_message(format_lifecycle_event(ev), reply_markup=bot.get_main_keyboard())
        except Exception as e:
            logger.warning(f"{key} lifecycle alert warning: {e}")

    if not sent_any and is_manual:
        status_msg = format_manual_status(
            price,
            df1h.iloc[-1],
            reason,
            htf_bias=htf_text,
            symbol=key,
            decimals=INDICES_DECIMALS,
        )
        bot.send_message(status_msg, reply_markup=bot.get_scan_inline_keyboard(key), chat_id=target_chat_id)
    elif not sent_any:
        logger.info(f"{key} scan finished silently | {htf_text} | {reason}")
