from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True)
class CurrentDateInfo:
    shamsi_date: str
    gregorian_date: str
    time_iran: str
    year_gregorian: int
    year_shamsi: int


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy_calc = gy - 1600 if gy > 1600 else gy - 621
    jy = 979 if gy > 1600 else 0
    gy2 = (gm > 2) and (gy_calc + 1) or gy_calc
    days = (
        (365 * gy_calc)
        + ((gy2 + 3) // 4)
        - ((gy2 + 99) // 100)
        + ((gy2 + 399) // 400)
        - 80
        + gd
        + g_d_m[gm - 1]
    )
    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + (days // 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + ((days - 186) // 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd


def get_current_date_info(now_utc: datetime | None = None) -> CurrentDateInfo:
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    tz_iran = timezone(timedelta(hours=3, minutes=30))
    now_iran = now_utc.astimezone(tz_iran)

    gy, gm, gd = now_iran.year, now_iran.month, now_iran.day
    jy, jm, jd = gregorian_to_jalali(gy, gm, gd)

    persian_months = [
        "",
        "فروردین",
        "اردیبهشت",
        "خرداد",
        "تیر",
        "مرداد",
        "شهریور",
        "مهر",
        "آبان",
        "آذر",
        "دی",
        "بهمن",
        "اسفند",
    ]
    weekday_map = {
        5: "شنبه",
        6: "یکشنبه",
        0: "دوشنبه",
        1: "سه‌شنبه",
        2: "چهارشنبه",
        3: "پنج‌شنبه",
        4: "جمعه",
    }
    weekday_fa = weekday_map[now_iran.weekday()]
    month_fa = persian_months[jm]

    shamsi_str = f"{weekday_fa}، {jd} {month_fa} {jy}"
    gregorian_str = now_iran.strftime("%A, %B %d, %Y (%Y-%m-%d)")
    time_str = now_iran.strftime("%H:%M")

    return CurrentDateInfo(
        shamsi_date=shamsi_str,
        gregorian_date=gregorian_str,
        time_iran=time_str,
        year_gregorian=gy,
        year_shamsi=jy,
    )
