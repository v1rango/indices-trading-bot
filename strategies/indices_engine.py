"""
Multi-Timeframe US Indices Signal Engine (NAS100 & US30).

Engines (DST-aware America/New_York cash session 09:30–15:30 NY, zero look-ahead):
  1. Trend + Daily VWAP + EMA20 Pullback (30M) [NAS100 & US30]
  2. NY Opening Range Breakout 09:30–10:00 (15M) [NAS100]
  3. Trend + Daily VWAP + EMA20 Pullback (5M) [NAS100 & US30]
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import Dict, List, Optional, Tuple

import pandas as pd

from config import INDICES_DECIMALS, INDICES_DEDUP_MINUTES, NY_TZ
from strategies.signals import Check, TradingSignal

logger = logging.getLogger(__name__)

INDEX_PROFILES: Dict[str, Dict[str, object]] = {
    "NAS100": {
        "display": "NAS100",
        "decimals": INDICES_DECIMALS,
        "enable_orb": True,
        "pb5_require_4h": True,
        "pb5_sess_start_hm": 3 * 60,
        "pb5_sl_mult": 1.6,
    },
    "US30": {
        "display": "US30",
        "decimals": INDICES_DECIMALS,
        "enable_orb": False,
        "pb5_require_4h": False,
        "pb5_sess_start_hm": 9 * 60 + 30,
        "pb5_sl_mult": 1.8,
    },
}


def normalize_index_symbol(symbol: str) -> str:
    key = symbol.upper().replace("/", "").replace("-", "")
    if key in ("NAS100", "NASDAQ", "US100", "USTEC", "NDX", "NAS100USD"):
        return "NAS100"
    if key in ("US30", "DOW", "DOWJONES", "DJ30", "DJI", "US30USD"):
        return "US30"
    raise ValueError(f"Unsupported index symbol: {symbol}")


def _to_naive_utc_index(df: pd.DataFrame) -> pd.DataFrame:
    if getattr(df.index, "tz", None) is not None:
        out = df.copy()
        out.index = out.index.tz_convert("UTC").tz_localize(None)
        return out
    return df


def _is_candle_fresh(candle_ts, max_age_minutes: int = 130, now_utc: Optional[datetime] = None) -> bool:
    if not candle_ts:
        return True
    try:
        dt = pd.Timestamp(candle_ts)
        if dt.tzinfo is None:
            dt = dt.tz_localize("UTC")
        else:
            dt = dt.tz_convert("UTC")
        now = pd.Timestamp(now_utc) if now_utc is not None else pd.Timestamp.now(tz="UTC")
        if now.tzinfo is None:
            now = now.tz_localize("UTC")
        else:
            now = now.tz_convert("UTC")
        return ((now - dt).total_seconds() / 60.0) <= max_age_minutes
    except Exception:
        return True


def _ny_datetime(ts_utc_naive: pd.Timestamp) -> datetime:
    return ts_utc_naive.to_pydatetime().replace(tzinfo=timezone.utc).astimezone(NY_TZ)


def get_index_htf_bias(df1h: pd.DataFrame, symbol_label: str = "NAS100") -> Tuple[Optional[str], str]:
    if len(df1h) < 205:
        return None, f"داده کافی برای روند H1 {symbol_label} نیست"

    r1 = df1h.iloc[-2]
    vals = [r1["close"], r1["ema_20"], r1["ema_50"], r1["ema_200"]]
    if any(pd.isna(v) for v in vals):
        return None, f"اندیکاتورهای H1 {symbol_label} هنوز آماده نیستند"

    bull_50 = r1["close"] > r1["ema_50"] and r1["ema_20"] > r1["ema_50"]
    bear_50 = r1["close"] < r1["ema_50"] and r1["ema_20"] < r1["ema_50"]

    if bull_50 and r1["close"] > r1["ema_200"]:
        return "BUY", f"روند H1 {symbol_label}: صعودی هم‌راستا (بالای EMA200)"
    if bear_50 and r1["close"] < r1["ema_200"]:
        return "SELL", f"روند H1 {symbol_label}: نزولی هم‌راستا (زیر EMA200)"
    if bull_50:
        return "BUY", f"روند میان‌مدت H1 {symbol_label}: صعودی"
    if bear_50:
        return "SELL", f"روند میان‌مدت H1 {symbol_label}: نزولی"
    return None, f"روند H1 {symbol_label} ناهماهنگ / رنج"


def can_send_index_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
    cooldown_minutes: int = INDICES_DEDUP_MINUTES,
) -> Tuple[bool, str]:
    now = now_utc or datetime.now(timezone.utc)
    if sig.candle_ts and state.get("last_engine_bar", {}).get(sig.strategy_name) == sig.candle_ts:
        return False, f"تکراری برای کندل {sig.candle_ts}"

    session_key = getattr(sig, "session_key", "")
    if session_key and session_key in state.get("fired_sessions", []):
        return False, f"سیگنال سشن {session_key} قبلاً صادر شده است"

    last_iso = state.get("last_dir_utc", {}).get(sig.direction)
    if last_iso:
        try:
            last_dt = datetime.fromisoformat(last_iso)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            elapsed_min = (now - last_dt).total_seconds() / 60.0
            if elapsed_min < cooldown_minutes:
                return False, f"کول‌داون {cooldown_minutes} دقیقه‌ای جهت {sig.direction} ({elapsed_min:.0f} دقیقه گذشته)"
        except Exception:
            pass
    return True, ""


def record_index_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
) -> None:
    now = now_utc or datetime.now(timezone.utc)
    state.setdefault("last_dir_utc", {})[sig.direction] = now.isoformat()
    if sig.candle_ts:
        state.setdefault("last_engine_bar", {})[sig.strategy_name] = sig.candle_ts
    session_key = getattr(sig, "session_key", "")
    if session_key:
        sessions = state.setdefault("fired_sessions", [])
        if session_key not in sessions:
            sessions.append(session_key)
        state["fired_sessions"] = sessions[-40:]


def _build_index_signal(
    symbol_label: str,
    decimals: int,
    direction: str,
    live_price: float,
    bar_close: float,
    atr: float,
    sl_mult: float,
    rr: float,
    timeframe: str,
    strategy_name: str,
    candle_ts: str,
    win_prob: float,
    checks: List[Check],
    session_key: str = "",
) -> Optional[TradingSignal]:
    if math.isnan(atr) or atr <= 0:
        return None
    if abs(live_price - bar_close) > 0.6 * atr:
        logger.info(
            f"{symbol_label} {strategy_name} skipped: price drifted ({live_price:.1f} vs close {bar_close:.1f}, ATR={atr:.1f})"
        )
        return None

    sl_dist = sl_mult * atr
    if direction == "BUY":
        sl = round(live_price - sl_dist, decimals)
        tp = round(live_price + rr * sl_dist, decimals)
    else:
        sl = round(live_price + sl_dist, decimals)
        tp = round(live_price - rr * sl_dist, decimals)

    passed = sum(1 for c in checks if c.passed)
    sig = TradingSignal(
        direction=direction,
        entry=round(live_price, decimals),
        stop_loss=sl,
        take_profit=tp,
        rr_ratio=round(rr, 2),
        win_probability=win_prob,
        checks=checks,
        confluence=passed,
        total_checks=len(checks),
        timeframe=timeframe,
        strategy_name=strategy_name,
        candle_ts=candle_ts,
        symbol=symbol_label,
        decimals=decimals,
    )
    sig.session_key = session_key  # type: ignore[attr-defined]
    return sig


def _check_ny_orb30(
    df15m: pd.DataFrame,
    df1h: pd.DataFrame,
    live_price: float,
    symbol_label: str,
    decimals: int,
    now_utc: Optional[datetime] = None,
) -> Optional[TradingSignal]:
    """US Opening Range Breakout (09:30-10:00 America/New_York) on 15M closed bars."""
    if len(df15m) < 35 or len(df1h) < 205:
        return None

    df15m = _to_naive_utc_index(df15m)
    ts_bar = df15m.index[-2]
    if not _is_candle_fresh(ts_bar, max_age_minutes=40, now_utc=now_utc):
        return None

    t_eval = ts_bar + pd.Timedelta(minutes=15)
    dt_ny = _ny_datetime(t_eval)
    ny_hm = dt_ny.hour * 60 + dt_ny.minute
    if dt_ny.weekday() >= 5 or not (10 * 60 <= ny_hm < 15 * 60 + 30):
        return None

    r, p = df15m.iloc[-2], df15m.iloc[-3]
    r1h = df1h.iloc[-2]
    if any(pd.isna(v) for v in (r["atr"], r["adx"], r["vwap"], r1h["ema_20"], r1h["ema_50"])):
        return None
    atr = float(r["atr"])
    if atr <= 0 or float(r["adx"]) < 16.0:
        return None

    ny_day = dt_ny.date()
    idx_utc = df15m.index.tz_localize("UTC")
    idx_ny = idx_utc.tz_convert(NY_TZ)
    hm_arr = idx_ny.hour * 60 + idx_ny.minute
    orb_mask = (idx_ny.date == ny_day) & (hm_arr >= 9 * 60 + 30) & (hm_arr < 10 * 60)
    orb_df = df15m.iloc[:-1][orb_mask[:-1]]
    if orb_df.empty:
        return None

    rh = float(orb_df["high"].max())
    rl = float(orb_df["low"].min())
    rng = rh - rl
    if rng < 0.35 * atr or rng > 5.0 * atr:
        return None

    bull_1h = r1h["close"] > r1h["ema_50"] and r1h["ema_20"] > r1h["ema_50"]
    bear_1h = r1h["close"] < r1h["ema_50"] and r1h["ema_20"] < r1h["ema_50"]

    if bull_1h and p["close"] <= rh and r["close"] > rh and r["close"] > r["open"] and r["close"] > r["vwap"]:
        checks = [
            Check("روند کلان H1", True, "EMA20 > EMA50 صعودی", 2.0),
            Check("شکست سقف ORB نیویورک (15M)", True, f"کلوز بالای {rh:.1f} (رنج {rng:.1f})"),
            Check("هم‌راستایی VWAP", True, f"قیمت بالای VWAP ({r['vwap']:.1f})"),
            Check("قدرت روند ADX (15M)", True, f"ADX={r['adx']:.1f} >= 16"),
        ]
        return _build_index_signal(
            symbol_label=symbol_label,
            decimals=decimals,
            direction="BUY",
            live_price=live_price,
            bar_close=float(r["close"]),
            atr=atr,
            sl_mult=1.8,
            rr=1.4,
            timeframe="H1 + 15M",
            strategy_name="شکست ORB نیویورک (15M)",
            candle_ts=str(ts_bar),
            win_prob=59.0,
            checks=checks,
            session_key=f"{symbol_label}:{ny_day}:ORB30",
        )

    if bear_1h and p["close"] >= rl and r["close"] < rl and r["close"] < r["open"] and r["close"] < r["vwap"]:
        checks = [
            Check("روند کلان H1", True, "EMA20 < EMA50 نزولی", 2.0),
            Check("شکست کف ORB نیویورک (15M)", True, f"کلوز زیر {rl:.1f} (رنج {rng:.1f})"),
            Check("هم‌راستایی VWAP", True, f"قیمت زیر VWAP ({r['vwap']:.1f})"),
            Check("قدرت روند ADX (15M)", True, f"ADX={r['adx']:.1f} >= 16"),
        ]
        return _build_index_signal(
            symbol_label=symbol_label,
            decimals=decimals,
            direction="SELL",
            live_price=live_price,
            bar_close=float(r["close"]),
            atr=atr,
            sl_mult=1.8,
            rr=1.4,
            timeframe="H1 + 15M",
            strategy_name="شکست ORB نیویورک (15M)",
            candle_ts=str(ts_bar),
            win_prob=59.0,
            checks=checks,
            session_key=f"{symbol_label}:{ny_day}:ORB30",
        )

    return None


def _check_index_vwap_pullback(
    df: pd.DataFrame,
    df1h: pd.DataFrame,
    df4h: Optional[pd.DataFrame],
    live_price: float,
    symbol_label: str,
    decimals: int,
    tf_minutes: int,
    tf_label: str,
    strat_name: str,
    sl_mult: float,
    rr: float,
    adx_min: float,
    sess_start_hm: int,
    sess_end_hm: int,
    touch_atr_mult: float,
    require_4h: bool,
    win_prob: float,
    now_utc: Optional[datetime] = None,
) -> Optional[TradingSignal]:
    if len(df) < 35 or len(df1h) < 205:
        return None
    if require_4h and (df4h is None or len(df4h) < 205):
        return None

    df = _to_naive_utc_index(df)
    ts_bar = df.index[-2]
    if not _is_candle_fresh(ts_bar, max_age_minutes=tf_minutes * 2 + 10, now_utc=now_utc):
        return None

    t_eval = ts_bar + pd.Timedelta(minutes=tf_minutes)
    dt_ny = _ny_datetime(t_eval)
    ny_hm = dt_ny.hour * 60 + dt_ny.minute
    if dt_ny.weekday() >= 5 or not (sess_start_hm <= ny_hm < sess_end_hm):
        return None

    r, p = df.iloc[-2], df.iloc[-3]
    r1h = df1h.iloc[-2]
    req = [
        r["atr"], r["adx"], r["ema_20"], r["vwap"], r["rsi"], r["rsi_7"],
        r["osc_k"], r["osc_d"], p["osc_k"], p["osc_d"], p["rsi_7"],
        r1h["ema_20"], r1h["ema_50"],
    ]
    if require_4h and df4h is not None:
        r4h = df4h.iloc[-2]
        req.extend([r4h["close"], r4h["ema_50"], r4h["ema_200"]])
    else:
        r4h = None

    if any(pd.isna(v) for v in req):
        return None

    atr = float(r["atr"])
    if atr <= 0 or float(r["adx"]) < adx_min:
        return None

    bull_htf = r1h["close"] > r1h["ema_50"] and r1h["ema_20"] > r1h["ema_50"]
    bear_htf = r1h["close"] < r1h["ema_50"] and r1h["ema_20"] < r1h["ema_50"]
    if require_4h and r4h is not None:
        bull_htf = bull_htf and (r4h["close"] > r4h["ema_200"]) and (r4h["ema_50"] > r4h["ema_200"])
        bear_htf = bear_htf and (r4h["close"] < r4h["ema_200"]) and (r4h["ema_50"] < r4h["ema_200"])

    if bull_htf and r["close"] > r["open"] and r["rsi"] < 62.0 and r["close"] > r["vwap"]:
        touch = min(r["low"], p["low"]) <= r["ema_20"] + touch_atr_mult * atr
        st_cross = p["osc_k"] <= p["osc_d"] and r["osc_k"] > r["osc_d"] and r["osc_k"] < 55.0
        r7_turn = p["rsi_7"] < 38.0 and r["rsi_7"] > p["rsi_7"]
        if touch and (st_cross or r7_turn):
            checks = [
                Check("روند کلان", True, "4H+1H هم‌راستا" if require_4h else "EMA20 > EMA50 (1H)", 2.0),
                Check(f"پولبک EMA20 + VWAP ({tf_label})", True, f"واکنش به EMA20 بالای VWAP ({r['vwap']:.1f})"),
                Check(f"چرخش مومنتوم ({tf_label})", True, "تقاطع Stoch" if st_cross else f"برگشت RSI(7) از {p['rsi_7']:.1f}"),
                Check(f"قدرت و فیلتر RSI ({tf_label})", True, f"ADX={r['adx']:.1f} | RSI={r['rsi']:.1f}"),
            ]
            return _build_index_signal(
                symbol_label=symbol_label,
                decimals=decimals,
                direction="BUY",
                live_price=live_price,
                bar_close=float(r["close"]),
                atr=atr,
                sl_mult=sl_mult,
                rr=rr,
                timeframe=f"{'4H + ' if require_4h else ''}H1 + {tf_label}",
                strategy_name=strat_name,
                candle_ts=str(ts_bar),
                win_prob=win_prob,
                checks=checks,
            )

    if bear_htf and r["close"] < r["open"] and r["rsi"] > 38.0 and r["close"] < r["vwap"]:
        touch = max(r["high"], p["high"]) >= r["ema_20"] - touch_atr_mult * atr
        st_cross = p["osc_k"] >= p["osc_d"] and r["osc_k"] < r["osc_d"] and r["osc_k"] > 45.0
        r7_turn = p["rsi_7"] > 62.0 and r["rsi_7"] < p["rsi_7"]
        if touch and (st_cross or r7_turn):
            checks = [
                Check("روند کلان", True, "4H+1H هم‌راستا" if require_4h else "EMA20 < EMA50 (1H)", 2.0),
                Check(f"پولبک EMA20 + VWAP ({tf_label})", True, f"واکنش به EMA20 زیر VWAP ({r['vwap']:.1f})"),
                Check(f"چرخش مومنتوم ({tf_label})", True, "تقاطع نزولی Stoch" if st_cross else f"برگشت RSI(7) از {p['rsi_7']:.1f}"),
                Check(f"قدرت و فیلتر RSI ({tf_label})", True, f"ADX={r['adx']:.1f} | RSI={r['rsi']:.1f}"),
            ]
            return _build_index_signal(
                symbol_label=symbol_label,
                decimals=decimals,
                direction="SELL",
                live_price=live_price,
                bar_close=float(r["close"]),
                atr=atr,
                sl_mult=sl_mult,
                rr=rr,
                timeframe=f"{'4H + ' if require_4h else ''}H1 + {tf_label}",
                strategy_name=strat_name,
                candle_ts=str(ts_bar),
                win_prob=win_prob,
                checks=checks,
            )

    return None


def scan_index_engines(
    symbol: str,
    df4h: Optional[pd.DataFrame],
    df1h: pd.DataFrame,
    df30m: pd.DataFrame,
    df15m: pd.DataFrame,
    df5m: pd.DataFrame,
    live_price: float,
    now_utc: Optional[datetime] = None,
    include_5m: bool = True,
) -> Tuple[List[TradingSignal], str, str]:
    key = normalize_index_symbol(symbol)
    prof = INDEX_PROFILES[key]
    display = str(prof["display"])
    decimals = int(prof["decimals"])  # type: ignore[arg-type]

    _, htf_text = get_index_htf_bias(df1h, symbol_label=display)
    candidates: List[TradingSignal] = []

    sig_30_pb = _check_index_vwap_pullback(
        df30m, df1h, df4h,
        live_price=live_price,
        symbol_label=display,
        decimals=decimals,
        tf_minutes=30,
        tf_label="30M",
        strat_name="پولبک روند + VWAP (30M)",
        sl_mult=1.5,
        rr=1.4,
        adx_min=18.0,
        sess_start_hm=9 * 60 + 30,
        sess_end_hm=15 * 60 + 30,
        touch_atr_mult=0.25,
        require_4h=False,
        win_prob=60.0 if key == "NAS100" else 57.0,
        now_utc=now_utc,
    )
    if sig_30_pb:
        candidates.append(sig_30_pb)

    if prof["enable_orb"]:
        sig_15_orb = _check_ny_orb30(
            df15m, df1h,
            live_price=live_price,
            symbol_label=display,
            decimals=decimals,
            now_utc=now_utc,
        )
        if sig_15_orb:
            candidates.append(sig_15_orb)

    if include_5m:
        sig_5_pb = _check_index_vwap_pullback(
            df5m, df1h, df4h,
            live_price=live_price,
            symbol_label=display,
            decimals=decimals,
            tf_minutes=5,
            tf_label="5M",
            strat_name="پولبک روند + VWAP (5M)",
            sl_mult=float(prof["pb5_sl_mult"]),  # type: ignore[arg-type]
            rr=1.4,
            adx_min=20.0,
            sess_start_hm=int(prof["pb5_sess_start_hm"]),  # type: ignore[arg-type]
            sess_end_hm=15 * 60 + 30,
            touch_atr_mult=0.35,
            require_4h=bool(prof["pb5_require_4h"]),
            win_prob=62.0,
            now_utc=now_utc,
        )
        if sig_5_pb:
            candidates.append(sig_5_pb)

    if candidates:
        reason = f"{len(candidates)} ستاپ {display} آماده"
    else:
        ref_utc = now_utc or datetime.now(timezone.utc)
        dt_ny = ref_utc.astimezone(NY_TZ)
        ny_hm = dt_ny.hour * 60 + dt_ny.minute
        if dt_ny.weekday() >= 5 or not (9 * 60 + 30 <= ny_hm < 15 * 60 + 30):
            reason = "خارج از سشن اصلی نیویورک (09:30-15:30 NY)"
        else:
            r1 = df1h.iloc[-2] if len(df1h) >= 2 else None
            r30 = df30m.iloc[-2] if len(df30m) >= 2 else None
            adx_1h = f"{r1['adx']:.1f}" if r1 is not None and not pd.isna(r1["adx"]) else "--"
            adx_30 = f"{r30['adx']:.1f}" if r30 is not None and not pd.isna(r30["adx"]) else "--"
            reason = f"منتظر پولبک VWAP/EMA20 یا شکست ORB (ADX 1H={adx_1h} | 30M={adx_30})"

    return candidates, htf_text, reason
