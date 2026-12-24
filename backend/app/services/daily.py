"""Once-a-day jobs on a host that may be asleep when they're due.

A free Render service sleeps after 15 idle minutes, and the scheduler sleeps with it, so a job
set for 07:00 would only run on mornings someone happened to be using the app. Instead, the
worker asks "has today's run happened yet?" every hour and as soon as it wakes up, and
claim_daily_run() answers yes exactly once per day. A run that got nothing done can ask for
another go with allow_retry(), up to MAX_ATTEMPTS in a day.
"""

from datetime import datetime

from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, select

from app.core.time import local
from app.models import AppSetting, utcnow

MAX_ATTEMPTS = 3  # runs of one job in a day, the first included


def _locked(session: Session, key: str) -> AppSetting:
    return session.exec(
        select(AppSetting)
        .where(AppSetting.key == key)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def claim_daily_run(session: Session, key: str, hour: int, now: datetime | None = None) -> bool:
    """True the first time it's asked on a day (team time), from `hour` o'clock on, and once
    more after each allow_retry().

    The day is recorded in the appsetting table under `key`, with the row locked while it's
    checked, so two workers asking at once can't both get True."""
    today = local(now or utcnow())
    if today.hour < hour:
        return False
    session.exec(insert(AppSetting).values(key=key, value={}).on_conflict_do_nothing())
    row = _locked(session, key)
    day = today.date().isoformat()
    attempts = 0
    if row.value.get("last_day") == day:
        if not row.value.get("retry"):
            session.commit()  # releases the lock
            return False
        attempts = row.value.get("attempts", 1)
    row.value = {"last_day": day, "attempts": attempts + 1}
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    return True


def allow_retry(session: Session, key: str) -> bool:
    """Let the run claimed last be claimed again the same day, because it got nothing done.
    False once the day's MAX_ATTEMPTS are used up."""
    row = _locked(session, key)
    allowed = row.value.get("attempts", 1) < MAX_ATTEMPTS
    if allowed:
        row.value = {**row.value, "retry": True}
        row.updated_at = utcnow()
        session.add(row)
    session.commit()
    return allowed
