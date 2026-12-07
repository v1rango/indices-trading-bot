"""
Minimal Persian Telegram formatter for US Indices (NAS100 & US30) in points (pts).
"""
from __future__ import annotations

from datetime import datetime
import re
from typing import Dict, Optional

from config import TEHRAN_TZ
from strategies.signals import TradingSignal

_DIVIDER = "━━━━━━━━━━━━━━"


def _clean_text(text: str) -> str:
    cleaned = str(text or "").replace("[", "(").replace("]", ")")
    return re.sub(r"[*_`]", "", cleaned)


def _now() -> str:
    return datetime.now(TEHRAN_TZ).strftime("%d %b %Y | %H:%M")


def _fmt_pts(val: float, decimals: int = 1) -> str:
    return f"{val:,.{decimals}f}"


def _fmt_win_rate(wr: float) -> str:
    return f"{wr:.0f}%" if abs(wr - round(wr)) < 0.05 else f"{wr:.1f}%"


def format_signal(sig: TradingSignal, market_price: dict, risk_info: Optional[dict] = None) -> str:
    is_buy = sig.direction == "BUY"
    sym = getattr(sig, "symbol", "NAS100")
    decimals = int(getattr(sig, "decimals", 1))

    dir_emoji = "📈" if is_buy else "📉"
    dir_text = "BUY | خرید" if is_buy else "SELL | فروش"

    entry = sig.entry
    tp = sig.take_profit
    sl = sig.stop_loss
    tp_pts = (tp - entry) if is_buy else (entry - tp)
    sl_pts = (sl - entry) if is_buy else (entry - sl)

    sig_num = getattr(sig, "signal_num", None)
    symbol_line = f"💱 نماد معاملاتی: {sym} | سیگنال #{sig_num}" if sig_num is not None else f"💱 نماد معاملاتی: {sym}"

    warnings = []
    if risk_info:
        if risk_info.get("spread_warning"):
            warnings.append(_clean_text(risk_info["spread_warning"]))
        if risk_info.get("news_warning"):
            warnings.append(_clean_text(risk_info["news_warning"]))
    warn_block = ("\n" + "\n".join(warnings)) if warnings else ""

    btc_line = (
        f"\n📐 مدیریت سرمایه: ریسک 0.01 لات ≈ ${abs(sl_pts) * 0.01:.2f} | خروج قبل از 21:00 UTC (سواپ $0)"
        if sym == "BTCUSD"
        else ""
    )

    return (
        "🚨 سیگنال معاملاتی جدید 🥶\n"
        f"{_DIVIDER}\n"
        f"{symbol_line}\n"
        f"{dir_emoji} جهت معامله: {dir_text}\n"
        f"{_DIVIDER}\n"
        f"💰 قیمت لحظه‌ای: {_fmt_pts(float(market_price['price']), decimals)}\n"
        f"🎯 نقطه ورود: {_fmt_pts(entry, decimals)}\n"
        f"🏆 حد سود (TP): {_fmt_pts(tp, decimals)} ({tp_pts:+.{decimals}f} pts)\n"
        f"🛑 حد ضرر (SL): {_fmt_pts(sl, decimals)} ({sl_pts:+.{decimals}f} pts)\n"
        f"{_DIVIDER}\n"
        f"⚖️ ریسک به ریوارد: 1 : {sig.rr_ratio:.1f}\n"
        f"📊 احتمال موفقیت تخمینی: {sig.win_probability:.0f}%\n"
        f"🕒 زمان صدور: {_now()}"
        f"{btc_line}"
        f"{warn_block}"
    )


def format_manual_status(
    market_price: dict,
    curr_1h,
    reason: str,
    htf_bias: str = "",
    symbol: str = "NAS100",
    decimals: int = 1,
) -> str:
    src = _clean_text(market_price.get("source", symbol))
    bid_ask = ""
    if "bid" in market_price and "ask" in market_price:
        b = _fmt_pts(float(market_price["bid"]), decimals)
        a = _fmt_pts(float(market_price["ask"]), decimals)
        bid_ask = f"\nBid: {b} | Ask: {a}"
    bias_line = f"🧭 روند کلان: {_clean_text(htf_bias)}\n" if htf_bias else ""
    return (
        f"🔍 وضعیت لحظه‌ای | {symbol}\n"
        f"{_DIVIDER}\n"
        f"💰 قیمت: {_fmt_pts(float(market_price['price']), decimals)} ({src}){bid_ask}\n"
        f"{bias_line}"
        f"📈 قدرت روند: ADX {curr_1h['adx']:.1f} | RSI {curr_1h['rsi']:.1f}\n"
        f"📊 وضعیت: {_clean_text(reason)}\n"
        f"{_DIVIDER}\n"
        f"🕒 {_now()}"
    )


