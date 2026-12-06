from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
import logging

from config import NY_TZ

logger = logging.getLogger(__name__)


def setup_scheduler(scan_job, sleep_job=None, weekly_job=None) -> BlockingScheduler:
    """
    DST-aware America/New_York scheduler:
      - scan_job: every 5 min, Mon-Fri 03:00-15:55 NY
      - sleep_job: Mon-Fri 16:00 NY
      - weekly_job: Fri 16:02 NY
    """
    scheduler = BlockingScheduler(timezone=NY_TZ)

    scheduler.add_job(
        scan_job,
        trigger=CronTrigger(day_of_week="mon-fri", hour="2-16", minute="*/5", timezone=NY_TZ),
        id="indices_scan",
        name="NAS100, US30 & BTCUSD Scanner",
        misfire_grace_time=60,
        max_instances=1,
    )

    if sleep_job is not None:
        scheduler.add_job(
            sleep_job,
            trigger=CronTrigger(day_of_week="mon-fri", hour=16, minute=0, timezone=NY_TZ),
            id="indices_sleep",
            name="Indices End-of-Day Report",
            misfire_grace_time=120,
            max_instances=1,
        )

    if weekly_job is not None:
        scheduler.add_job(
            weekly_job,
            trigger=CronTrigger(day_of_week="fri", hour=16, minute=2, timezone=NY_TZ),
            id="indices_weekly",
            name="Indices Weekly Report",
            misfire_grace_time=300,
            max_instances=1,
        )

    return scheduler
