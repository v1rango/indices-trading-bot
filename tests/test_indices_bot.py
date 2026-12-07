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

    monkeypatch.setattr(scan_once, "ENABLE_NAS100_SIGNALS", True)
    monkeypatch.setattr(scan_once, "ENABLE_BTC_SIGNALS", False)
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


def _make_btc_1h_sweep_df(direction: str = "SELL") -> pd.DataFrame:
    """Build 215 synthetic 1H BTC bars ending on closed sweep bar iloc[-2] at Thu 14:00 UTC."""
    n = 215
    # End forming bar at Thu 2026-12-03 15:00 UTC -> closed bar iloc[-2] at Thu 14:00 UTC
    idx = pd.date_range(end="2026-12-03 15:00:00", periods=n, freq="1h")
    rows = []
    # Mild oscillating sideways/balanced range keeps ADX <= 35 and builds neutral RSI
    for i in range(n):
        wave = 180.0 * np.sin(i * 0.45)
        drift = (i - 160) * 1.5 if (direction == "SELL" and i >= n - 12) else ((160 - i) * 1.5 if (direction == "BUY" and i >= n - 12) else 0.0)
        c = 50000.0 + wave + drift
        o = c - (30.0 if i % 2 == 0 else -30.0)
        h = max(o, c) + 120.0
        l = min(o, c) - 120.0
        v = 1000.0
        rows.append([o, h, l, c, v])

    df = pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=idx)
    prev_48 = df.iloc[-50:-2]
    if direction == "SELL":
        # Push RSI > 55 via modest 4-bar climb, then sweep prev_48 high and close bearish inside
        for k, off in enumerate([-5, -4, -3]):
            df.iloc[off, df.columns.get_loc("open")] = 50050.0 + k * 60.0
            df.iloc[off, df.columns.get_loc("close")] = 50120.0 + k * 60.0
            df.iloc[off, df.columns.get_loc("high")] = 50160.0 + k * 60.0
            df.iloc[off, df.columns.get_loc("low")] = 50020.0 + k * 60.0
        prev_hi = float(df.iloc[-50:-2]["high"].max())
        df.iloc[-2, df.columns.get_loc("open")] = prev_hi - 30.0
        df.iloc[-2, df.columns.get_loc("high")] = prev_hi + 160.0
        df.iloc[-2, df.columns.get_loc("low")] = prev_hi - 190.0
        df.iloc[-2, df.columns.get_loc("close")] = prev_hi - 140.0
        df.iloc[-2, df.columns.get_loc("volume")] = 1600.0
    else:
        for k, off in enumerate([-5, -4, -3]):
            df.iloc[off, df.columns.get_loc("open")] = 49950.0 - k * 60.0
            df.iloc[off, df.columns.get_loc("close")] = 49880.0 - k * 60.0
            df.iloc[off, df.columns.get_loc("high")] = 49980.0 - k * 60.0
            df.iloc[off, df.columns.get_loc("low")] = 49840.0 - k * 60.0
        prev_lo = float(df.iloc[-50:-2]["low"].min())
        df.iloc[-2, df.columns.get_loc("open")] = prev_lo + 30.0
        df.iloc[-2, df.columns.get_loc("low")] = prev_lo - 160.0
        df.iloc[-2, df.columns.get_loc("high")] = prev_lo + 190.0
        df.iloc[-2, df.columns.get_loc("close")] = prev_lo + 140.0
        df.iloc[-2, df.columns.get_loc("volume")] = 1600.0
    return df


