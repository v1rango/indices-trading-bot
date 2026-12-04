"""
USD High & Medium Impact Economic Calendar fetcher (ForexFactory JSON).
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import List, Optional

import requests

from config import TEHRAN_TZ

logger = logging.getLogger("news")
FF_CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


def fetch_usd_calendar(existing_news: Optional[List[dict]] = None) -> List[dict]:
    """Fetch weekly USD High/Medium calendar events with cached fallback."""
    now_tehran = datetime.now(TEHRAN_TZ)
    today_tehran = now_tehran.strftime("%Y-%m-%d")

    try:
        r = requests.get(
            FF_CALENDAR_URL,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        r.raise_for_status()
        raw_events = r.json()
        if not isinstance(raw_events, list):
            raise ValueError("Unexpected calendar payload")

        parsed: List[dict] = []
        for ev in raw_events:
            country = str(ev.get("country", "")).upper()
            impact = str(ev.get("impact", "")).strip()
            if country != "USD" or impact not in ("High", "Medium"):
                continue

            date_raw = ev.get("date", "")
            tehran_time = "--:--"
            tehran_date = ""
            iso_utc = ""
            is_past = False
            is_today = False

            if date_raw:
                try:
                    dt = datetime.fromisoformat(str(date_raw))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    dt_tehran = dt.astimezone(TEHRAN_TZ)
                    tehran_time = dt_tehran.strftime("%H:%M")
                    tehran_date = dt_tehran.strftime("%Y-%m-%d")
                    iso_utc = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    is_today = tehran_date == today_tehran
                    is_past = dt_tehran < now_tehran
                except Exception:
                    pass

            parsed.append({
                "title": str(ev.get("title", "")).strip(),
                "country": country,
                "impact": impact,
                "date_utc": iso_utc,
                "tehran_date": tehran_date,
                "tehran_time": tehran_time,
                "is_today": is_today,
                "is_past": is_past,
                "forecast": str(ev.get("forecast") or "").strip(),
                "previous": str(ev.get("previous") or "").strip(),
            })

        parsed.sort(key=lambda x: x.get("date_utc") or "")
        return parsed
    except Exception as e:
        logger.warning(f"Economic calendar fetch failed (using cached): {e}")
        fallback = existing_news or []
        for item in fallback:
            if item.get("date_utc"):
                try:
                    dt = datetime.fromisoformat(str(item["date_utc"]).replace("Z", "+00:00"))
                    dt_tehran = dt.astimezone(TEHRAN_TZ)
                    item["is_today"] = dt_tehran.strftime("%Y-%m-%d") == today_tehran
                    item["is_past"] = dt_tehran < now_tehran
                except Exception:
                    pass
        return fallback
