"""大きな経済指標の日付の表と、発表時刻の計算（標準ライブラリのみ）。

米雇用統計（NFP）・米消費者物価指数（CPI）・FOMC・日銀の政策金利について、
現地の日付と発表時刻から、ロンドンの日付・時（1時間足の区切り）と日本時間を計算する。
"""
import datetime as dt
from zoneinfo import ZoneInfo

KINDS = ("NFP", "CPI", "FOMC", "BOJ")

KIND_JA = {
    "NFP": "米雇用統計",
    "CPI": "米消費者物価指数",
    "FOMC": "FOMC（米政策金利）",
    "BOJ": "日銀の政策金利",
}

# 発表の現地時刻（タイムゾーン, 時, 分）。日銀は決まった時刻がないので、目安の正午
RELEASE = {
    "NFP": ("America/New_York", 8, 30),
    "CPI": ("America/New_York", 8, 30),
    "FOMC": ("America/New_York", 14, 0),
    "BOJ": ("Asia/Tokyo", 12, 0),
}

# 種類ごとの発表日（現地の日付 "YYYY-MM-DD"）。
# ここにない日は、events.py が毎回の予定から自動で足す。手で足してもよい
DATES = {
    "FOMC": (
        "2024-03-20", "2024-05-01", "2024-06-12", "2024-07-31", "2024-09-18", "2024-11-07", "2024-12-18",
        "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30", "2025-09-17", "2025-10-29", "2025-12-10",
        "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09",
        "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-11-17",
    ),
    "BOJ": (
        "2024-03-19", "2024-04-26", "2024-06-14", "2024-07-31", "2024-09-20", "2024-10-31", "2024-12-19",
        "2025-01-24", "2025-03-19", "2025-05-01", "2025-06-17", "2025-07-31", "2025-09-19", "2025-10-30", "2025-12-19",
        "2026-01-23", "2026-03-19", "2026-04-28", "2026-06-16", "2026-07-31", "2026-09-18", "2026-10-30", "2026-12-18",
        "2027-01-22",
    ),
    "CPI": (
        "2024-03-12", "2024-04-10", "2024-05-15", "2024-06-12", "2024-07-11", "2024-08-14", "2024-09-11", "2024-10-10", "2024-11-13", "2024-12-11",
        "2025-01-15", "2025-02-12", "2025-03-12", "2025-04-10", "2025-05-13", "2025-06-11", "2025-07-15", "2025-08-12", "2025-09-11", "2025-10-24", "2025-12-18",
        "2026-01-13", "2026-02-13", "2026-03-11", "2026-04-10", "2026-05-12", "2026-06-10", "2026-07-14", "2026-08-12", "2026-09-11", "2026-10-14", "2026-11-10", "2026-12-10",
        "2027-01-13",
    ),
    "NFP": (
        "2024-03-08", "2024-04-05", "2024-05-03", "2024-06-07", "2024-07-05", "2024-08-02", "2024-09-06", "2024-10-04", "2024-11-01", "2024-12-06",
        "2025-01-10", "2025-02-07", "2025-03-07", "2025-04-04", "2025-05-02", "2025-06-06", "2025-07-03", "2025-08-01", "2025-09-05", "2025-11-20", "2025-12-16",
        "2026-01-09", "2026-02-11", "2026-03-06", "2026-04-03", "2026-05-08", "2026-06-05", "2026-07-02", "2026-08-07", "2026-09-04", "2026-10-02", "2026-11-06", "2026-12-04",
        "2027-01-08",
    ),
}

_CPI_TITLES = ("CPI m/m", "Core CPI m/m", "CPI y/y")
_LONDON = ZoneInfo("Europe/London")
_TOKYO = ZoneInfo("Asia/Tokyo")


def kind_of(cur, title):
    """通貨と指標名から大きな指標の種類を返す（該当しなければ None）。"""
    c = str(cur or "").strip().upper()
    t = str(title or "").strip()
    if c == "USD":
        if "Non-Farm Employment Change" in t and "ADP" not in t:
            return "NFP"
        if t in _CPI_TITLES:
            return "CPI"
        if "Federal Funds Rate" in t:
            return "FOMC"
    elif c == "JPY":
        if "BOJ Policy Rate" in t:
            return "BOJ"
    return None


def release_utc(kind, day):
    """その現地日付の発表時刻を UTC の datetime で返す。"""
    tz_name, hour, minute = RELEASE[kind]
    d = dt.date.fromisoformat(day)
    local_dt = dt.datetime(d.year, d.month, d.day, hour, minute, tzinfo=ZoneInfo(tz_name))
    return local_dt.astimezone(dt.timezone.utc)


def local_date(kind, t_utc):
    """UTC の datetime を、その種類の現地の日付文字列（YYYY-MM-DD）にする。"""
    if t_utc.tzinfo is None:
        t_utc = t_utc.replace(tzinfo=dt.timezone.utc)
    tz_name = RELEASE[kind][0]
    return t_utc.astimezone(ZoneInfo(tz_name)).date().isoformat()


def table(extra=None):
    """{ロンドンの日付文字列: {kind: ロンドンの時（整数）}} を返す。"""
    pairs = set()
    for kind in KINDS:
        for day in DATES.get(kind, ()):
            pairs.add((kind, day))
    if isinstance(extra, (list, tuple)):
        for it in extra:
            if not isinstance(it, dict):
                continue
            k = it.get("k")
            d = it.get("d")
            if k not in RELEASE or not isinstance(d, str):
                continue
            try:
                d_norm = dt.date.fromisoformat(d).isoformat()
            except ValueError:
                continue
            pairs.add((k, d_norm))
    out = {}
    for kind, day in sorted(pairs):
        t_lon = release_utc(kind, day).astimezone(_LONDON)
        out.setdefault(t_lon.date().isoformat(), {})[kind] = t_lon.hour
    return out


def jst_label(kind, day):
    """発表の日本時間を "4:00" の形で返す。日銀は "正午ごろ"。"""
    if kind == "BOJ":
        return "正午ごろ"
    t_jst = release_utc(kind, day).astimezone(_TOKYO)
    return f"{t_jst.hour}:{t_jst.minute:02d}"
