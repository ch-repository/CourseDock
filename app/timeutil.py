from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
ISO_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
WEEKDAY_CN = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
WEEKDAY_SHORT_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def utcnow() -> datetime:
    return datetime.now(UTC)


def to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime(ISO_FORMAT)


def now_iso() -> str:
    return to_iso(utcnow())


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def get_tz(name: str = "Asia/Shanghai") -> ZoneInfo:
    return ZoneInfo(name)


def local_today(tz_name: str = "Asia/Shanghai", now: datetime | None = None) -> date:
    current = now or utcnow()
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(get_tz(tz_name)).date()


def local_date_of(iso_value: str | None, tz_name: str = "Asia/Shanghai") -> date | None:
    dt = parse_iso(iso_value)
    if dt is None:
        return None
    return dt.astimezone(get_tz(tz_name)).date()


def combine_local(day: date, clock: str, tz_name: str = "Asia/Shanghai") -> datetime:
    hour, minute = parse_clock(clock)
    return datetime.combine(day, time(hour, minute), tzinfo=get_tz(tz_name))


def parse_clock(value: str) -> tuple[int, int]:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError("提醒时间格式应为 HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("提醒时间超出范围")
    return hour, minute


def parse_date(value: str) -> date:
    return date.fromisoformat(value.strip())


def daterange(start: date, end: date):
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def format_duration(seconds: float | int | None) -> str:
    total = int(round(float(seconds or 0)))
    if total < 0:
        total = 0
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_duration_cn(seconds: float | int | None) -> str:
    total = float(seconds or 0)
    if total <= 0:
        return "0 分钟"
    if total < 60:
        return f"{max(1, int(round(total)))} 秒"
    minutes = int(round(total / 60))
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, rem = divmod(minutes, 60)
    if rem == 0:
        return f"{hours} 小时"
    return f"{hours} 小时 {rem} 分钟"


def format_date_cn(value: date | str) -> str:
    day = parse_date(value) if isinstance(value, str) else value
    return f"{day.month}月{day.day}日"


def format_date_full_cn(value: date | str, with_weekday: bool = True) -> str:
    day = parse_date(value) if isinstance(value, str) else value
    text = f"{day.year}年{day.month}月{day.day}日"
    if with_weekday:
        text += f" {WEEKDAY_CN[day.weekday()]}"
    return text


def weekday_cn(day: date | str, short: bool = False) -> str:
    if isinstance(day, str):
        day = parse_date(day)
    return (WEEKDAY_SHORT_CN if short else WEEKDAY_CN)[day.weekday()]


def humanize_clock(iso_value: str | None, tz_name: str = "Asia/Shanghai") -> str:
    dt = parse_iso(iso_value)
    if dt is None:
        return ""
    return dt.astimezone(get_tz(tz_name)).strftime("%m月%d日 %H:%M")
