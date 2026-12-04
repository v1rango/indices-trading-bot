"""
Technical indicators for US Indices analysis (EMA, RSI, Stochastic, ATR, ADX, Daily VWAP).
"""
import pandas as pd
from ta.momentum import RSIIndicator, StochasticOscillator, StochRSIIndicator
from ta.trend import ADXIndicator, EMAIndicator
from ta.volatility import AverageTrueRange


def calculate_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    c = df["close"]
    h = df["high"]
    l = df["low"]

    df["ema_20"] = EMAIndicator(c, window=20).ema_indicator()
    df["ema_50"] = EMAIndicator(c, window=50).ema_indicator()
    df["ema_200"] = EMAIndicator(c, window=200).ema_indicator()

    df["rsi"] = RSIIndicator(c, window=14).rsi()
    df["rsi_7"] = RSIIndicator(c, window=7).rsi()

    stoch_rsi = StochRSIIndicator(c, window=14, smooth1=3, smooth2=3)
    df["stoch_k"] = stoch_rsi.stochrsi_k()
    df["stoch_d"] = stoch_rsi.stochrsi_d()

    osc = StochasticOscillator(h, l, c, window=14, smooth_window=3)
    df["osc_k"] = osc.stoch()
    df["osc_d"] = osc.stoch_signal()

    df["atr"] = AverageTrueRange(h, l, c, window=14).average_true_range()

    adx = ADXIndicator(h, l, c, window=14)
    df["adx"] = adx.adx()

    if "volume" in df.columns:
        vol = df["volume"].fillna(0.0).clip(lower=1.0)
    else:
        vol = pd.Series(1.0, index=df.index)
    tp = (h + l + c) / 3.0
    if isinstance(df.index, pd.DatetimeIndex):
        idx_utc = df.index.tz_convert("UTC") if df.index.tz is not None else df.index
        day_key = idx_utc.date
        pv = (tp * vol).groupby(day_key).cumsum()
        vv = vol.groupby(day_key).cumsum()
    else:
        pv = (tp * vol).cumsum()
        vv = vol.cumsum()
    df["vwap"] = pv / vv
    return df
