"""
Persistent signal history, 5m TP/SL/1R lifecycle evaluator (zero false pre-1R BE),
and NY-session daily / weekly performance stats in points (pts) and R.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from config import BTC_EOD_UTC_HOUR, BTC_MAX_HOLD_HOURS, NY_TZ, TEHRAN_TZ
from data.mongo_store import is_mongo_enabled, mongo_load_history, mongo_save_history

logger = logging.getLogger("tracker")
HISTORY_FILE = "indices_history.json"


def _atomic_json_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".idx_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _load_local_history() -> Optional[Dict[str, Any]]:
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("signals", [])
                data.setdefault("news", [])
                data.setdefault("news_updated_utc", "")
                data.setdefault("markets", {})
                return data
        except Exception as e:
            logger.warning(f"Failed to read {HISTORY_FILE}: {e}")
    return None


def load_history() -> Dict[str, Any]:
    if is_mongo_enabled():
        remote = mongo_load_history()
        if remote is not None:
            remote.setdefault("markets", {})
            return remote
        local_seed = _load_local_history()
        if local_seed is not None and (local_seed.get("signals") or local_seed.get("news")):
            if mongo_save_history(local_seed):
                logger.info(f"Migrated local {HISTORY_FILE} to MongoDB.")
            return local_seed

    local_data = _load_local_history()
    if local_data is not None:
        return local_data
    return {"signals": [], "news": [], "news_updated_utc": "", "markets": {}}


def save_history(history: Dict[str, Any]) -> None:
    try:
        _atomic_json_write(Path(HISTORY_FILE), history)
    except Exception as e:
        logger.warning(f"Failed to write {HISTORY_FILE}: {e}")
    if is_mongo_enabled():
        mongo_save_history(history)


def _to_naive_utc(ts: Any) -> Optional[pd.Timestamp]:
    try:
        t = pd.Timestamp(ts)
        if t.tzinfo is not None:
            t = t.tz_convert("UTC").tz_localize(None)
        return t
    except Exception:
        return None


def _replay_signal_bars(
    sub: pd.DataFrame,
    entry: float,
    sl: float,
    tp: float,
    direction: str,
    risk_dist: float,
    be_1r: float,
    initial_hit_1r: bool,
    initial_be_outcome: str,
    initial_outcome: str,
    max_fav_pts: float,
    max_adv_pts: float,
) -> tuple[str, str, bool, float, float]:
    outcome = initial_outcome
    be_outcome = initial_be_outcome
    hit_1r = initial_hit_1r

    for _, bar in sub.iterrows():
        hi = float(bar["high"])
        lo = float(bar["low"])
        if direction == "BUY":
            if be_outcome == "OPEN" and hit_1r and lo <= entry:
                be_outcome = "BE_HIT"
            if lo <= sl:
                max_adv_pts = max(max_adv_pts, risk_dist)
                outcome = "SL_HIT"
                if be_outcome == "OPEN":
                    be_outcome = "SL_HIT"
                break
            fav_price = min(hi, tp) if hi >= tp else hi
            if fav_price > entry:
                max_fav_pts = max(max_fav_pts, fav_price - entry)
            if lo < entry:
                max_adv_pts = max(max_adv_pts, entry - lo)
            if hi >= tp:
                outcome = "TP_HIT"
                if be_outcome == "OPEN":
                    be_outcome = "TP_HIT"
                break
            if risk_dist > 0 and hi >= be_1r:
                hit_1r = True
        elif direction == "SELL":
            if be_outcome == "OPEN" and hit_1r and hi >= entry:
                be_outcome = "BE_HIT"
            if hi >= sl:
                max_adv_pts = max(max_adv_pts, risk_dist)
                outcome = "SL_HIT"
                if be_outcome == "OPEN":
                    be_outcome = "SL_HIT"
                break
            fav_price = max(lo, tp) if lo <= tp else lo
            if fav_price < entry:
                max_fav_pts = max(max_fav_pts, entry - fav_price)
            if hi > entry:
                max_adv_pts = max(max_adv_pts, hi - entry)
            if lo <= tp:
                outcome = "TP_HIT"
                if be_outcome == "OPEN":
                    be_outcome = "TP_HIT"
                break
            if risk_dist > 0 and lo <= be_1r:
                hit_1r = True

    return outcome, be_outcome, hit_1r, max_fav_pts, max_adv_pts


def evaluate_open_signals(
    signals: List[dict],
    df5m: Optional[pd.DataFrame],
    active_symbol: str,
) -> List[dict]:
    """Check 5m OHLC candles since each signal to emit TP_HIT, SL_HIT, or BREAKEVEN_1R."""
    events: List[dict] = []
    if df5m is None or df5m.empty or not signals:
        return events

    df_eval = df5m.copy()
    df_eval["_utc"] = [_to_naive_utc(i) for i in df_eval.index]
    df_eval = df_eval.sort_values("_utc")

    for sig in signals:
        if sig.get("symbol") != active_symbol:
            continue
        if sig.get("auto_outcome") in ("TP_HIT", "SL_HIT", "TIME_EXIT"):
            sig.setdefault("be_outcome", sig["auto_outcome"])
            continue
        sig_utc = _to_naive_utc(sig.get("timestamp_utc"))
        if sig_utc is None:
            continue

        sub = df_eval[df_eval["_utc"] >= sig_utc]
        if sub.empty:
            continue
        covers_from_entry = sub.iloc[0]["_utc"] <= sig_utc + pd.Timedelta(minutes=10)

        is_btc = sig.get("symbol") == "BTCUSD"
        dec = int(sig.get("decimals", 2 if is_btc else 1))
        entry = float(sig.get("entry", 0.0))
        tp = float(sig["take_profit"])
        sl = float(sig["stop_loss"])
        direction = sig.get("direction", "")
        risk_dist = abs(entry - sl)
        be_1r = (entry + risk_dist) if direction == "BUY" else (entry - risk_dist)

        prev_auto = sig.get("auto_outcome", "OPEN")
        prev_be = sig.get("be_outcome", "OPEN")
        init_hit_1r = False if covers_from_entry else (bool(sig.get("alerted_1r", False)) or prev_be == "BE_HIT")
        init_be = "OPEN" if covers_from_entry else prev_be

        time_stop_ts: Optional[pd.Timestamp] = None
        if is_btc:
            eod_same_day = sig_utc.normalize() + pd.Timedelta(hours=BTC_EOD_UTC_HOUR)
            if sig_utc >= eod_same_day:
                eod_same_day += pd.Timedelta(days=1)
            max_hold_ts = sig_utc + pd.Timedelta(hours=BTC_MAX_HOLD_HOURS)
            time_stop_ts = min(eod_same_day, max_hold_ts)
            sub_before = sub[sub["_utc"] < time_stop_ts]
            sub_after = sub[sub["_utc"] >= time_stop_ts]
        else:
            sub_before = sub
            sub_after = sub.iloc[0:0]

        outcome, be_outcome, hit_1r, max_fav_pts, max_adv_pts = _replay_signal_bars(
            sub_before, entry, sl, tp, direction, risk_dist, be_1r,
            initial_hit_1r=init_hit_1r,
            initial_be_outcome=init_be,
            initial_outcome=prev_auto,
            max_fav_pts=float(sig.get("max_profit_pts") or 0.0),
            max_adv_pts=float(sig.get("max_dd_pts") or 0.0),
        )

        if outcome == "OPEN" and is_btc and not sub_after.empty:
            exit_bar = sub_after.iloc[0]
            exit_px = round(float(exit_bar["open"]), dec)
            outcome = "TIME_EXIT"
            be_outcome = "TIME_EXIT"
            sig["exit_price"] = exit_px

        sig["max_profit_pts"] = round(max_fav_pts, dec)
        sig["max_profit_r"] = round(max_fav_pts / risk_dist, 2) if risk_dist > 0 else 0.0
        sig["max_dd_pts"] = round(max_adv_pts, dec)
        sig["max_dd_r"] = round(max_adv_pts / risk_dist, 2) if risk_dist > 0 else 0.0
        sig["auto_outcome"] = outcome
        sig["be_outcome"] = be_outcome
        if outcome in ("TP_HIT", "SL_HIT", "TIME_EXIT"):
            events.append({"type": outcome, "signal": dict(sig)})
        elif hit_1r and not is_btc and not sig.get("alerted_1r"):
            sig["alerted_1r"] = True
            events.append({"type": "BREAKEVEN_1R", "signal": dict(sig)})

    return events


def make_signal_id(sig: Any, ts_utc_iso: str) -> str:
    sig_num = getattr(sig, "signal_num", None)
    num_part = f"#{sig_num}" if sig_num is not None else ""
    raw = f"{getattr(sig, 'symbol', '')}|{ts_utc_iso[:16]}|{num_part}|{sig.strategy_name}|{sig.direction}|{sig.entry}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _safe_float(val: Any, digits: int = 2) -> Optional[float]:
    try:
        if val is None or pd.isna(val):
            return None
        return round(float(val), digits)
    except Exception:
        return None


def extract_tf_snapshot(df: Optional[pd.DataFrame], price_decimals: int = 1) -> Dict[str, Any]:
    """Extract last-bar indicator values from an OHLCV DataFrame for dashboard telemetry."""
    if df is None or df.empty:
        return {}
    row = df.iloc[-1]
    return {
        "close": _safe_float(row.get("close"), price_decimals),
        "rsi": _safe_float(row.get("rsi"), 1),
        "rsi_7": _safe_float(row.get("rsi_7"), 1),
        "ema_20": _safe_float(row.get("ema_20"), price_decimals),
        "ema_50": _safe_float(row.get("ema_50"), price_decimals),
        "ema_200": _safe_float(row.get("ema_200"), price_decimals),
        "atr": _safe_float(row.get("atr"), price_decimals),
        "adx": _safe_float(row.get("adx"), 1),
        "osc_k": _safe_float(row.get("osc_k"), 1),
        "osc_d": _safe_float(row.get("osc_d"), 1),
        "bb_upper": _safe_float(row.get("bb_upper"), price_decimals),
        "bb_lower": _safe_float(row.get("bb_lower"), price_decimals),
        "vwap": _safe_float(row.get("vwap"), price_decimals),
    }


def build_market_snapshot(
    symbol: str,
    price: dict,
    price_decimals: int,
    htf_bias: str = "NEUTRAL",
    htf_text: str = "",
    reason_1h: str = "",
    risk_info: Optional[Dict[str, Any]] = None,
    df4h: Optional[pd.DataFrame] = None,
    df1h: Optional[pd.DataFrame] = None,
    df30m: Optional[pd.DataFrame] = None,
    df15m: Optional[pd.DataFrame] = None,
    df5m: Optional[pd.DataFrame] = None,
    indicators_1h_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build compact live snapshot dictionary compatible with trading_bot dashboard JSON."""
    risk = risk_info or {}
    spread_val = risk.get("spread") if risk.get("spread") is not None else price.get("spread_pts")
    return {
        "symbol": symbol,
        "decimals": price_decimals,
        "price": price.get("price"),
        "bid": price.get("bid"),
        "ask": price.get("ask"),
        "spread": spread_val,
        "spread_unit": risk.get("spread_unit", "$" if symbol == "BTCUSD" else "pts"),
        "spread_warning": risk.get("spread_warning", ""),
        "news_warning": risk.get("news_warning", ""),
        "change_24h": price.get("change_24h", 0.0),
        "source": price.get("source", symbol),
        "broker": "TRENDO",
        "htf_bias": htf_bias,
        "htf_text": htf_text,
        "reason_1h": reason_1h,
        "indicators_4h": extract_tf_snapshot(df4h, price_decimals),
        "indicators_1h": indicators_1h_override or extract_tf_snapshot(df1h, price_decimals),
        "indicators_30m": extract_tf_snapshot(df30m, price_decimals),
        "indicators_15m": extract_tf_snapshot(df15m, price_decimals),
        "indicators_5m": extract_tf_snapshot(df5m, price_decimals),
    }


