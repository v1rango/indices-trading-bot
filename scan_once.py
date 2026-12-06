"""
Single-shot scanner & scheduler entrypoint for GitHub Actions.
Modes:
  --auto          : DST-aware New York session clock (scan 03:00-15:45 NY, EOD 16:00 NY, Friday weekly)
  --manual        : Manual scan for active indices
  --sleep         : Force end-of-day report (deduped per NY date)
  --weekly-report : Force weekly report
"""
import argparse
from datetime import datetime, timezone
import logging
import sys
from typing import Dict, Optional
import warnings

warnings.filterwarnings("ignore")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
)
logger = logging.getLogger("indices_scanner")

from bot.formatter import format_sleep_message, format_weekly_report
from bot.telegram_bot import TelegramBot, TokenRedactingFilter, redact_secrets
from config import (
    ENABLE_BTC_SIGNALS,
    ENABLE_NAS100_SIGNALS,
    ENABLE_US30_SIGNALS,
    META_STATE_FILE,
    NY_TZ,
    validate_telegram_config,
)
from data.btc import get_btc_candles, get_btc_price
from data.indices import get_index_candles, get_index_price
from data.tracker import (
    compute_daily_summary_bundle,
    compute_weekly_summary_bundle,
    evaluate_open_signals,
    get_ny_session_window_utc,
    get_week_window_utc,
    load_history,
    save_history,
)
from strategies.scan_runner import run_btc_scan, run_index_scan
from strategies.state import load_state, save_state


def _active_symbols() -> tuple[str, ...]:
    syms = []
    if ENABLE_NAS100_SIGNALS:
        syms.append("NAS100")
    if ENABLE_US30_SIGNALS:
        syms.append("US30")
    return tuple(syms) or ("NAS100", "US30")


def _refresh_open_trades(symbols: tuple[str, ...]) -> list[dict]:
    history = load_history()
    signals = history.get("signals", [])
    changed = False
    refresh_syms = tuple(symbols) + (("BTCUSD",) if (ENABLE_BTC_SIGNALS and "BTCUSD" not in symbols) else ())
    for sym in refresh_syms:
        try:
            df5m = get_btc_candles("5m", 400) if sym == "BTCUSD" else get_index_candles(sym, "5m", 400)
            if df5m is not None and not df5m.empty and signals:
                evaluate_open_signals(signals, df5m, active_symbol=sym)
                changed = True
        except Exception as e:
            logger.warning(f"Could not refresh 5m bars for {sym}: {e}")
    if changed:
        history["signals"] = signals
        save_history(history)
    return signals


