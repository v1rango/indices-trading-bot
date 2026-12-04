"""
Market risk guard for US Indices: spread limit & High-Impact USD news blackout.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def assess_index_risk(
    price: Dict[str, Any],
    news: Optional[List[Dict[str, Any]]] = None,
    now_utc: Optional[datetime] = None,
    news_window_before_min: int = 30,
    news_window_after_min: int = 15,
    max_spread_pts: float = 3.5,
) -> Dict[str, Any]:
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    spread: Optional[float] = None
    spread_warning = ""
    bid = price.get("bid")
    ask = price.get("ask")
    if bid is not None and ask is not None:
        try:
            raw_diff = float(ask) - float(bid)
            if raw_diff >= 0:
                spread = round(raw_diff, 1)
                if spread > max_spread_pts:
                    spread_warning = f"⚠️ اسپرد بالا ({spread:.1f} pts > {max_spread_pts:.1f} pts)"
        except (TypeError, ValueError):
            pass

    nearby_event: Optional[Dict[str, Any]] = None
    best_abs_min: Optional[float] = None
    news_warning = ""

    for ev in (news or []):
        if str(ev.get("impact", "")).strip() != "High":
            continue
        if str(ev.get("country", "USD")).upper() != "USD":
            continue
        date_utc = ev.get("date_utc")
        if not date_utc:
            continue
        try:
            ev_dt = datetime.fromisoformat(str(date_utc).replace("Z", "+00:00"))
            if ev_dt.tzinfo is None:
                ev_dt = ev_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue

        delta_min = (ev_dt - now).total_seconds() / 60.0
        if -news_window_after_min <= delta_min <= news_window_before_min:
            abs_min = abs(delta_min)
            if best_abs_min is None or abs_min < best_abs_min:
                best_abs_min = abs_min
                nearby_event = {
                    "title": ev.get("title", "USD High Impact"),
                    "tehran_time": ev.get("tehran_time", "--:--"),
                    "minutes_until": round(delta_min, 1),
                }

    if nearby_event is not None:
        mins = nearby_event["minutes_until"]
        t_str = nearby_event["tehran_time"]
        title = nearby_event["title"]
        if mins > 0:
            news_warning = f"⚠️ {int(round(mins))} دقیقه تا خبر مهم USD: {title} ({t_str})"
        else:
            news_warning = f"⚠️ خبر مهم USD ({title} - {t_str}) در جریان/تازه‌منتشر است"

    reasons = [w for w in (news_warning, spread_warning) if w]
    return {
        "spread": spread,
        "spread_unit": "pts",
        "spread_warning": spread_warning,
        "news_warning": news_warning,
        "nearby_high_news": nearby_event,
        "blocked": bool(reasons),
        "block_reason": " | ".join(reasons),
    }