def record_and_evaluate(
    symbol: str,
    df5m: Optional[pd.DataFrame],
    emitted_signals: Optional[List[Any]] = None,
    news_items: Optional[List[dict]] = None,
    market_snapshot: Optional[Dict[str, Any]] = None,
) -> List[dict]:
    """Persist emitted signals, update news/market cache, and evaluate open signals for `symbol`."""
    history = load_history()
    now_utc = datetime.now(timezone.utc)
    now_tehran = datetime.now(TEHRAN_TZ)
    ts_utc_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    ts_tehran_str = now_tehran.strftime("%Y-%m-%d %H:%M")

    signals: List[dict] = history.get("signals", [])
    existing_ids = {s.get("id") for s in signals}

    for sig in (emitted_signals or []):
        sig_id = make_signal_id(sig, ts_utc_iso)
        if sig_id in existing_ids:
            continue
        dec = int(getattr(sig, "decimals", 1))
        signals.insert(0, {
            "id": sig_id,
            "symbol": getattr(sig, "symbol", symbol),
            "decimals": dec,
            "signal_num": int(sig.signal_num) if getattr(sig, "signal_num", None) is not None else None,
            "timestamp_utc": ts_utc_iso,
            "timestamp_tehran": ts_tehran_str,
            "strategy_name": sig.strategy_name,
            "timeframe": sig.timeframe,
            "direction": sig.direction,
            "entry": round(float(sig.entry), dec),
            "stop_loss": round(float(sig.stop_loss), dec),
            "take_profit": round(float(sig.take_profit), dec),
            "rr_ratio": round(float(sig.rr_ratio), 2),
            "win_probability": round(float(sig.win_probability), 1),
            "auto_outcome": "OPEN",
        })
        existing_ids.add(sig_id)

    events = evaluate_open_signals(signals, df5m, active_symbol=symbol)
    history["signals"] = signals[:300]
    if news_items is not None:
        history["news"] = news_items
        history["news_updated_utc"] = ts_utc_iso
    if market_snapshot is not None:
        markets = history.setdefault("markets", {})
        if not isinstance(markets, dict):
            markets = {}
            history["markets"] = markets
        markets[symbol] = market_snapshot
    save_history(history)
    return events