def send_sleep_if_needed(
    bot: TelegramBot,
    meta_state: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> bool:
    now_ny = (now.astimezone(NY_TZ) if (now and now.tzinfo) else (NY_TZ.localize(now) if now else datetime.now(NY_TZ)))
    _, _, ny_key, _ = get_ny_session_window_utc(now_ny)

    if meta_state is None:
        meta_state = load_state(META_STATE_FILE)

    if meta_state.get("last_sleep_date") == ny_key:
        logger.info("End-of-day report already sent for this NY session; skipping.")
        return False

    syms = _active_symbols()
    signals = _refresh_open_trades(syms)
    prices: Dict[str, dict] = {}
    for sym in syms:
        try:
            prices[sym] = get_index_price(sym)
        except Exception as e:
            logger.warning(f"Failed fetching price for {sym}: {e}")
    if ENABLE_BTC_SIGNALS:
        try:
            prices["BTCUSD"] = get_btc_price()
        except Exception as e:
            logger.warning(f"Failed fetching price for BTCUSD: {e}")

    bundle = compute_daily_summary_bundle(signals, symbols=syms, now=now_ny)
    msg = format_sleep_message(bundle, prices)
    if bot.send_message(msg, reply_markup=bot.get_main_keyboard()):
        meta_state["last_sleep_date"] = ny_key
        save_state(meta_state, META_STATE_FILE)
        logger.info(f"End-of-day report sent for {ny_key}.")
        return True
    return False


def send_weekly_report_if_needed(
    bot: TelegramBot,
    meta_state: Optional[dict] = None,
    now: Optional[datetime] = None,
    force: bool = False,
) -> bool:
    now_utc = (
        now.astimezone(timezone.utc)
        if (now and now.tzinfo)
        else (now.replace(tzinfo=timezone.utc) if now else datetime.now(timezone.utc))
    )
    _, _, week_key = get_week_window_utc(now_utc)
    if meta_state is None:
        meta_state = load_state(META_STATE_FILE)

    if not force and meta_state.get("last_weekly_report_week") == week_key:
        logger.info("Weekly report already sent this week; skipping.")
        return False

    syms = _active_symbols()
    signals = _refresh_open_trades(syms)
    bundle = compute_weekly_summary_bundle(signals, symbols=syms, now_utc=now_utc)
    if bot.send_message(format_weekly_report(bundle), reply_markup=bot.get_main_keyboard()):
        meta_state["last_weekly_report_week"] = week_key
        save_state(meta_state, META_STATE_FILE)
        logger.info(f"Weekly report sent ({week_key}).")
        return True
    return False


def _run_auto_mode(bot: TelegramBot, now: Optional[datetime] = None) -> None:
    now_ny = (now.astimezone(NY_TZ) if (now and now.tzinfo) else (NY_TZ.localize(now) if now else datetime.now(NY_TZ)))
    now_utc = now_ny.astimezone(timezone.utc)
    wd = now_ny.weekday()  # Mon=0..Fri=4, Sat=5, Sun=6
    hm = now_ny.hour * 60 + now_ny.minute

    if wd >= 5:
        logger.info(f"Auto-cron: Weekend in NY ({now_ny.strftime('%a %H:%M NY')}); skipping.")
        return

    meta_state = load_state(META_STATE_FILE)

    # BTCUSD runs on UTC 07:00-21:55 Mon-Fri (entries 07..19 bar open = 08..20 UTC, Time-Stop at 21:00 UTC)
    if ENABLE_BTC_SIGNALS and 7 <= now_utc.hour <= 21 and now_utc.weekday() < 5:
        try:
            run_btc_scan(bot, is_manual=False, now=now_utc)
        except Exception as btc_exc:
            logger.warning(f"BTCUSD auto scan warning (non-fatal): {btc_exc}")

    # 16:00 - 16:30 NY: End-of-day report (+ Friday weekly report)
    if 16 * 60 <= hm <= 16 * 60 + 30:
        send_sleep_if_needed(bot, meta_state=meta_state, now=now_ny)
        if wd == 4:
            send_weekly_report_if_needed(bot, meta_state=meta_state, now=now_ny)
        return

    # Active NY scan window: 03:00 - 15:45 NY
    if not (3 * 60 <= hm < 15 * 60 + 45):
        logger.info(f"Auto-cron: Outside NY active window ({now_ny.strftime('%a %H:%M NY')}).")
        return

    if ENABLE_NAS100_SIGNALS:
        run_index_scan("NAS100", bot, is_manual=False, now=now_ny)
    if ENABLE_US30_SIGNALS:
        run_index_scan("US30", bot, is_manual=False, now=now_ny)


def main() -> None:
    parser = argparse.ArgumentParser(description="US Indices (NAS100 & US30) Scanner")
    parser.add_argument("--auto", action="store_true", help="DST-aware New York clock auto mode")
    parser.add_argument("--manual", action="store_true", help="Manual scan")
    parser.add_argument("--sleep", action="store_true", help="Send end-of-day report")
    parser.add_argument("--weekly-report", action="store_true", help="Send weekly report")
    args = parser.parse_args()

    token, chat_ids = validate_telegram_config()
    token_filter = TokenRedactingFilter(token)
    for h in logging.getLogger().handlers:
        h.addFilter(token_filter)

    bot = TelegramBot(token, chat_ids)

    if args.weekly_report:
        send_weekly_report_if_needed(bot, force=True)
        return

    if args.sleep:
        send_sleep_if_needed(bot)
        return

    if args.auto:
        _run_auto_mode(bot)
        return

    try:
        if ENABLE_NAS100_SIGNALS:
            run_index_scan("NAS100", bot, is_manual=args.manual)
        if ENABLE_US30_SIGNALS:
            run_index_scan("US30", bot, is_manual=args.manual)
        if ENABLE_BTC_SIGNALS:
            run_btc_scan(bot, is_manual=args.manual)
    except Exception as e:
        safe_err = redact_secrets(e, token)
        logger.error(f"Scan error: {safe_err}", exc_info=True)
        if args.manual:
            bot.send_message(f"⚠️ خطا در اسکن شاخص‌ها:\n{safe_err[:200]}")
        sys.exit(1)


if __name__ == "__main__":
    main()
