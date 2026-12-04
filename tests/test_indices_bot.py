from datetime import datetime, timezone
from unittest.mock import MagicMock

import numpy as np
import pandas as pd

import config
from bot.formatter import (
    format_lifecycle_event,
    format_signal,
    format_sleep_message,
    format_weekly_report,
)
from bot.telegram_bot import TelegramBot, redact_secrets
from data import tracker
import scan_once
from strategies.indicators import calculate_indicators
from strategies.indices_engine import scan_index_engines
from strategies.risk_guard import assess_index_risk
from strategies.scan_runner import run_index_scan
from strategies.signals import Check, TradingSignal
from strategies.state import load_state, save_state


def _make_index_df(rows: int, freq: str, start_utc: str, base: float, step: float) -> pd.DataFrame:
    idx = pd.date_range(start_utc, periods=rows, freq=freq, tz="UTC")
    closes = [base + i * step for i in range(rows)]
    opens = [c - step * 0.4 for c in closes]
    highs = [max(o, c) + 6.0 for o, c in zip(opens, closes)]
    lows = [min(o, c) - 6.0 for o, c in zip(opens, closes)]
    df = pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": [1000.0] * rows},
        index=idx,
    )
    df = calculate_indicators(df)
    df.index = df.index.tz_convert("UTC").tz_localize(None)
    return df


def test_indices_engines_orb_and_pullback():
    df4h = _make_index_df(220, "4h", "2026-10-01 00:00:00", base=25000.0, step=10.0)
    df1h = _make_index_df(220, "1h", "2026-11-20 00:00:00", base=26000.0, step=5.0)
    df30 = _make_index_df(80, "30min", "2026-12-01 00:00:00", base=27000.0, step=4.0)

    idx15 = pd.date_range("2026-12-03 05:00:00", periods=45, freq="15min")
    df15 = pd.DataFrame(
        {
            "open": [27300.0] * 45,
            "high": [27320.0] * 45,
            "low": [27290.0] * 45,
            "close": [27310.0] * 45,
            "atr": [30.0] * 45,
            "adx": [25.0] * 45,
            "vwap": [27305.0] * 45,
            "ema_20": [27300.0] * 45,
            "rsi": [55.0] * 45,
            "rsi_7": [55.0] * 45,
            "osc_k": [60.0] * 45,
            "osc_d": [55.0] * 45,
        },
        index=idx15,
    )
    # 09:30-10:00 NY EST = 14:30-15:00 UTC -> ORB high=27330, low=27285
    df15.loc["2026-12-03 14:30:00", ["high", "low"]] = [27330.0, 27285.0]
    df15.loc["2026-12-03 14:45:00", ["high", "low"]] = [27325.0, 27290.0]
    # Break bar at 15:15 UTC (10:15 NY) closed at iloc[-2]
    t_b1 = pd.Timestamp("2026-12-03 15:00:00")
    t_b2 = pd.Timestamp("2026-12-03 15:15:00")
    t_b3 = pd.Timestamp("2026-12-03 15:30:00")
    df15 = df15[df15.index < t_b1]
    extra = pd.DataFrame(
        {
            "open": [27315.0, 27328.0, 27345.0],
            "high": [27329.0, 27350.0, 27355.0],
            "low": [27310.0, 27326.0, 27340.0],
            "close": [27325.0, 27345.0, 27350.0],
            "atr": [30.0, 30.0, 30.0],
            "adx": [25.0, 26.0, 26.0],
            "vwap": [27310.0, 27315.0, 27320.0],
            "ema_20": [27305.0, 27310.0, 27315.0],
            "rsi": [56.0, 58.0, 59.0],
            "rsi_7": [56.0, 62.0, 63.0],
            "osc_k": [50.0, 65.0, 68.0],
            "osc_d": [52.0, 58.0, 60.0],
        },
        index=[t_b1, t_b2, t_b3],
    )
    df15 = pd.concat([df15, extra])

    df5 = _make_index_df(60, "5min", "2026-12-03 11:00:00", base=27300.0, step=1.0)
    now_eval = datetime(2026, 12, 3, 15, 32, tzinfo=timezone.utc)
    cands, _, _ = scan_index_engines("NAS100", df4h, df1h, df30, df15, df5, live_price=27346.0, now_utc=now_eval)
    assert any("ORB" in c.strategy_name and c.symbol == "NAS100" and c.decimals == 1 for c in cands)


