"""Bell visibility policy; recorded trades and alert evidence are not deleted."""

from datetime import datetime, timedelta, timezone

RETENTION_HOURS = 48
RETENTION = timedelta(hours=RETENTION_HOURS)
NOTE = "Notifications clear automatically after 48 hours. Trade records and audit history are retained."


def utc(at):
    return at.astimezone(timezone.utc) if at.tzinfo else at.replace(tzinfo=timezone.utc)


def window(now=None):
    current = utc(now or datetime.now(timezone.utc))
    return current, current - RETENTION


def metadata(now, first=None):
    return {
        "retention_hours": RETENTION_HOURS,
        "server_time": utc(now).isoformat(),
        "next_expiry_at": (utc(first) + RETENTION).isoformat() if first else None,
    }
