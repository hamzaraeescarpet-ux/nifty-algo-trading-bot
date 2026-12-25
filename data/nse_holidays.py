from datetime import date, datetime
from typing import Optional
import requests

# Official NSE India Weekday Trading Holidays (Fallback when live NSE API is unreachable)
VERIFIED_NSE_HOLIDAYS = {
    "2026-01-15": "Municipal Corporation Election - Maharashtra",
    "2026-01-26": "Republic Day",
    "2026-03-03": "Holi",
    "2026-03-26": "Shri Ram Navami",
    "2026-03-31": "Shri Mahavir Jayanti",
    "2026-04-03": "Good Friday",
    "2026-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2026-05-01": "Maharashtra Day",
    "2026-05-28": "Bakri Id",
    "2026-06-26": "Muharram",
    "2026-09-14": "Ganesh Chaturthi",
    "2026-10-02": "Mahatma Gandhi Jayanti",
    "2026-10-20": "Dussehra",
    "2026-11-10": "Diwali-Balipratipada",
    "2026-11-24": "Prakash Gurpurb Sri Guru Nanak Dev",
    "2026-12-25": "Christmas",
    # Official NSE Weekday Trading Holidays 2027
    "2027-01-26": "Republic Day",
    "2027-03-10": "Id-Ul-Fitr (Ramadan Eid)",
    "2027-03-22": "Holi",
    "2027-03-26": "Good Friday",
    "2027-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2027-04-15": "Shri Ram Navami",
    "2027-04-19": "Shri Mahavir Jayanti",
    "2027-05-17": "Bakri Id",
    "2027-06-16": "Muharram",
    "2027-10-29": "Diwali Laxmi Pujan",
}


def get_nse_holiday_reason(check_date: date, fetch_live: bool = True) -> Optional[str]:
    """
    Returns the official NSE trading holiday description (e.g. 'Christmas', 'Republic Day')
    if check_date is a full-day NSE holiday; otherwise returns None.
    Tries live NSE holiday-master API first, then falls back to VERIFIED_NSE_HOLIDAYS.
    """
    if fetch_live:
        try:
            session = requests.Session()
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
                "Accept": "application/json",
            }
            session.get("https://www.nseindia.com", headers=headers, timeout=6)
            resp = session.get("https://www.nseindia.com/api/holiday-master?type=trading", headers=headers, timeout=6)
            if resp.status_code == 200:
                data = resp.json()
                entries = data.get("FO") or data.get("CM") or []
                for item in entries:
                    t_date = str(item.get("tradingDate", "")).strip()
                    if not t_date:
                        continue
                    try:
                        parsed = datetime.strptime(t_date, "%d-%b-%Y").date()
                    except ValueError:
                        continue
                    if parsed == check_date:
                        # Skip if a special trading session (e.g. Muhurat Trading) is scheduled
                        if item.get("morning_session") or item.get("evening_session"):
                            return None
                        desc = str(item.get("description", "")).strip()
                        return desc or "NSE Exchange Holiday"
        except Exception:
            pass

    return VERIFIED_NSE_HOLIDAYS.get(check_date.strftime("%Y-%m-%d"))


def get_fallback_holiday_reason(check_date: date, fetch_live: bool = True) -> str:
    """Returns exact NSE holiday reason if known, else a clean default message."""
    return get_nse_holiday_reason(check_date, fetch_live=fetch_live) or "NSE Exchange Holiday (No Trading Today)"