def _parse_utc(ts_str: Any) -> Optional[datetime]:
    if not ts_str:
        return None
    try:
        dt = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def get_ny_session_window_utc(now: Optional[datetime] = None) -> Tuple[datetime, datetime, str, str]:
    """Return (ny_day_start_utc, now_utc, ny_date_key, ny_date_label) anchored to America/New_York."""
    ref = now or datetime.now(NY_TZ)
    if ref.tzinfo is None:
        ref = NY_TZ.localize(ref)
    else:
        ref = ref.astimezone(NY_TZ)
    start_ny = NY_TZ.localize(datetime(ref.year, ref.month, ref.day, 0, 0, 0))
    return (
        start_ny.astimezone(timezone.utc),
        ref.astimezone(timezone.utc),
        ref.strftime("%Y-%m-%d"),
        ref.strftime("%d %b %Y"),
    )


def get_week_window_utc(now_utc: Optional[datetime] = None) -> Tuple[datetime, datetime, str]:
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    week_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    iso_year, iso_week, _ = now.isocalendar()
    return week_start, now, f"{iso_year}-W{iso_week:02d}"


def compute_period_stats(
    signals: List[dict],
    start_utc: datetime,
    end_utc: datetime,
    symbol: Optional[str] = None,
    use_be_outcome: bool = True,
    exclude_symbols: Tuple[str, ...] = (),
    include_symbols: Optional[Tuple[str, ...]] = None,
) -> Dict[str, Any]:
    """Compute TP/SL/unknown counts, win rate, net points, and net R for one or all symbols."""
    period_sigs: List[dict] = []
    for s in signals:
        sym_s = s.get("symbol")
        if symbol is not None and sym_s != symbol:
            continue
        if symbol is None and sym_s in exclude_symbols:
            continue
        if symbol is None and include_symbols is not None and sym_s not in include_symbols:
            continue
        sig_dt = _parse_utc(s.get("timestamp_utc"))
        if sig_dt is None:
            continue
        if start_utc <= sig_dt <= end_utc:
            period_sigs.append(s)

    tp_count = sl_count = be_count = open_count = 0
    net_pts = 0.0
    net_r = 0.0

    for s in period_sigs:
        entry = float(s.get("entry", 0.0))
        sl = float(s.get("stop_loss", 0.0))
        tp = float(s.get("take_profit", 0.0))
        rr = float(s.get("rr_ratio", 0.0))
        raw_out = s.get("auto_outcome", "OPEN")
        out = s.get("be_outcome") if (use_be_outcome and s.get("be_outcome")) else raw_out
        tp_pts = abs(tp - entry)
        sl_pts = abs(entry - sl)

        if out == "TP_HIT":
            tp_count += 1
            net_pts += tp_pts
            net_r += rr if rr > 0 else (tp_pts / sl_pts if sl_pts > 0 else 1.4)
        elif out == "SL_HIT":
            sl_count += 1
            net_pts -= sl_pts
            net_r -= 1.0
        elif out == "TIME_EXIT":
            exit_px = float(s.get("exit_price", entry))
            direction = s.get("direction", "BUY")
            pnl_pts = (exit_px - entry) if direction == "BUY" else (entry - exit_px)
            pnl_r = (pnl_pts / sl_pts) if sl_pts > 0 else 0.0
            if pnl_pts > 0:
                tp_count += 1
            else:
                sl_count += 1
            net_pts += pnl_pts
            net_r += pnl_r
        elif out == "BE_HIT":
            be_count += 1
        else:
            open_count += 1

    decided = tp_count + sl_count
    win_rate = (tp_count / decided * 100.0) if decided > 0 else 0.0
    return {
        "symbol": symbol or "ALL",
        "total": len(period_sigs),
        "tp_count": tp_count,
        "sl_count": sl_count,
        "be_count": be_count,
        "open_count": open_count,
        "unknown_count": be_count + open_count,
        "win_rate": round(win_rate, 1),
        "net_pts": round(net_pts, 2 if symbol == "BTCUSD" else 1),
        "net_r": round(net_r, 2),
    }