def test_risk_guard_and_minimal_pts_formatting():
    now_utc = datetime(2026, 12, 3, 13, 15, tzinfo=timezone.utc)
    risk = assess_index_risk(
        {"price": 27612.3, "bid": 27610.0, "ask": 27615.0},  # spread = 5.0 > 3.5
        [{"title": "Non-Farm Employment Change", "country": "USD", "impact": "High", "date_utc": "2026-12-03T13:30:00Z", "tehran_time": "17:00"}],
        now_utc=now_utc,
        max_spread_pts=3.5,
    )
    assert risk["blocked"] is True
    assert "اسپرد بالا" in risk["spread_warning"]
    assert "Non-Farm Employment Change" in risk["news_warning"]

    sig = TradingSignal(
        direction="BUY",
        entry=27612.3,
        stop_loss=27550.3,
        take_profit=27699.1,
        rr_ratio=1.4,
        win_probability=62.0,
        checks=[Check("Trend", True, "ok")],
        signal_num=4,
        symbol="NAS100",
        decimals=1,
    )
    msg = format_signal(sig, {"price": 27612.3})
    assert "🚨 سیگنال معاملاتی جدید 🥶" in msg
    assert "NAS100 | سیگنال #4" in msg
    assert "+86.8 pts" in msg
    assert "-62.0 pts" in msg
    assert "$" not in msg  # Index prices never get '$'

    assert format_lifecycle_event({"type": "TP_HIT", "signal": {"signal_num": 4, "symbol": "NAS100"}}) == "📊 سیگنال #4 | NAS100\nتارگت خوردیم✅💲"
    assert format_lifecycle_event({"type": "SL_HIT", "signal": {"signal_num": 4, "symbol": "US30"}}) == "📊 سیگنال #4 | US30\nاستاپ خورد❌"

    be = format_lifecycle_event({
        "type": "BREAKEVEN_1R",
        "signal": {"signal_num": 4, "symbol": "US30", "decimals": 1, "direction": "SELL", "entry": 51160.4, "take_profit": 51060.4},
    })
    assert "🛡️ هشدار ریسک‌فری | +1R" in be
    assert "📉 موقعیت: SELL" in be
    assert "51,160.4" in be


def test_tracker_pre_1r_pullback_no_false_be_and_ny_auto_dedup(monkeypatch, tmp_path):
    hist_path = tmp_path / "indices_history.json"
    meta_path = tmp_path / "state_indices_meta.json"
    monkeypatch.setattr(tracker, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(scan_once, "META_STATE_FILE", str(meta_path))
    monkeypatch.setattr(config, "META_STATE_FILE", str(meta_path))

    # Signal dips against SELL before hitting +1R, then hits TP -> must stay TP_HIT (not BE_HIT)
    idx2 = pd.DatetimeIndex(["2026-12-03 15:00:00", "2026-12-03 15:10:00"])
    df_1r = pd.DataFrame(
        {"open": [27500.0, 27460.0], "high": [27515.0, 27465.0], "low": [27490.0, 27440.0], "close": [27495.0, 27445.0]},
        index=idx2,
    )
    sigs = [
        {
            "id": "idx_sig_1",
            "symbol": "NAS100",
            "decimals": 1,
            "signal_num": 1,
            "timestamp_utc": "2026-12-03T15:00:00Z",
            "direction": "SELL",
            "entry": 27500.0,
            "stop_loss": 27550.0,
            "take_profit": 27430.0,
            "rr_ratio": 1.4,
            "auto_outcome": "OPEN",
        }
    ]
    evs1 = tracker.evaluate_open_signals(sigs, df_1r, active_symbol="NAS100")
    assert [e["type"] for e in evs1] == ["BREAKEVEN_1R"]

    idx3 = pd.DatetimeIndex(["2026-12-03 15:00:00", "2026-12-03 15:10:00", "2026-12-03 15:20:00"])
    df_tp = pd.DataFrame(
        {
            "open": [27500.0, 27460.0, 27445.0],
            "high": [27515.0, 27465.0, 27450.0],
            "low": [27490.0, 27440.0, 27425.0],
            "close": [27495.0, 27445.0, 27428.0],
        },
        index=idx3,
    )
    evs2 = tracker.evaluate_open_signals(sigs, df_tp, active_symbol="NAS100")
    assert [e["type"] for e in evs2] == ["TP_HIT"]
    assert sigs[0]["be_outcome"] == "TP_HIT"

    # Daily + Weekly bundle & NY EOD dedup on Friday 16:05 NY
    sigs.append({
        "id": "idx_sig_2",
        "symbol": "US30",
        "decimals": 1,
        "signal_num": 1,
        "timestamp_utc": "2026-12-04T15:00:00Z",
        "direction": "BUY",
        "entry": 51000.0,
        "stop_loss": 50900.0,
        "take_profit": 51140.0,
        "rr_ratio": 1.4,
        "auto_outcome": "OPEN",
        "be_outcome": "OPEN",
    })
    tracker.save_history({"signals": sigs, "news": []})

    monkeypatch.setattr(scan_once, "get_index_candles", lambda sym, iv, lim=400: pd.DataFrame())
    monkeypatch.setattr(scan_once, "get_index_price", lambda sym: {"price": 27600.0 if sym == "NAS100" else 51100.0})

    sent = []
    bot = MagicMock(spec=TelegramBot)
    bot.get_main_keyboard.return_value = {}
    bot.send_message.side_effect = lambda text, **kw: sent.append(text) or True

    fri_1605_ny = config.NY_TZ.localize(datetime(2026, 12, 4, 16, 5))
    scan_once._run_auto_mode(bot, now=fri_1605_ny)
    assert len(sent) == 2  # EOD + Weekly
    assert "04 Dec 2026" in sent[0]
    assert "وضعیت نامعلوم: 1" in sent[0]
    assert "NAS100 & US30" in sent[1]

    # Second call 5 min later does NOT duplicate
    scan_once._run_auto_mode(bot, now=config.NY_TZ.localize(datetime(2026, 12, 4, 16, 10)))
    assert len(sent) == 2

    # Secret redaction masks both TG token and MongoDB URI
    masked = redact_secrets("err bot9268873445:ABC_123 mongodb+srv://user:secret@host.net/", "9268873445:ABC_123")
    assert "secret" not in masked and "ABC_123" not in masked
