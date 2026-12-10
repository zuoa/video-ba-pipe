"""Calendar-based alert statistics shared by dashboard endpoints."""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable


ALERT_PERIODS = ('hour', 'day', 'week', 'month', 'year')


@dataclass(frozen=True)
class AlertPeriodSpec:
    period: str
    start: datetime
    end: datetime
    bucket_starts: tuple[datetime, ...]
    labels: tuple[str, ...]


def normalize_alert_period(period: str | None) -> str:
    return period if period in ALERT_PERIODS else 'day'


def get_alert_period_spec(period: str | None, now: datetime | None = None) -> AlertPeriodSpec:
    """Return calendar bounds and display buckets for an alert period."""
    normalized = normalize_alert_period(period)
    current = now or datetime.now()

    if normalized == 'hour':
        start = current.replace(minute=0, second=0, microsecond=0)
        bucket_starts = tuple(start + timedelta(minutes=index * 5) for index in range(12))
        labels = tuple(item.strftime('%H:%M') for item in bucket_starts)
        end = start + timedelta(hours=1)
    elif normalized == 'day':
        start = current.replace(hour=0, minute=0, second=0, microsecond=0)
        bucket_starts = tuple(start + timedelta(hours=index) for index in range(24))
        labels = tuple(item.strftime('%H:00') for item in bucket_starts)
        end = start + timedelta(days=1)
    elif normalized == 'week':
        start = (current - timedelta(days=current.weekday())).replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
        bucket_starts = tuple(start + timedelta(days=index) for index in range(7))
        labels = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
        end = start + timedelta(days=7)
    elif normalized == 'month':
        start = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        days_in_month = monthrange(start.year, start.month)[1]
        bucket_starts = tuple(start + timedelta(days=index) for index in range(days_in_month))
        labels = tuple(f'{item.day}日' for item in bucket_starts)
        if start.month == 12:
            end = start.replace(year=start.year + 1, month=1)
        else:
            end = start.replace(month=start.month + 1)
    else:
        start = current.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        bucket_starts = tuple(start.replace(month=index) for index in range(1, 13))
        labels = tuple(f'{index}月' for index in range(1, 13))
        end = start.replace(year=start.year + 1)

    return AlertPeriodSpec(
        period=normalized,
        start=start,
        end=end,
        bucket_starts=bucket_starts,
        labels=labels,
    )