def compute_daily_summary_bundle(
    signals: List[dict],
    symbols: Tuple[str, ...] = ("US30",),
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    start_utc, end_utc, ny_key, ny_label = get_ny_session_window_utc(now)
    idx_syms = tuple(sym for sym in symbols if sym != "BTCUSD")
    overall = compute_period_stats(
        signals,
        start_utc,
        end_utc,
        symbol=None,
        exclude_symbols=("BTCUSD",),
        include_symbols=idx_syms or None,
    )
    per_symbol = {sym: compute_period_stats(signals, start_utc, end_utc, symbol=sym) for sym in idx_syms}
    btc_stats = compute_period_stats(signals, start_utc, end_utc, symbol="BTCUSD")
    return {
        "session_date": ny_key,
        "date_label": ny_label,
        "header_label": " & ".join(idx_syms) or "US30",
        "overall": overall,
        "per_symbol": per_symbol,
        "btc": btc_stats,
    }


def compute_weekly_summary_bundle(
    signals: List[dict],
    symbols: Tuple[str, ...] = ("US30",),
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    week_start, now, week_key = get_week_window_utc(now_utc)
    idx_syms = tuple(sym for sym in symbols if sym != "BTCUSD")
    overall = compute_period_stats(
        signals,
        week_start,
        now,
        symbol=None,
        exclude_symbols=("BTCUSD",),
        include_symbols=idx_syms or None,
    )
    per_symbol = {sym: compute_period_stats(signals, week_start, now, symbol=sym) for sym in idx_syms}
    btc_stats = compute_period_stats(signals, week_start, now, symbol="BTCUSD")
    s_ny = week_start.astimezone(NY_TZ)
    e_ny = now.astimezone(NY_TZ)
    return {
        "week_key": week_key,
        "date_range_label": f"{s_ny.strftime('%d %b')} - {e_ny.strftime('%d %b %Y')}",
        "header_label": " & ".join(idx_syms) or "US30",
        "overall": overall,
        "per_symbol": per_symbol,
        "btc": btc_stats,
    }