def format_lifecycle_event(ev: dict) -> str:
    ev_type = ev.get("type", "")
    sig = ev.get("signal", {})
    direction = sig.get("direction", "")
    dir_emoji = "📈" if direction == "BUY" else "📉"
    sig_num = sig.get("signal_num")
    num_label = f"سیگنال #{sig_num}" if sig_num is not None else "سیگنال"
    sym = sig.get("symbol", "NAS100")
    decimals = int(sig.get("decimals", 1))

    if ev_type == "TP_HIT":
        return f"📊 {num_label} | {sym}\nتارگت خوردیم✅💲"
    if ev_type == "SL_HIT":
        return f"📊 {num_label} | {sym}\nاستاپ خورد❌"
    if ev_type == "TIME_EXIT":
        ex_px = float(sig.get("exit_price", sig.get("entry", 0.0)))
        entry = float(sig.get("entry", 0.0))
        pts = (ex_px - entry) if direction == "BUY" else (entry - ex_px)
        return (
            f"⏰ {num_label} | {sym}\n"
            "بسته شد پیش از رول‌اور (سواپ $0)\n"
            f"قیمت خروج: {_fmt_pts(ex_px, decimals)} ({pts:+.{decimals}f} pts)"
        )

    e_str = _fmt_pts(float(sig.get("entry", 0.0)), decimals)
    tp_str = _fmt_pts(float(sig.get("take_profit", 0.0)), decimals)
    return (
        "🛡️ هشدار ریسک‌فری | +1R\n"
        f"{_DIVIDER}\n"
        f"📊 {num_label} | {sym}\n"
        f"{dir_emoji} موقعیت: {direction}\n"
        f"💰 نقطه ورود: {e_str}\n"
        f"🎯 تارگت: {tp_str}\n"
        "⚠️ اقدام لازم:\n"
        "استاپ لاس را به نقطه ورود منتقل کنید (Break Even).\n"
        f"🕒 {_now()}"
    )


def _format_stats_block(title: str, stats: dict) -> str:
    total = stats.get("total", 0)
    tp_c = stats.get("tp_count", 0)
    sl_c = stats.get("sl_count", 0)
    unk_c = stats.get("unknown_count", 0)
    wr_str = _fmt_win_rate(float(stats.get("win_rate", 0.0)))
    net_pts = float(stats.get("net_pts", 0.0))
    net_r = float(stats.get("net_r", 0.0))
    unk_line = f"⏳ وضعیت نامعلوم: {unk_c}\n" if unk_c > 0 else ""
    return (
        f"{title}\n"
        f"کل معاملات: {total}\n"
        f"🎯 معاملات موفق: {tp_c}\n"
        f"🛑 معاملات ناموفق: {sl_c}\n"
        f"{unk_line}"
        f"📈 نرخ موفقیت: {wr_str}\n"
        f"💰 برآیند: {net_r:+.2f}R ({net_pts:+.1f} pts)"
    )


def _format_btc_section(btc: Optional[dict]) -> str:
    if not btc or btc.get("total", 0) == 0:
        return ""
    wr = _fmt_win_rate(float(btc.get("win_rate", 0.0)))
    net_usd_01 = float(btc.get("net_pts", 0.0)) * 0.01
    unk = f" / {btc['unknown_count']}⏳" if btc.get("unknown_count", 0) > 0 else ""
    return (
        f"\n{_DIVIDER}\n"
        f"🪙 بخش مجزا | BTCUSD ({btc['total']} معامله)\n"
        f"{btc['tp_count']}✅ / {btc['sl_count']}❌{unk} | WR {wr} | "
        f"{btc['net_r']:+.2f}R | 0.01 lot: {net_usd_01:+.2f}$"
    )


