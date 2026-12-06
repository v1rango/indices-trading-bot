"""
Real-time NASDAQ-100 (NAS100) and Dow Jones 30 (US30) data fetcher.
Primary:  TradingView WebSocket (OANDA:NAS100USD / OANDA:US30USD with CFD fallbacks)
Fallback: TradingView HTTP CFD Scanner API.
"""
from __future__ import annotations

import json
import logging
import random
import re
import string
from typing import Dict, Optional, Tuple

import pandas as pd
import requests
import websocket

logger = logging.getLogger(__name__)

TV_WS_URL = "wss://data.tradingview.com/socket.io/websocket"
TV_ORIGIN = "https://www.tradingview.com"
TV_SCANNER_URL = "https://scanner.tradingview.com/cfd/scan"
TV_INTERVAL_MAP = {"5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "240"}

INDICES_SPECS: Dict[str, Dict[str, object]] = {
    "NAS100": {
        "display": "NAS100",
        "decimals": 1,
        "tv_symbols": (
            "OANDA:NAS100USD",
            "FOREXCOM:NSXUSD",
            "PEPPERSTONE:NAS100",
            "CAPITALCOM:US100",
        ),
    },
    "US30": {
        "display": "US30",
        "decimals": 1,
        "tv_symbols": (
            "OANDA:US30USD",
            "FOREXCOM:DJI",
            "PEPPERSTONE:US30",
            "CAPITALCOM:US30",
        ),
    },
}


def _tv_send(ws, func: str, args: list) -> None:
    msg = json.dumps({"m": func, "p": args}, separators=(",", ":"))
    ws.send(f"~m~{len(msg)}~m~{msg}")


def _tv_parse_frames(raw: str) -> list:
    frames = []
    for part in re.split(r"~m~\d+~m~", raw):
        if not part:
            continue
        try:
            frames.append(json.loads(part))
        except Exception:
            pass
    return frames


def _rand_id(prefix: str) -> str:
    return prefix + "_" + "".join(random.choices(string.ascii_lowercase, k=12))


def _resolve_index_spec(symbol_key: str) -> Dict[str, object]:
    key = symbol_key.upper().replace("/", "").replace("-", "")
    if key in ("NAS100", "NASDAQ", "US100", "USTEC", "NDX", "NAS100USD"):
        return INDICES_SPECS["NAS100"]
    if key in ("US30", "DOW", "DOWJONES", "DJ30", "DJI", "US30USD"):
        return INDICES_SPECS["US30"]
    raise ValueError(f"Unsupported index symbol: {symbol_key}")


def _fetch_tv_candles_for_symbols(
    tv_symbols: Tuple[str, ...],
    display: str,
    interval: str,
    bars: int = 350,
) -> pd.DataFrame:
    """Fetch OHLCV candles from TradingView WebSocket across fallback symbol tuples."""
    tv_tf = TV_INTERVAL_MAP.get(interval, "60")
    last_err: Optional[Exception] = None

    for tv_sym in tv_symbols:
        ws = None
        try:
            ws = websocket.create_connection(TV_WS_URL, origin=TV_ORIGIN, timeout=12)
            cs = _rand_id("cs")
            _tv_send(ws, "set_auth_token", ["unauthorized_user_token"])
            _tv_send(ws, "chart_create_session", [cs, ""])
            _tv_send(
                ws,
                "resolve_symbol",
                [cs, "sds_sym_1", "=" + json.dumps({"symbol": tv_sym, "adjustment": "splits"})],
            )
            req_bars = min(bars, 5000)
            _tv_send(ws, "create_series", [cs, "sds_1", "s1", "sds_sym_1", tv_tf, req_bars, ""])

            candles: Dict[int, tuple] = {}

            def _read_chunk(chunk_timeout: float = 12.0) -> None:
                ws.settimeout(chunk_timeout)
                for _ in range(80):
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        break
                    if "~h~" in raw:
                        ws.send(raw)
                        continue
                    done = False
                    for obj in _tv_parse_frames(raw):
                        m = obj.get("m")
                        if m == "timescale_update":
                            items = obj["p"][1].get("sds_1", {}).get("s", [])
                            for item in items:
                                v = item["v"]
                                candles[int(v[0])] = (
                                    float(v[1]),
                                    float(v[2]),
                                    float(v[3]),
                                    float(v[4]),
                                    max(float(v[5]), 1.0) if len(v) > 5 else 1.0,
                                )
                        elif m == "series_completed":
                            done = True
                        elif m in ("series_error", "symbol_error"):
                            raise ValueError(f"TradingView error for {tv_sym}: {obj}")
                    if done:
                        break

            _read_chunk(12.0)
            extra_steps = 0
            while len(candles) < bars and bars > 5000 and extra_steps < 3:
                prev_len = len(candles)
                _tv_send(ws, "request_more_data", [cs, "sds_1", min(5000, bars - len(candles) + 500)])
                _read_chunk(4.0)
                extra_steps += 1
                if len(candles) == prev_len:
                    break

            if len(candles) >= 50:
                rows = [
                    {
                        "timestamp": pd.to_datetime(ts, unit="s"),
                        "open": o,
                        "high": h,
                        "low": l,
                        "close": c,
                        "volume": vol,
                    }
                    for ts, (o, h, l, c, vol) in sorted(candles.items())
                ]
                df = pd.DataFrame(rows).set_index("timestamp").sort_index()
                df = df[~df.index.duplicated(keep="last")].dropna()
                if len(df) >= 50:
                    logger.info(f"Fetched {len(df)} {display} candles ({interval}) from {tv_sym}")
                    return df.tail(bars)
        except Exception as e:
            last_err = e
            logger.warning(f"TradingView {display} candles failed for {tv_sym} ({interval}): {e}")
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass

    raise RuntimeError(f"TradingView {display} candle fetch failed: {last_err}")


def _fetch_index_tv_candles(symbol_key: str, interval: str, bars: int = 350) -> pd.DataFrame:
    """Fetch index CFD OHLCV candles from TradingView WebSocket."""
    spec = _resolve_index_spec(symbol_key)
    return _fetch_tv_candles_for_symbols(
        spec["tv_symbols"],  # type: ignore[arg-type]
        str(spec["display"]),
        interval,
        bars=bars,
    )


def get_index_candles(symbol_key: str, interval: str, limit: int = 350) -> pd.DataFrame:
    return _fetch_index_tv_candles(symbol_key, interval, limit)


def _get_index_tv_ws_quote(spec: Dict[str, object]) -> Optional[Dict]:
    tv_symbols: Tuple[str, ...] = spec["tv_symbols"]  # type: ignore[assignment]
    decimals: int = int(spec["decimals"])  # type: ignore[arg-type]
    ws = None
    try:
        ws = websocket.create_connection(TV_WS_URL, origin=TV_ORIGIN, timeout=8)
        qs = _rand_id("qs")
        _tv_send(ws, "set_auth_token", ["unauthorized_user_token"])
        _tv_send(ws, "quote_create_session", [qs])
        _tv_send(ws, "quote_add_symbols", [qs, *tv_symbols[:2]])

        quotes: Dict[str, dict] = {}
        primary = tv_symbols[0]
        for _ in range(25):
            raw = ws.recv()
            if "~h~" in raw:
                ws.send(raw)
                continue
            for obj in _tv_parse_frames(raw):
                if obj.get("m") == "qsd":
                    sym = obj["p"][1].get("n")
                    vals = obj["p"][1].get("v", {})
                    if sym:
                        quotes.setdefault(sym, {}).update(vals)
            pq = quotes.get(primary, {})
            if "lp" in pq and "bid" in pq and "ask" in pq:
                break

        q = next((quotes.get(s) for s in tv_symbols[:2] if quotes.get(s, {}).get("lp")), None)
        if q and q.get("lp"):
            price = float(q["lp"])
            chp = float(q.get("chp", 0.0))
            return {
                "price": round(price, decimals),
                "change_24h": round(chp, 2),
                "bid": round(float(q.get("bid", price)), decimals),
                "ask": round(float(q.get("ask", price)), decimals),
                "source": q.get("original_name", primary),
            }
    except Exception as e:
        logger.warning(f"TV WS {spec['display']} quote failed: {e}")
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
    return None


def _get_index_tv_scanner_quote(spec: Dict[str, object]) -> Optional[Dict]:
    tv_symbols: Tuple[str, ...] = spec["tv_symbols"]  # type: ignore[assignment]
    decimals: int = int(spec["decimals"])  # type: ignore[arg-type]
    try:
        r = requests.post(
            TV_SCANNER_URL,
            json={"symbols": {"tickers": list(tv_symbols)}, "columns": ["close", "change", "bid", "ask"]},
            timeout=6,
        )
        r.raise_for_status()
        rows = r.json().get("data", [])
        if rows:
            d = rows[0]["d"]
            price = float(d[0])
            out = {
                "price": round(price, decimals),
                "change_24h": round(float(d[1] or 0.0), 2),
                "source": rows[0]["s"],
            }
            if len(d) >= 4 and d[2] is not None and d[3] is not None:
                out["bid"] = round(float(d[2]), decimals)
                out["ask"] = round(float(d[3]), decimals)
            return out
    except Exception as e:
        logger.warning(f"TV CFD Scanner {spec['display']} quote failed: {e}")
    return None


def get_index_price(symbol_key: str) -> dict:
    """Get real-time CFD quote for NAS100 or US30."""
    spec = _resolve_index_spec(symbol_key)
    res = _get_index_tv_ws_quote(spec)
    if res and res["price"] > 0:
        return res
    res_scan = _get_index_tv_scanner_quote(spec)
    if res_scan and res_scan["price"] > 0:
        return res_scan
    raise RuntimeError(f"All real-time {spec['display']} quote feeds failed.")
