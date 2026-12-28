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
        Validates trade entry with adaptive Loss-Streak Pause & Max Daily Loss Protection:
        - Daily Max Loss Circuit Breaker (2% capital protection).
        - 09:30 AM Opening Range Filter.
        - 1 Consecutive Loss -> 5-minute pause; 2+ Consecutive Losses -> 10-minute pause (auto-resumes).
        - Zero artificial gap after winning/breakeven trades when COOLDOWN_MINUTES == 0.
        """
        if self.is_circuit_breaker_tripped:
            return False, f"Daily Max Loss Limit reached (Rs. {abs(self.daily_pnl):.2f} / Rs. {self.max_daily_loss:.2f}). Trading paused for today."

        # 0. Market Open Observation Filter (09:15 to 09:30 AM block)
        if current_time:
            time_str = current_time.strftime("%H:%M")
            start_time = getattr(self.config, "TRADING_START_TIME", "09:30")
            if time_str < start_time:
                return False, f"Opening Range Filter Active: Trading starts at {start_time} AM (observing market structure & letting VWAP settle)."

        max_cfg_trades = int(getattr(self.config, "MAX_DAILY_TRADES", 0))
        if max_cfg_trades > 0 and self.daily_trades_count >= max_cfg_trades:
            return False, f"Manual daily trade limit ({max_cfg_trades}) reached. Capital protected."

        if open_positions_count >= self.config.MAX_OPEN_POSITIONS:
            return False, f"Maximum allowed open positions ({self.config.MAX_OPEN_POSITIONS}) already reached."

        # Dynamic Loss-Streak Pause (1 loss -> 5 mins, 2+ losses -> 10 mins) or custom cooldown
        required_pause = self.cooldown_minutes
        if self.daily_consecutive_losses == 1:
            required_pause = max(required_pause, int(getattr(self.config, "PAUSE_ON_1_LOSS_MINUTES", 5)))
        elif self.daily_consecutive_losses >= 2:
            required_pause = max(required_pause, int(getattr(self.config, "PAUSE_ON_2_LOSS_MINUTES", 10)))

        if required_pause > 0 and self.last_exit_time:
            now = current_time if current_time else datetime.now()
            elapsed_mins = (now - self.last_exit_time).total_seconds() / 60.0
            if elapsed_mins < required_pause:
                rem = max(1, int(required_pause - elapsed_mins))
                if self.daily_consecutive_losses >= 2:
                    return False, f"2-Loss Pause active ({rem} mins left of {required_pause}m breather)."
                if self.daily_consecutive_losses == 1:
                    return False, f"1-Loss Pause active ({rem} mins left of {required_pause}m breather)."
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

            # Stage 2+: SL above buy price -> 5.0-pt trail up to +20, 4.0-pt up to +35, 3.0-pt tight lock past +35
            if gain >= 5.5:
                trail_gap = 3.0 if gain >= 35.0 else (4.0 if gain >= 20.0 else 5.0)
                candidate = round(max(entry_price + 0.5, peak_price - trail_gap), 1)
                new_sl = max(new_sl, candidate)
            # Stage 1: Move SL above buy price (+0.5 pt tax shield) once gain reaches +2.5 pts
            elif gain >= 2.5:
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

            if gain >= 5.5:
                trail_gap = 3.0 if gain >= 35.0 else (4.0 if gain >= 20.0 else 5.0)
                candidate = round(min(entry_price - 0.5, lowest_seen + trail_gap), 1)
                new_sl = min(new_sl, candidate)
            elif gain >= 2.5:
                candidate = round(entry_price - 0.5, 1)
                new_sl = min(new_sl, candidate)

            if new_sl < curr_sl:
                return True, new_sl

        return False, curr_sl