def test_btc_liquidity_sweep_buy_and_sell_engine():
    from strategies.btc_engine import scan_btc_sweep_engine

    df_sell = _make_btc_1h_sweep_df("SELL")
    now_eval = datetime(2026, 12, 3, 15, 5, tzinfo=timezone.utc)
    close_s = float(df_sell.iloc[-2]["close"])
    sigs_s, _, reason_s = scan_btc_sweep_engine(
        df_sell, live_price=close_s, now_utc=now_eval, bid_price=close_s - 2.5, ask_price=close_s + 2.5
    )
    assert len(sigs_s) == 1, f"Expected BTC SELL signal, got none ({reason_s})"
    ss = sigs_s[0]
    assert ss.symbol == "BTCUSD"
    assert ss.direction == "SELL"
    assert ss.entry == round(close_s - 2.5, 2)
    assert ss.rr_ratio == 1.15
    assert (ss.stop_loss - ss.entry) >= 10.0

    df_buy = _make_btc_1h_sweep_df("BUY")
    close_b = float(df_buy.iloc[-2]["close"])
    sigs_b, _, reason_b = scan_btc_sweep_engine(
        df_buy, live_price=close_b, now_utc=now_eval, bid_price=close_b - 2.5, ask_price=close_b + 2.5
    )
    assert len(sigs_b) == 1, f"Expected BTC BUY signal, got none ({reason_b})"
    sb = sigs_b[0]
    assert sb.direction == "BUY"
    assert sb.entry == round(close_b + 2.5, 2)
    assert (sb.entry - sb.stop_loss) >= 10.0

    # Weekend bar rejected
    df_wknd = df_buy.copy()
    df_wknd.index = pd.date_range(end="2026-12-06 15:00:00", periods=len(df_wknd), freq="1h")
    sigs_wk, _, _ = scan_btc_sweep_engine(
        df_wknd, live_price=close_b, now_utc=datetime(2026, 12, 6, 15, 5, tzinfo=timezone.utc)
    )
    assert sigs_wk == []


def test_btc_pre_rollover_time_exit_and_report_isolation():
    # BTCUSD hits +1R without emitting noisy BREAKEVEN_1R, then triggers TIME_EXIT at 21:00 UTC
    sigs = [
        {
            "id": "btc_1",
            "symbol": "BTCUSD",
            "decimals": 2,
            "signal_num": 1,
            "timestamp_utc": "2026-12-03T15:00:00Z",
            "direction": "BUY",
            "entry": 50000.0,
            "stop_loss": 49700.0,
            "take_profit": 50345.0,
            "rr_ratio": 1.15,
            "auto_outcome": "OPEN",
        },
        {
            "id": "us30_1",
            "symbol": "US30",
            "decimals": 1,
            "signal_num": 1,
            "timestamp_utc": "2026-12-03T15:00:00Z",
            "direction": "BUY",
            "entry": 51000.0,
            "stop_loss": 50950.0,
            "take_profit": 51070.0,
            "rr_ratio": 1.4,
            "auto_outcome": "TP_HIT",
            "be_outcome": "TP_HIT",
        },
    ]
    idx5 = pd.DatetimeIndex(["2026-12-03 15:05:00", "2026-12-03 20:55:00", "2026-12-03 21:00:00"])
    df5 = pd.DataFrame(
        {
            "open": [50010.0, 50310.0, 50220.0],
            "high": [50320.0, 50325.0, 50240.0],  # +1R touched (50300), TP (50345) not touched
            "low": [49980.0, 50200.0, 50200.0],
            "close": [50310.0, 50220.0, 50230.0],
        },
        index=idx5,
    )
    evs = tracker.evaluate_open_signals(sigs, df5, active_symbol="BTCUSD")
    assert [e["type"] for e in evs] == ["TIME_EXIT"]
    assert sigs[0]["auto_outcome"] == "TIME_EXIT"
    assert sigs[0]["exit_price"] == 50220.0

    exit_msg = format_lifecycle_event(evs[0])
    assert "پیش از رول‌اور" in exit_msg
    assert "+220.00 pts" in exit_msg

    # Daily & weekly bundles isolate BTCUSD from US30 overall stats
    daily_b = tracker.compute_daily_summary_bundle(sigs, now=config.NY_TZ.localize(datetime(2026, 12, 3, 16, 0)))
    assert daily_b["overall"]["total"] == 1
    assert daily_b["overall"]["net_pts"] == 70.0  # US30 only
    assert daily_b["btc"]["total"] == 1
    assert daily_b["btc"]["net_pts"] == 220.0

    sleep_txt = format_sleep_message(daily_b, {"US30": {"price": 51070.0}, "BTCUSD": {"price": 50220.0}})
    assert "🪙 بخش مجزا | BTCUSD" in sleep_txt
    assert "0.01 lot: +2.20$" in sleep_txt

    weekly_b = tracker.compute_weekly_summary_bundle(sigs, now_utc=datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc))
    weekly_txt = format_weekly_report(weekly_b)
    assert "🪙 بخش مجزا | BTCUSD" in weekly_txt