def format_sleep_message(bundle: dict, prices: Dict[str, dict]) -> str:
    date_label = bundle.get("date_label", "")
    header_label = bundle.get("header_label") or "US30"
    overall = bundle.get("overall", {})
    per_sym = bundle.get("per_symbol", {})
    btc_block = _format_btc_section(bundle.get("btc"))

    price_lines = "\n".join(
        f"💹 {sym}: {_fmt_pts(float(p['price']), 2 if sym == 'BTCUSD' else 1)}"
        for sym, p in prices.items()
        if p and p.get("price") is not None
    )

    if (not overall or overall.get("total", 0) == 0) and not btc_block:
        return (
            "🌙 گزارش پایان روز معاملاتی\n"
            f"{header_label} | {date_label}\n"
            f"{_DIVIDER}\n"
            "امروز معامله‌ای ثبت نشد.\n"
            f"{_DIVIDER}\n"
            f"{price_lines}"
        )

    if not overall or overall.get("total", 0) == 0:
        return (
            "🌙 گزارش پایان روز معاملاتی\n"
            f"{header_label} | {date_label}\n"
            f"{_DIVIDER}\n"
            "امروز معامله‌ای ثبت نشد."
            f"{btc_block}\n"
            f"{_DIVIDER}\n"
            f"{price_lines}"
        )

    sym_sections = [
        f"📌 {sym}: {st['tp_count']}✅ / {st['sl_count']}❌"
        + (f" / {st['unknown_count']}⏳" if st.get("unknown_count", 0) > 0 else "")
        + f" | {st['net_r']:+.2f}R ({st['net_pts']:+.1f} pts)"
        for sym, st in per_sym.items()
        if st.get("total", 0) > 0
    ]
    sym_block = ("\n" + _DIVIDER + "\n" + "\n".join(sym_sections)) if sym_sections else ""

    return (
        "🌙 گزارش پایان روز معاملاتی\n"
        f"{header_label} | {date_label}\n"
        f"{_DIVIDER}\n"
        f"{_format_stats_block('📊 خلاصه عملکرد امروز', overall)}"
        f"{sym_block}"
        f"{btc_block}\n"
        f"{_DIVIDER}\n"
        f"{price_lines}"
    )


def format_weekly_report(bundle: dict) -> str:
    date_range = bundle.get("date_range_label", "")
    header_label = bundle.get("header_label") or "US30"
    overall = bundle.get("overall", {})
    per_sym = bundle.get("per_symbol", {})
    btc_block = _format_btc_section(bundle.get("btc"))

    if (not overall or overall.get("total", 0) == 0) and not btc_block:
        return (
            "📈 گزارش هفتگی عملکرد\n"
            f"{header_label} | {date_range}\n"
            f"{_DIVIDER}\n"
            "در این هفته معامله‌ای ثبت نشد."
        )

    if not overall or overall.get("total", 0) == 0:
        return (
            "📈 گزارش هفتگی عملکرد\n"
            f"{header_label} | {date_range}\n"
            f"{_DIVIDER}\n"
            "در این هفته معامله‌ای ثبت نشد."
            f"{btc_block}"
        )

    sym_sections = [
        f"📌 {sym}: {st['tp_count']}✅ / {st['sl_count']}❌"
        + (f" / {st['unknown_count']}⏳" if st.get("unknown_count", 0) > 0 else "")
        + f" | {st['net_r']:+.2f}R ({st['net_pts']:+.1f} pts)"
        for sym, st in per_sym.items()
        if st.get("total", 0) > 0
    ]
    sym_block = ("\n" + _DIVIDER + "\n" + "\n".join(sym_sections)) if sym_sections else ""

    return (
        "📈 گزارش هفتگی عملکرد\n"
        f"{header_label} | {date_range}\n"
        f"{_DIVIDER}\n"
        f"{_format_stats_block('📊 خلاصه عملکرد هفته', overall)}"
        f"{sym_block}"
        f"{btc_block}"
    )


def format_market_summary(prices: Dict[str, dict], news: list) -> str:
    price_lines = "\n".join(
        f"💹 {sym}: {_fmt_pts(float(p['price']), 2 if sym == 'BTCUSD' else 1)} ({float(p.get('change_24h', 0.0)):+.2f}%)"
        for sym, p in prices.items()
        if p and p.get("price") is not None
    )
    news_lines = ""
    for i, n in enumerate(news[:5], 1):
        imp = "🔴" if n.get("impact") == "High" else "🟡"
        dt_str = f"{n.get('tehran_date', '')} {n.get('tehran_time', '')}".strip()
        meta = f" | Fc: {_clean_text(n['forecast'])}" if n.get("forecast") else ""
        news_lines += f"{i}. {imp} [USD] {_clean_text(n.get('title', ''))} ({dt_str}{meta})\n"
    if not news_lines:
        news_lines = "اخبار مهم USD یافت نشد\n"

    title_syms = " & ".join(prices.keys()) or "US30 & BTCUSD"
    return (
        f"📊 خلاصه وضعیت بازار | {title_syms}\n"
        f"{_DIVIDER}\n"
        f"{price_lines}\n"
        f"{_DIVIDER}\n"
        "📰 اخبار مهم پیش‌رو:\n"
        f"{news_lines}"
        f"{_DIVIDER}\n"
        f"🕒 {_now()}"
    )


def format_startup() -> str:
    return (
        "🚀 ربات سیگنال داو جونز و بیت‌کوین فعال شد\n"
        f"{_DIVIDER}\n"
        "💱 نمادهای فعال: US30 & BTCUSD\n"
        "⏰ رصد خودکار: هر ۵ دقیقه (دوشنبه تا جمعه)"
    )