def build_alert_trend(
    period: str | None,
    alert_times: Iterable[datetime],
    now: datetime | None = None,
) -> dict:
    """Aggregate alert timestamps into the calendar buckets used by the dashboard."""
    current = now or datetime.now()
    spec = get_alert_period_spec(period, now=current)
    counts = [0] * len(spec.bucket_starts)

    for alert_time in alert_times:
        if alert_time < spec.start or alert_time >= spec.end:
            continue

        if spec.period == 'hour':
            index = int((alert_time - spec.start).total_seconds() // 300)
        elif spec.period == 'day':
            index = alert_time.hour
        elif spec.period in ('week', 'month'):
            index = (alert_time.date() - spec.start.date()).days
        else:
            index = alert_time.month - 1

        if 0 <= index < len(counts):
            counts[index] += 1

    return {
        'period': spec.period,
        'start': spec.start.isoformat(),
        'end': spec.end.isoformat(),
        'buckets': [
            {
                'start': bucket_start.isoformat(),
                'label': label,
                'count': count,
                'is_future': bucket_start > current,
            }
            for bucket_start, label, count in zip(spec.bucket_starts, spec.labels, counts)
        ],
    }


def _is_postgres_database(database) -> bool:
    import peewee as pw

    return isinstance(database, pw.PostgresqlDatabase)


def query_alert_trend(
    base_query,
    period: str | None,
    now: datetime | None = None,
    database=None,
) -> dict:
    """Aggregate alert counts directly in SQL GROUP BY without hydrating ORM rows."""
    import peewee as pw
    from app.core.database_models import Alert

    current = now or datetime.now()
    spec = get_alert_period_spec(period, now=current)
    counts = [0] * len(spec.bucket_starts)

    db_obj = database if database is not None else Alert._meta.database
    is_pg = _is_postgres_database(db_obj)

    if spec.period == 'hour':
        if is_pg:
            bucket_expr = pw.SQL('FLOOR(EXTRACT(MINUTE FROM alert_time) / 5)::INTEGER')
        else:
            bucket_expr = pw.SQL("CAST(substr(alert_time, 15, 2) AS INTEGER) / 5")
    elif spec.period == 'day':
        if is_pg:
            bucket_expr = pw.SQL('EXTRACT(HOUR FROM alert_time)::INTEGER')
        else:
            bucket_expr = pw.SQL("substr(alert_time, 12, 2)")
    elif spec.period in ('week', 'month'):
        if is_pg:
            bucket_expr = pw.fn.to_char(Alert.alert_time, 'YYYY-MM-DD')
        else:
            bucket_expr = pw.SQL("substr(alert_time, 1, 10)")
    else:
        if is_pg:
            bucket_expr = pw.SQL('EXTRACT(MONTH FROM alert_time)::INTEGER - 1')
        else:
            bucket_expr = pw.SQL("substr(alert_time, 6, 2)")

    rows = (
        base_query
        .select(bucket_expr.alias('bucket_key'), pw.fn.COUNT(Alert.id).alias('cnt'))
        .where((Alert.alert_time >= spec.start) & (Alert.alert_time < spec.end))
        .group_by(bucket_expr)
        .tuples()
    )

    date_to_idx = (
        {bucket.strftime('%Y-%m-%d'): idx for idx, bucket in enumerate(spec.bucket_starts)}
        if spec.period in ('week', 'month')
        else None
    )

    for key, cnt in rows:
        if key is None:
            continue
        if spec.period in ('week', 'month'):
            idx = date_to_idx.get(str(key))
        elif spec.period == 'year':
            idx = int(key) if is_pg else (int(key) - 1)
        else:
            idx = int(key)
        if idx is not None and 0 <= idx < len(counts):
            counts[idx] += int(cnt)

    return {
        'period': spec.period,
        'start': spec.start.isoformat(),
        'end': spec.end.isoformat(),
        'buckets': [
            {
                'start': bucket_start.isoformat(),
                'label': label,
                'count': count,
                'is_future': bucket_start > current,
            }
            for bucket_start, label, count in zip(spec.bucket_starts, spec.labels, counts)
        ],
    }


def query_alert_daily_trend(
    base_query,
    start_date: datetime,
    end_date: datetime,
    database=None,
) -> list[dict]:
    """SQL-aggregated daily alert counts for the legacy ?days=N endpoint."""
    import peewee as pw
    from app.core.database_models import Alert

    db_obj = database if database is not None else Alert._meta.database
    if _is_postgres_database(db_obj):
        day_expr = pw.fn.to_char(Alert.alert_time, 'YYYY-MM-DD')
    else:
        day_expr = pw.fn.strftime('%Y-%m-%d', Alert.alert_time)

    rows = (
        base_query
        .select(day_expr.alias('day_key'), pw.fn.COUNT(Alert.id).alias('cnt'))
        .where((Alert.alert_time >= start_date) & (Alert.alert_time <= end_date))
        .group_by(day_expr)
        .tuples()
    )
    by_day = {str(day_key): int(cnt) for day_key, cnt in rows if day_key is not None}

    trend = []
    current_date = start_date.date()
    end_day = end_date.date()
    while current_date <= end_day:
        key = current_date.strftime('%Y-%m-%d')
        trend.append({'date': key, 'count': by_day.get(key, 0)})
        current_date += timedelta(days=1)
    return trend


def query_alert_channel_stats(
    base_query,
    period: str | None = 'day',
    now: datetime | None = None,
) -> dict[int, int]:
    """Return {video_source_id: count} using SQL GROUP BY."""
    import peewee as pw
    from app.core.database_models import Alert

    spec = get_alert_period_spec(period, now=now)
    rows = (
        base_query
        .select(Alert.video_source, pw.fn.COUNT(Alert.id).alias('cnt'))
        .where((Alert.alert_time >= spec.start) & (Alert.alert_time < spec.end))
        .group_by(Alert.video_source)
        .tuples()
    )
    return {int(source_id): int(cnt) for source_id, cnt in rows if source_id is not None}