def test_run_btc_scan_single_open_limit_and_state_file(monkeypatch, tmp_path):
    from strategies.scan_runner import run_btc_scan

    btc_state = tmp_path / "state_btc.json"
    hist_path = tmp_path / "indices_history.json"
    hist_path.write_text('{"signals": [], "news": []}', encoding="utf-8")

    df1h = _make_btc_1h_sweep_df("SELL")
    close_s = float(df1h.iloc[-2]["close"])
    now_eval = datetime(2026, 12, 3, 15, 5, tzinfo=timezone.utc)

    import strategies.scan_runner as sr
    monkeypatch.setattr(sr, "ENABLE_BTC_SIGNALS", True)
    monkeypatch.setattr(sr, "BTC_STATE_FILE", str(btc_state))
    monkeypatch.setattr(tracker, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(sr, "get_btc_candles", lambda iv, lim=350: df1h if iv == "1h" else pd.DataFrame())
    monkeypatch.setattr(sr, "get_btc_price", lambda: {"price": close_s, "bid": close_s - 2.5, "ask": close_s + 2.5, "source": "TEST"})
    monkeypatch.setattr(sr, "fetch_usd_calendar", lambda cached=None: [])

    sent = []
    bot = MagicMock(spec=TelegramBot)
    bot.get_main_keyboard.return_value = {}
    bot.get_scan_inline_keyboard.return_value = {}
    bot.send_message.side_effect = lambda text, **kw: sent.append(text) or True

    run_btc_scan(bot, is_manual=False, now=now_eval)
    assert len(sent) == 1
    assert "BTCUSD | سیگنال #1" in sent[0]
    assert "0.01 لات" in sent[0]
    assert load_state(str(btc_state))["last_signal_num"] == 1

    # Second scan 1 hour later while trade is still OPEN must NOT stack another position
    run_btc_scan(bot, is_manual=False, now=now_eval)
    assert len(sent) == 1


def test_nas100_disabled_by_default_runs_only_us30_and_btc(monkeypatch, tmp_path):
    assert config.ENABLE_NAS100_SIGNALS is False
    assert config.ENABLE_US30_SIGNALS is True
    assert config.ENABLE_BTC_SIGNALS is True
    assert scan_once._active_symbols() == ("US30",)

    kb_texts = [btn["text"] for row in TelegramBot("123:ABC", ["1"]).get_main_keyboard()["keyboard"] for btn in row]
    assert "🔍 اسکن US30" in kb_texts
    assert "🔍 اسکن BTCUSD" in kb_texts
    assert "🔍 اسکن NAS100" not in kb_texts

    scanned = []
    monkeypatch.setattr(scan_once, "load_state", lambda p: {"last_sleep_date": "", "last_weekly_report_week": ""})
    monkeypatch.setattr(scan_once, "run_index_scan", lambda sym, bot, **kw: scanned.append(sym))
    monkeypatch.setattr(scan_once, "run_btc_scan", lambda bot, **kw: scanned.append("BTCUSD"))

    bot = MagicMock(spec=TelegramBot)
    thu_1000_ny = config.NY_TZ.localize(datetime(2026, 12, 3, 10, 0))  # 15:00 UTC -> active for both US30 & BTCUSD
    scan_once._run_auto_mode(bot, now=thu_1000_ny)
    assert scanned == ["BTCUSD", "US30"]


def test_purge_retired_nas100_mongodb_records():
    from data import mongo_store

    fake_signals_col = MagicMock()
    fake_signals_col.delete_many.return_value = MagicMock(deleted_count=4)
    fake_state_col = MagicMock()
    fake_state_col.delete_many.return_value = MagicMock(deleted_count=1)
    fake_meta_col = MagicMock()
    fake_meta_col.find_one.return_value = None
    fake_db = {
        "signals": fake_signals_col,
        "bot_state": fake_state_col,
        "dashboard_meta": fake_meta_col,
    }
    mongo_store._purge_retired_nas100(fake_db)
    fake_signals_col.delete_many.assert_called_once_with({"symbol": "NAS100"})
    fake_state_col.delete_many.assert_called_once_with({"_id": "state_nas100.json"})
    assert fake_meta_col.update_one.call_count == 2

    fake_signals_col.reset_mock()
    fake_meta_col.reset_mock()
    mongo_store._purge_pre_launch_signals(fake_db)
    fake_signals_col.delete_many.assert_called_once_with({"timestamp_utc": {"$lt": mongo_store.LAUNCH_CUTOFF_UTC}})
    fake_meta_col.update_one.assert_called_once()


