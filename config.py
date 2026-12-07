import os
from pathlib import Path
import pytz


def _load_dotenv(env_path: Path = Path(__file__).resolve().parent / ".env") -> None:
    """Load key=value pairs from local .env if present (without overriding env vars)."""
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and val:
                os.environ.setdefault(key, val)
    except OSError:
        pass


_load_dotenv()

# ===== Telegram =====
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
_raw_chats = os.getenv("TELEGRAM_CHAT_ID", "")
TELEGRAM_CHAT_IDS = list(dict.fromkeys([c.strip() for c in _raw_chats.split(",") if c.strip()]))
TELEGRAM_CHAT_ID = TELEGRAM_CHAT_IDS[0] if TELEGRAM_CHAT_IDS else ""


def validate_telegram_config() -> tuple[str, list[str]]:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN تنظیم نشده است! لطفاً آن را در .env یا GitHub Secrets تنظیم کنید.")
    if not TELEGRAM_CHAT_IDS:
        raise RuntimeError("TELEGRAM_CHAT_ID تنظیم نشده است! لطفاً در .env یا GitHub Secrets تنظیم کنید.")
    return TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_IDS


# ===== MongoDB Atlas =====
MONGODB_URI = os.getenv("MONGODB_URI", "").strip()
MONGODB_DB_NAME = os.getenv("MONGODB_DB_NAME", "indices_bot").strip() or "indices_bot"

# ===== US Indices (NAS100 & US30) =====
NAS100_SYMBOL = "OANDA:NAS100USD"
US30_SYMBOL = "OANDA:US30USD"
ENABLE_NAS100_SIGNALS = os.getenv("ENABLE_NAS100_SIGNALS", "false").strip().lower() in ("1", "true", "yes", "on")
ENABLE_US30_SIGNALS = os.getenv("ENABLE_US30_SIGNALS", "true").strip().lower() in ("1", "true", "yes", "on")

INDICES_DECIMALS = 1
INDICES_DEDUP_MINUTES = 30
NAS100_MAX_SPREAD_PTS = 3.5
US30_MAX_SPREAD_PTS = 6.0
INDICES_NEWS_BEFORE_MIN = 30
INDICES_NEWS_AFTER_MIN = 15

NAS100_STATE_FILE = "state_nas100.json"
US30_STATE_FILE = "state_us30.json"
META_STATE_FILE = "state_indices_meta.json"

# ===== Bitcoin (btcusd — 1H Liquidity Sweep + Exhaustion Reversal) =====
BTC_SYMBOL = "BINANCE:BTCUSDT"
ENABLE_BTC_SIGNALS = os.getenv("ENABLE_BTC_SIGNALS", "true").strip().lower() in ("1", "true", "yes", "on")
BTC_DECIMALS = 2
BTC_DEDUP_MINUTES = 60
BTC_MAX_SPREAD_PTS = 15.0     # Trendo btcusd normal ~$5; block entries if spread > $15
BTC_STOP_LEVEL_PTS = 10.0     # Trendo StopLevel >= 10.0
BTC_SWEEP_LOOKBACK = 48
BTC_ADX_MAX = 35.0
BTC_RSI_HIGH = 55.0
BTC_RSI_LOW = 45.0
BTC_VOL_MULT = 1.10
BTC_SL_ATR_MULT = 1.2
BTC_RR_RATIO = 1.15
BTC_ATR_PCT_MIN = 0.0015
BTC_UTC_START_HOUR = 7        # Closed 1H bar hour in [07..19] UTC
BTC_UTC_END_HOUR = 19
BTC_EOD_UTC_HOUR = 21         # Force intraday exit at 21:00 UTC before Swap=-25 & 21:59 UTC rollover
BTC_MAX_HOLD_HOURS = 12
BTC_LOT_SUGGESTED = 0.01
BTC_STATE_FILE = "state_btc.json"

# ===== Timezones =====
TEHRAN_TZ = pytz.timezone("Asia/Tehran")
NY_TZ = pytz.timezone("America/New_York")
SCAN_MINUTES = 5
