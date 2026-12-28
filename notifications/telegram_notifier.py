import html
import os
from datetime import date, datetime
from typing import Any, Dict, List, Optional
import requests

from config import settings


class TelegramNotifier:
    """
    Sends concise, reliable Telegram mobile notifications for:
    - Morning session start
    - Live trade entry & exit alerts
    - End-of-Day (15:10 IST) summary with P&L, remaining capital, market regime & Google Sheet link
    """

    def __init__(self, bot_token: Optional[str] = None, chat_id: Optional[str] = None, config=settings):
        self.config = config
        raw_token = bot_token if bot_token is not None else (getattr(config, "TELEGRAM_BOT_TOKEN", "") or os.getenv("TELEGRAM_BOT_TOKEN", ""))
        raw_chat = chat_id if chat_id is not None else (getattr(config, "TELEGRAM_CHAT_ID", "") or os.getenv("TELEGRAM_CHAT_ID", ""))
        clean_token = str(raw_token).strip().splitlines()[0] if str(raw_token).strip() else ""
        clean_token = clean_token.strip().strip('"').strip("'").strip()
        if clean_token.lower().startswith("bot") and ":" in clean_token:
            clean_token = clean_token[3:].strip()

        clean_chat = str(raw_chat).strip().splitlines()[0] if str(raw_chat).strip() else ""
        clean_chat = clean_chat.strip().strip('"').strip("'").strip()

        self.bot_token = clean_token
        self.chat_id = clean_chat
        self.enabled = bool(self.bot_token and self.chat_id)

    def send_message(self, text: str) -> bool:
        """Posts an HTML-formatted message to Telegram with a single retry on transient errors."""
        if not self.enabled:
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        for attempt in range(2):
            try:
                resp = requests.post(url, json=payload, timeout=10)
                if resp.status_code == 200 and resp.json().get("ok"):
                    return True
                if attempt == 0:
                    continue
                print(f"[Telegram] Send warning ({resp.status_code}): {resp.text[:160]}")
                return False
            except Exception as e:
                if attempt == 0:
                    continue
                print(f"[Telegram] Network warning: {e}")
                return False
        return False

    def send_session_start(self, mode: str, capital: float, now_ist: Optional[datetime] = None) -> bool:
        """Notifies user when the intraday market session goes live."""
        dt = now_ist or self.config.get_now_ist()
        msg = (
            f"🚀 <b>Nifty Algo Bot Started</b>\n"
            f"📅 {dt.strftime('%d-%b-%Y %H:%M IST')}\n"
            f"⚙️ Mode: <b>{html.escape(str(mode))}</b> | Capital: <b>Rs. {capital:,.2f}</b>\n"
            f"🛡 Opening Range Filter active till {self.config.TRADING_START_TIME} IST."
        )
        return self.send_message(msg)

    def send_trade_entry(self, pos: Dict[str, Any]) -> bool:
        """Sends instant alert when a CE/PE position is opened."""
        symbol = html.escape(str(pos.get("symbol", "")))
        entry = float(pos.get("entry_price", 0.0))
        qty = int(pos.get("quantity", 0))
        sl = float(pos.get("stop_loss", 0.0))
        tgt = float(pos.get("target", 0.0))
        spot = float(pos.get("entry_spot", 0.0))
        reason = html.escape(str(pos.get("reason", ""))[:180])
        tgt_str = f"Rs. {tgt:.1f}" if tgt > 0 else "🚀 Unlimited (Trailing SL)"
        msg = (
            f"📈 <b>TRADE ENTRY: {symbol}</b>\n"
            f"• Buy @ <b>Rs. {entry:.1f}</b> (Qty: {qty})\n"
            f"• SL: Rs. {sl:.1f} | Target: {tgt_str}\n"
            f"• Spot: {spot:,.2f}\n"
            f"• Reason: {reason}"
        )
        return self.send_message(msg)

    def send_trade_exit(self, closed: Dict[str, Any], daily_pnl: float, balance: float) -> bool:
        """Sends instant alert when an open position closes."""
        pnl = float(closed.get("pnl", 0.0))
        pnl_pct = float(closed.get("pnl_percent", 0.0))
        icon = "✅" if pnl > 0 else ("➖" if pnl == 0 else "🛑")
        symbol = html.escape(str(closed.get("symbol", "")))
        reason = html.escape(str(closed.get("exit_reason", ""))[:160])
        msg = (
            f"{icon} <b>TRADE CLOSED: {symbol}</b>\n"
            f"• Entry: Rs. {float(closed.get('entry_price', 0.0)):.1f} → Exit: Rs. {float(closed.get('exit_price', 0.0)):.1f}\n"
            f"• Trade P&amp;L: <b>Rs. {pnl:+,.2f}</b> ({pnl_pct:+.2f}%)\n"
            f"• Today Total P&amp;L: <b>Rs. {daily_pnl:+,.2f}</b> | Balance: Rs. {balance:,.2f}\n"
            f"• Exit: {reason}"
        )
        return self.send_message(msg)

    def format_eod_summary(
        self,
        trade_history: List[Dict[str, Any]],
        current_date: date,
        balance: float,
        initial_capital: float,
        market_regime: str = "CHOPPY_SIDEWAYS",
        ai_note: str = "",
        is_holiday: bool = False,
        holiday_reason: str = "",
    ) -> str:
        """Formats the compact End-of-Day Telegram report."""
        date_prefix = current_date.strftime("%d-%b-%Y")
        today_trades = [
            t for t in (trade_history or [])
            if str(t.get("exit_time", "")).startswith(date_prefix)
            or (not t.get("exit_time") and str(t.get("entry_time", "")).startswith(date_prefix))
        ]
        today_pnl = sum(float(t.get("pnl", 0.0)) for t in today_trades)
        wins = sum(1 for t in today_trades if float(t.get("pnl", 0.0)) > 0)
        losses = sum(1 for t in today_trades if float(t.get("pnl", 0.0)) < 0)
        flat = len(today_trades) - wins - losses

        total_net = balance - initial_capital
        pnl_emoji = "🟢" if today_pnl > 0 else ("⚪" if today_pnl == 0 else "🔴")
        regime_label = html.escape(str(market_regime or "UNKNOWN").replace("_", " "))

        if is_holiday:
            reason_line = f"\n📌 <b>Reason:</b> {html.escape(str(holiday_reason).strip())}" if holiday_reason else ""
            return (
                f"📅 <b>Nifty Algo Bot — {date_prefix}</b>\n"
                f"🏖 <b>NSE Market Holiday</b> (Aaj market band hai)"
                f"{reason_line}\n"
                f"🏦 <b>Total Balance:</b> Rs. {balance:,.2f} (Overall: Rs. {total_net:+,.2f})"
            )

        lines = [
            f"📊 <b>Nifty Algo Bot — Daily Report ({date_prefix})</b>",
            f"🌤 <b>Market:</b> {regime_label}",
            f"📈 <b>Trades Today:</b> {len(today_trades)} (Win: {wins} | Loss: {losses}" + (f" | BE: {flat})" if flat else ")"),
            f"{pnl_emoji} <b>Today's P&amp;L:</b> <b>Rs. {today_pnl:+,.2f}</b>",
            f"🏦 <b>Remaining Balance:</b> <b>Rs. {balance:,.2f}</b> (Overall: Rs. {total_net:+,.2f})",
        ]

        if today_trades:
            lines.append("\n<b>Trade Details:</b>")
            for idx, t in enumerate(today_trades[:8], start=1):
                sym = html.escape(str(t.get("symbol", "")))
                t_pnl = float(t.get("pnl", 0.0))
                t_icon = "✅" if t_pnl > 0 else ("➖" if t_pnl == 0 else "❌")
                lines.append(
                    f"{idx}. {t_icon} {sym}: Rs. {float(t.get('entry_price', 0)):.1f}→{float(t.get('exit_price', 0)):.1f} "
                    f"(<b>Rs. {t_pnl:+,.2f}</b>)"
                )
            if len(today_trades) > 8:
                lines.append(f"<i>...and {len(today_trades) - 8} more trade(s) in Sheet</i>")
        else:
            lines.append("🛡 <i>No valid high-confluence setup today — capital kept 100% safe.</i>")

        if ai_note:
            clean_note = html.escape(str(ai_note).strip()[:220])
            lines.append(f"\n🧠 <b>AI Note:</b> {clean_note}")

        sheet_url = getattr(self.config, "GOOGLE_SHEET_URL", "")
        if sheet_url:
            lines.append(f"\n📒 <a href=\"{html.escape(sheet_url)}\">Open Live Trade Journal Sheet</a>")

        return "\n".join(lines)

    def send_eod_summary(
        self,
        trade_history: List[Dict[str, Any]],
        current_date: date,
        balance: float,
        initial_capital: float,
        market_regime: str = "CHOPPY_SIDEWAYS",
        ai_note: str = "",
        is_holiday: bool = False,
        holiday_reason: str = "",
    ) -> bool:
        """Builds and sends the End-of-Day daily summary to Telegram."""
        msg = self.format_eod_summary(
            trade_history=trade_history,
            current_date=current_date,
            balance=balance,
            initial_capital=initial_capital,
            market_regime=market_regime,
            ai_note=ai_note,
            is_holiday=is_holiday,
            holiday_reason=holiday_reason,
        )
        return self.send_message(msg)
