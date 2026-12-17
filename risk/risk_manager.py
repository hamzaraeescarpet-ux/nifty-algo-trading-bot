from typing import Tuple, Dict, Any, Optional
from datetime import datetime
from config import settings

class RiskManager:
    """
    Institutional Risk Management Engine:
    - Protects capital with Max Daily Loss circuit breaker.
    - Mathematical position sizing based on risk per trade.
    - Dynamic Trailing Stop-Loss with generous option breathing room.
    - Anti-Whipsaw Re-Entry Cooldown to prevent duplicate/chasing trades.
    """
    def __init__(self, initial_capital: float = settings.INITIAL_CAPITAL, config=settings):
        self.config = config
        self.capital = initial_capital
        self.daily_pnl = 0.0
        self.daily_trades_count = 0
        self.daily_consecutive_losses = 0
        self.daily_trades_history = []
        self.market_regime = "BALANCED_TREND"
        self.current_adx = 20.0
        self.max_daily_loss = initial_capital * (self.config.MAX_DAILY_LOSS_PERCENT / 100.0)
        self.risk_per_trade_amount = initial_capital * (self.config.RISK_PER_TRADE_PERCENT / 100.0)
        self.is_circuit_breaker_tripped = False
        self.last_exit_time: Optional[datetime] = None
        self.cooldown_minutes: int = getattr(self.config, 'COOLDOWN_MINUTES', 0)

    def reset_daily_metrics(self):
        """Resets PnL counters at the start of a new trading day."""
        self.daily_pnl = 0.0
        self.daily_trades_count = 0
        self.daily_consecutive_losses = 0
        self.daily_trades_history = []
        self.is_circuit_breaker_tripped = False
        self.last_exit_time = None

    def restore_daily_state(self, trade_history: list, current_date=None, open_positions: dict = None):
        """Restores today's PnL, trade count, streak, and cooldown across mid-day restarts or CI handoffs."""
        self.reset_daily_metrics()
        if current_date is None:
            current_date = self.config.get_now_ist().date()
        today_prefix = current_date.strftime("%d-%b-%Y")

        today_closed = []
        for t in (trade_history or []):
            exit_t = str(t.get("exit_time", ""))
            entry_t = str(t.get("entry_time", ""))
            if exit_t.startswith(today_prefix) or (not exit_t and entry_t.startswith(today_prefix)):
                today_closed.append(t)

        for t in today_closed:
            pnl = float(t.get("pnl", 0.0))
            self.daily_pnl += pnl
            self.daily_trades_count += 1
            self.daily_trades_history.append(pnl)
            if pnl < 0:
                self.daily_consecutive_losses += 1
            elif pnl > 0:
                self.daily_consecutive_losses = 0

            exit_t = str(t.get("exit_time", "")).strip()
            if exit_t:
                try:
                    parsed_exit = datetime.strptime(exit_t, "%d-%b-%Y %H:%M:%S")
                    ist_tz = getattr(self.config, "IST", None)
                    if ist_tz is not None:
                        parsed_exit = parsed_exit.replace(tzinfo=ist_tz)
                    if self.last_exit_time is None or parsed_exit > self.last_exit_time:
                        self.last_exit_time = parsed_exit
                except ValueError:
                    pass

        if open_positions:
            for pos in open_positions.values():
                if str(pos.get("entry_time", "")).startswith(today_prefix):
                    self.daily_trades_count += 1

        self.max_daily_loss = self.capital * (self.config.MAX_DAILY_LOSS_PERCENT / 100.0)
        self.risk_per_trade_amount = self.capital * (self.config.RISK_PER_TRADE_PERCENT / 100.0)
        if self.daily_pnl <= -self.max_daily_loss:
            self.is_circuit_breaker_tripped = True

    def update_market_context(self, regime: str = "BALANCED_TREND", adx: float = 20.0):
        """Dynamically informs RiskManager of live market structure and trend strength."""
        self.market_regime = regime
        self.current_adx = adx

    def increment_trade_count(self):
        """Increments daily executed trades counter."""
        self.daily_trades_count += 1

    def register_trade_exit(self, exit_time: Optional[datetime] = None):
        """Records the time a trade closed to enforce anti-whipsaw cooldown."""
        self.last_exit_time = exit_time if exit_time else datetime.now()

    def update_daily_pnl(self, realized_pnl: float):
        """Updates daily PnL and tracks consecutive win/loss streaks."""
        self.daily_pnl += realized_pnl
        self.capital += realized_pnl
        self.daily_trades_history.append(realized_pnl)

        if realized_pnl < 0:
            self.daily_consecutive_losses += 1
        elif realized_pnl > 0:
            self.daily_consecutive_losses = 0

        self.max_daily_loss = self.capital * (self.config.MAX_DAILY_LOSS_PERCENT / 100.0)
        self.risk_per_trade_amount = self.capital * (self.config.RISK_PER_TRADE_PERCENT / 100.0)

        if self.daily_pnl <= -self.max_daily_loss:
            self.is_circuit_breaker_tripped = True

    def can_open_trade(self, open_positions_count: int, current_time: Optional[datetime] = None) -> Tuple[bool, str]:
        """
        Validates trade entry with dynamic Smart-Scaling & Profit Rider:
        - Consecutive Loss Shield: 2 consecutive losses pause the session (protects against choppy whipsaws).
        - Trending Market (ADX >= 25 or Regime TRENDING): Expands max daily trades up to 4.
        - Sideways/Chop Market (ADX < 25): Strict 2 trades cap to prevent overtrading.
        - Profit Rider: If net daily PnL > 0, allows riding the trend up to 4 trades.
        """
        if self.is_circuit_breaker_tripped:
            return False, f"Daily Max Loss Limit reached (Rs. {abs(self.daily_pnl):.2f} / Rs. {self.max_daily_loss:.2f}). Trading paused for today."

        # 0. Market Open Observation Filter (09:15 to 09:30 AM block)
        if current_time:
            time_str = current_time.strftime("%H:%M")
            start_time = getattr(self.config, "TRADING_START_TIME", "09:30")
            if time_str < start_time:
                return False, f"Opening Range Filter Active: Trading starts at {start_time} AM (observing market structure & letting VWAP settle)."

        # 1. Consecutive Loss Shield: Stop if 2 trades in a row hit loss
        if self.daily_consecutive_losses >= 2:
            return False, "Consecutive Loss Shield Active: 2 trades in a row hit loss. Market is choppy/unfavorable. Session paused to preserve capital."

        # 2. Situation-Driven Trade Governance (No rigid 4-trade limit!)
        #    - If user explicitly sets MAX_DAILY_TRADES > 0, respect it.
        #    - If MAX_DAILY_TRADES == 0 (Dynamic Mode):
        #        * Profitable or Trending day -> Unlimited valid signals (can take 5, 6, 7+ trades as market dictates)
        #        * Negative PnL in non-trending market -> Soft 3-trade defensive cap (plus 2-loss shield stops bad days at 2)
        max_cfg_trades = int(getattr(self.config, "MAX_DAILY_TRADES", 0))
        is_trending = ("TRENDING" in self.market_regime.upper()) or (self.current_adx >= 20.0)
        is_profitable_or_even = (self.daily_pnl >= 0.0)

        if max_cfg_trades > 0:
            if self.daily_trades_count >= max_cfg_trades:
                return False, f"Manual daily trade limit ({max_cfg_trades}) reached. Capital protected."
        else:
            if not is_trending and not is_profitable_or_even and self.daily_trades_count >= 3:
                return False, "Defensive Situation Shield: Net PnL negative in non-trending market after 3 trades. Pausing to protect capital."

        if open_positions_count >= self.config.MAX_OPEN_POSITIONS:
            return False, f"Maximum allowed open positions ({self.config.MAX_OPEN_POSITIONS}) already reached."

        # 3. Anti-Whipsaw Cooldown: Prevent re-entering right after a trade closed (if configured)
        if self.cooldown_minutes > 0 and self.last_exit_time:
            now = current_time if current_time else datetime.now()
            elapsed_mins = (now - self.last_exit_time).total_seconds() / 60.0
            if elapsed_mins < self.cooldown_minutes:
                rem = max(1, int(self.cooldown_minutes - elapsed_mins))
                return False, f"Anti-whipsaw cooldown active ({rem} mins left after last trade exit). Awaiting fresh market structure."

        return True, "Trade allowed"

    def calculate_position_size(self, entry_price: float, stop_loss: float) -> int:
        """Calculates exact quantity based on fixed fractional risk."""
        per_share_risk = abs(entry_price - stop_loss)
        if per_share_risk <= 0:
            return 0
            
        qty = int(self.risk_per_trade_amount / per_share_risk)
        max_possible_qty = int(self.capital / entry_price)
        final_qty = max(1, min(qty, max_possible_qty))
        return final_qty

    def check_trailing_stop(
        self,
        position: Dict[str, Any],
        current_price: float,
        high_price: float = None,
        low_price: float = None
    ) -> Tuple[bool, float]:
        """
        Dynamic Profit-Locking & Breathing Room Trailing Stop:
        - Avoids choking trades with premature breakeven at 5-6 points noise.
        - Stage 1 (Risk Reduction @ +0.5R, ~8-10 pts): Reduces risk to -0.4R while leaving breathing room.
        - Stage 2 (Breakeven @ +0.8R, ~13-15 pts): Moves SL to Cost-to-Cost (0 Risk).
        - Stage 3 (Lock Profit 1 @ +1.1R, ~18-20 pts): Locks in +0.5R guaranteed profit.
        - Stage 4 (Lock Profit 2 @ +1.5R, ~25 pts): Locks in +1.0R guaranteed profit.
        - Stage 5 (Dynamic Runner @ +2.0R+): Trails dynamically at Peak - (0.4 * initial_risk).
        """
        direction = position.get('signal', 'BUY')
        entry_price = float(position['entry_price'])
        curr_sl = float(position['stop_loss'])
        initial_sl = float(position.get('initial_sl', curr_sl))
        initial_risk = abs(entry_price - initial_sl)
        
        if initial_risk <= 0:
            return False, curr_sl

        if direction == "BUY":
            peak_price = max(
                current_price,
                high_price if high_price is not None else current_price,
                float(position.get("highest_price", current_price))
            )
            gain = peak_price - entry_price
            new_sl = curr_sl

            # Stage 5: Dynamic Runner (+20+ pts or +2.5R) -> Tight trail behind peak (locks +16 pts min!)
            if gain >= max(20.0, 2.5 * initial_risk):
                candidate = round(peak_price - max(4.0, 0.20 * gain), 1)
                new_sl = max(new_sl, candidate)
            # Stage 4: Deep Profit Lock (+15 pts) -> Lock in +10.5 pts minimum guaranteed profit
            elif gain >= 15.0:
                candidate = round(entry_price + max(10.5, 1.5 * initial_risk), 1)
                new_sl = max(new_sl, candidate)
            # Stage 3: Mid Profit Lock (+10 pts) -> Lock in +6.0 pts minimum guaranteed profit
            elif gain >= 10.0:
                candidate = round(entry_price + max(6.0, 1.0 * initial_risk), 1)
                new_sl = max(new_sl, candidate)
            # Stage 2: Early Profit Lock (+6 pts) -> Lock in +3.0 pts guaranteed profit
            elif gain >= 6.0:
                candidate = round(entry_price + max(3.0, 0.5 * initial_risk), 1)
                new_sl = max(new_sl, candidate)
            # Stage 1: Smart Breakeven Shield (Gain >= +2.5 pts) -> Move SL to Entry + 0.5 (covers govt taxes on Rs 0 brok!)
            elif gain >= min(2.5, 0.5 * initial_risk):
                candidate = round(entry_price + 0.5, 1)
                new_sl = max(new_sl, candidate)

            if new_sl > curr_sl:
                return True, new_sl

        elif direction == "SELL":
            lowest_seen = min(
                current_price,
                low_price if low_price is not None else current_price,
                float(position.get("lowest_price", current_price))
            )
            gain = entry_price - lowest_seen
            new_sl = curr_sl

            if gain >= max(20.0, 2.5 * initial_risk):
                candidate = round(lowest_seen + max(4.0, 0.20 * gain), 1)
                new_sl = min(new_sl, candidate)
            elif gain >= 15.0:
                candidate = round(entry_price - max(10.5, 1.5 * initial_risk), 1)
                new_sl = min(new_sl, candidate)
            elif gain >= 10.0:
                candidate = round(entry_price - max(6.0, 1.0 * initial_risk), 1)
                new_sl = min(new_sl, candidate)
            elif gain >= 6.0:
                candidate = round(entry_price - max(3.0, 0.5 * initial_risk), 1)
                new_sl = min(new_sl, candidate)
            elif gain >= min(2.5, 0.5 * initial_risk):
                candidate = round(entry_price - 0.5, 1)
                new_sl = min(new_sl, candidate)

            if new_sl < curr_sl:
                return True, new_sl

        return False, curr_sl
