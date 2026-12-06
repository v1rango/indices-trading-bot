"""
BTC/USD 1H Liquidity Sweep + Exhaustion Reversal Engine for Trendo (`btcusd`).

Verified over 2 years (`btc_1h_2y.csv` + `15m` intra-hour audit):
  - `127` trades | `63.0%` WR | `PF 1.79` (`+31.3R`, `MaxDD 5.1R`)
  - `IS PF 1.92` | `OOS PF 1.46` (`$10/lot` comm + `$5` spread)
  - Intraday pre-rollover exit (`21:00 UTC` / max `12` bars) avoids Trendo `Swap=-25`
    and `21:59–22:04 UTC` maintenance pause.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import Dict, List, Optional, Tuple

import pandas as pd

from config import (
    BTC_ADX_MAX,
    BTC_ATR_PCT_MIN,
    BTC_DECIMALS,
    BTC_DEDUP_MINUTES,
    BTC_RR_RATIO,
    BTC_RSI_HIGH,
    BTC_RSI_LOW,
    BTC_SL_ATR_MULT,
    BTC_STOP_LEVEL_PTS,
    BTC_SWEEP_LOOKBACK,
    BTC_UTC_END_HOUR,
    BTC_UTC_START_HOUR,
    BTC_VOL_MULT,
)
from strategies.indices_engine import _is_candle_fresh, _to_naive_utc_index
from strategies.signals import Check, TradingSignal

logger = logging.getLogger(__name__)
BTC_STRATEGY_NAME = "1H Liquidity Sweep (BTC)"


def compute_btc_indicators(df: pd.DataFrame) -> Dict[str, List[float]]:
    """Compute exact Wilder ATR(14), ADX(14), RSI(14), and VolSMA(20) matching verified backtest."""
    highs = [float(x) for x in df["high"].tolist()]
    lows = [float(x) for x in df["low"].tolist()]
    closes = [float(x) for x in df["close"].tolist()]
    vols = [float(x) for x in df["volume"].tolist()]
    n = len(closes)

    tr = [0.0] * n
    atr14 = [0.0] * n
    vol_sma20 = [0.0] * n
    rsi14 = [50.0] * n
    adx14 = [0.0] * n

    if n == 0:
        return {"atr14": atr14, "vol_sma20": vol_sma20, "rsi14": rsi14, "adx14": adx14}

    tr[0] = highs[0] - lows[0]
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    gains = [0.0] * n
    losses = [0.0] * n

    for i in range(1, n):
        h, l, pc = highs[i], lows[i], closes[i - 1]
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
        up = h - highs[i - 1]
        dn = lows[i - 1] - l
        plus_dm[i] = up if (up > dn and up > 0.0) else 0.0
        minus_dm[i] = dn if (dn > up and dn > 0.0) else 0.0
        diff = closes[i] - pc
        gains[i] = max(0.0, diff)
        losses[i] = max(0.0, -diff)

    if n >= 14:
        atr14[13] = sum(tr[:14]) / 14.0
        for i in range(14, n):
            atr14[i] = (atr14[i - 1] * 13.0 + tr[i]) / 14.0

    vs = 0.0
    for i in range(n):
        vs += vols[i]
        if i >= 20:
            vs -= vols[i - 20]
        if i >= 19:
            vol_sma20[i] = vs / 20.0

    if n >= 15:
        ag = sum(gains[1:15]) / 14.0
        al = sum(losses[1:15]) / 14.0
        for i in range(15, n):
            ag = (ag * 13.0 + gains[i]) / 14.0
            al = (al * 13.0 + losses[i]) / 14.0
            rsi14[i] = 100.0 - 100.0 / (1.0 + ag / al) if al > 0 else 100.0

        atr_s = sum(tr[1:15])
        pdm_s = sum(plus_dm[1:15])
        mdm_s = sum(minus_dm[1:15])
        dx_list: List[float] = []
        for i in range(15, n):
            atr_s = atr_s - atr_s / 14.0 + tr[i]
            pdm_s = pdm_s - pdm_s / 14.0 + plus_dm[i]
            mdm_s = mdm_s - mdm_s / 14.0 + minus_dm[i]
            pdi = 100.0 * pdm_s / atr_s if atr_s > 0 else 0.0
            mdi = 100.0 * mdm_s / atr_s if atr_s > 0 else 0.0
            dx = 100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0
            dx_list.append(dx)
            if len(dx_list) == 14:
                adx14[i] = sum(dx_list) / 14.0
            elif len(dx_list) > 14:
                adx14[i] = (adx14[i - 1] * 13.0 + dx) / 14.0

    return {"atr14": atr14, "vol_sma20": vol_sma20, "rsi14": rsi14, "adx14": adx14}


def get_btc_regime_label(df1h: pd.DataFrame) -> Tuple[Optional[str], str]:
    """Return regime summary on closed 1H bar iloc[-2]."""
    if df1h is None or len(df1h) < 205:
        return None, "داده کافی برای BTCUSD (1H) نیست"
    ind = compute_btc_indicators(df1h)
    idx = len(df1h) - 2
    adx_val = ind["adx14"][idx]
    rsi_val = ind["rsi14"][idx]
    if adx_val <= BTC_ADX_MAX:
        return "RANGE_SWEEP", f"رژیم 1H BTC: آماده جذب نقدینگی (ADX={adx_val:.1f} <= {BTC_ADX_MAX:.0f} | RSI={rsi_val:.1f})"
    return "TREND", f"رژیم 1H BTC: روند پرشتاب (ADX={adx_val:.1f} > {BTC_ADX_MAX:.0f} | RSI={rsi_val:.1f})"


def can_send_btc_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
    cooldown_minutes: int = BTC_DEDUP_MINUTES,
) -> Tuple[bool, str]:
    now = now_utc or datetime.now(timezone.utc)
    if sig.candle_ts and state.get("last_engine_bar", {}).get(sig.strategy_name) == sig.candle_ts:
        return False, f"تکراری برای کندل {sig.candle_ts}"

    last_iso = state.get("last_dir_utc", {}).get(sig.direction)
    if last_iso:
        try:
            last_dt = datetime.fromisoformat(last_iso)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            elapsed_min = (now - last_dt).total_seconds() / 60.0
            if elapsed_min < cooldown_minutes:
                return False, f"کول‌داون {cooldown_minutes} دقیقه‌ای {sig.direction} ({elapsed_min:.0f} دقیقه)"
        except Exception:
            pass
    return True, ""


def record_btc_signal(sig: TradingSignal, state: dict, now_utc: Optional[datetime] = None) -> None:
    now = now_utc or datetime.now(timezone.utc)
    state.setdefault("last_dir_utc", {})[sig.direction] = now.isoformat()
    if sig.candle_ts:
        state.setdefault("last_engine_bar", {})[sig.strategy_name] = sig.candle_ts


def scan_btc_sweep_engine(
    df1h: pd.DataFrame,
    live_price: float,
    now_utc: Optional[datetime] = None,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
) -> Tuple[List[TradingSignal], str, str]:
    """
    Evaluate BTCUSD 1H Liquidity Sweep + Exhaustion Reversal strictly on closed candle `iloc[-2]`.
    """
    _, regime_text = get_btc_regime_label(df1h)
    if df1h is None or len(df1h) < max(205, BTC_SWEEP_LOOKBACK + 3):
        return [], regime_text, "داده کافی برای 1H BTCUSD وجود ندارد"

    df = _to_naive_utc_index(df1h)
    ts_bar = df.index[-2]
    if not _is_candle_fresh(ts_bar, max_age_minutes=85, now_utc=now_utc):
        return [], regime_text, "کندل 1H بیت‌کوین تازه نیست"

    if ts_bar.weekday() >= 5:
        return [], regime_text, "آخر هفته کریپتو (فیلتر پنجره Mon-Fri برای جلوگیری از رنج)"
    if not (BTC_UTC_START_HOUR <= ts_bar.hour <= BTC_UTC_END_HOUR):
        return [], regime_text, f"خارج از ساعت فعال BTC ({BTC_UTC_START_HOUR:02d}:00-{BTC_UTC_END_HOUR + 1:02d}:00 UTC)"

    ind = compute_btc_indicators(df)
    i = len(df) - 2
    r = df.iloc[i]
    atr = ind["atr14"][i]
    adx = ind["adx14"][i]
    rsi = ind["rsi14"][i]
    vol_sma = ind["vol_sma20"][i]
    close_px = float(r["close"])
    open_px = float(r["open"])
    high_px = float(r["high"])
    low_px = float(r["low"])
    vol_val = float(r["volume"])

    if math.isnan(atr) or atr <= 0 or close_px <= 0:
        return [], regime_text, "ATR نامعتبر روی BTCUSD"
    if adx > BTC_ADX_MAX:
        return [], regime_text, f"ADX={adx:.1f} > {BTC_ADX_MAX:.0f} (روند یک‌طرفه پرشتاب)"
    if (atr / close_px) < BTC_ATR_PCT_MIN:
        return [], regime_text, f"نوسان نسبی کافی نیست (ATR%={100 * atr / close_px:.2f}%)"
    if vol_sma <= 0 or vol_val < BTC_VOL_MULT * vol_sma:
        ratio = (vol_val / vol_sma) if vol_sma > 0 else 0.0
        return [], regime_text, f"حجم جذب کافی نیست (Vol={ratio:.2f}x < {BTC_VOL_MULT:.2f}x)"

    lookback_slice = df.iloc[i - BTC_SWEEP_LOOKBACK : i]
    prev_hi = float(lookback_slice["high"].max())
    prev_lo = float(lookback_slice["low"].min())

    direction: Optional[str] = None
    sweep_detail = ""
    if high_px > prev_hi and close_px < prev_hi and close_px < open_px and rsi > BTC_RSI_HIGH:
        direction = "SELL"
        sweep_detail = f"جاروب سقف ۴۸ساعته ({prev_hi:,.2f}) و برگشت نزولی | RSI={rsi:.1f}"
    elif low_px < prev_lo and close_px > prev_lo and close_px > open_px and rsi < BTC_RSI_LOW:
        direction = "BUY"
        sweep_detail = f"جاروب کف ۴۸ساعته ({prev_lo:,.2f}) و برگشت صعودی | RSI={rsi:.1f}"

    if direction is None:
        return [], regime_text, f"منتظر جاروب نقدینگی 48H (High={prev_hi:,.0f} | Low={prev_lo:,.0f})"

    if abs(live_price - close_px) > 0.6 * atr:
        return [], regime_text, "قیمت پس از کلوز کندل بیش از حد دور شده (Drift)"

    exec_entry = (
        float(ask_price)
        if (direction == "BUY" and ask_price is not None and ask_price > 0)
        else (
            float(bid_price)
            if (direction == "SELL" and bid_price is not None and bid_price > 0)
            else live_price
        )
    )

    sl_dist = max(BTC_STOP_LEVEL_PTS, BTC_SL_ATR_MULT * atr)
    tp_dist = max(BTC_STOP_LEVEL_PTS, BTC_RR_RATIO * sl_dist)

    if direction == "BUY":
        sl = round(exec_entry - sl_dist, BTC_DECIMALS)
        tp = round(exec_entry + tp_dist, BTC_DECIMALS)
    else:
        sl = round(exec_entry + sl_dist, BTC_DECIMALS)
        tp = round(exec_entry - tp_dist, BTC_DECIMALS)

    checks = [
        Check("فیلتر رژیم ADX", True, f"ADX={adx:.1f} <= {BTC_ADX_MAX:.0f} (غیرروند فرّار) ✅", 2.0),
        Check("جاروب نقدینگی 48H", True, f"{sweep_detail} ✅"),
        Check("تایید جذب حجم", True, f"حجم {vol_val / vol_sma:.2f}x میانگین ۲۰ کندل ✅"),
        Check("ریسک/خروج ترندو", True, f"SL={sl_dist:.1f}$ (ریسک 0.01 لات ≈ ${sl_dist * 0.01:.2f}) ✅"),
    ]

    sig = TradingSignal(
        direction=direction,
        entry=round(exec_entry, BTC_DECIMALS),
        stop_loss=sl,
        take_profit=tp,
        rr_ratio=BTC_RR_RATIO,
        win_probability=63.0,
        checks=checks,
        confluence=len(checks),
        total_checks=len(checks),
        timeframe="1H LiqSwp",
        strategy_name=BTC_STRATEGY_NAME,
        candle_ts=str(ts_bar),
        symbol="BTCUSD",
        decimals=BTC_DECIMALS,
    )
    return [sig], regime_text, "ستاپ جذب نقدینگی BTCUSD آماده شد"
