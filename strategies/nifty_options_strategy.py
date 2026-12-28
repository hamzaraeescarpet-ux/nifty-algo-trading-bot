import pandas as pd
from datetime import datetime
from typing import Dict, Any, Optional
from strategies.confluence_strategy import ConfluenceStrategy
from config import settings

class NiftyOptionsStrategy:
    """
    Translates Nifty 50 Index Confluence Signals into ATM Options Contracts:
    - Bullish Signal -> Buys ATM CALL (CE)
    - Bearish Signal -> Buys ATM PUT (PE)
    - Fetches Real Live Market LTP via Kotak Neo API when connected.
    - Fallback: Calculates realistic DTE-aware Decay Premium (Mon ~75-85, Thu ~25-35).
    """
    def __init__(self, config=settings, broker=None):
        self.config = config
        self.broker = broker
        self.base_strategy = ConfluenceStrategy(config=config)

    def get_atm_strike(self, spot_price: float) -> int:
        """Finds the closest ATM Strike rounded to 50 points."""
        step = self.config.ATM_STRIKE_STEP
        return int(round(spot_price / step) * step)

    def estimate_atm_premium(self, spot_price: float, atr: float, current_time: Optional[datetime] = None) -> float:
        """
        Calculates realistic ATM option premium based on Day-to-Expiry (DTE) decay:
        Weekly expiry is Thursday (weekday = 3).
        - Friday (DTE 6): ~Rs. 160-180
        - Monday (DTE 3): ~Rs. 75-90 (Matches real market prices!)
        - Tuesday (DTE 2): ~Rs. 60-75
        - Wednesday (DTE 1): ~Rs. 40-55
        - Thursday Expiry (DTE 0): ~Rs. 20-35
        """
        now = current_time if current_time else datetime.now()
        weekday = now.weekday() if hasattr(now, 'weekday') else 0
        
        dte_multipliers = {
            4: 0.0070,  # Friday (far expiry)
            0: 0.0033,  # Monday (~Rs. 75-85 for 25,600 spot)
            1: 0.0026,  # Tuesday (~Rs. 60-70)
            2: 0.0019,  # Wednesday (~Rs. 45-50)
            3: 0.0012   # Thursday Expiry (~Rs. 25-35)
        }
        base_pct = dte_multipliers.get(weekday, 0.0035)
        estimated_premium = spot_price * base_pct
        return round(max(15.0, estimated_premium), 1)

    def generate_option_signal(self, df: pd.DataFrame) -> Optional[Dict[str, Any]]:
        """
        Analyzes Nifty 50 Index + Live Option Chain OI and returns an Options Trade Contract if signal triggers.
        """
        oi_sentiment = None
        if getattr(self.config, "USE_OI_SENTIMENT_FILTER", True) and self.broker and hasattr(self.broker, "get_nifty_oi_sentiment"):
            try:
                latest_spot = float(df["Close"].iloc[-1]) if df is not None and not df.empty else 0.0
                if latest_spot > 0:
                    oi_sentiment = self.broker.get_nifty_oi_sentiment(latest_spot)
            except Exception:
                oi_sentiment = None

        index_signal = self.base_strategy.analyze_signal(df, oi_sentiment=oi_sentiment)
        if not index_signal:
            return None

        spot_price = index_signal["price"]
        index_sl = index_signal["stop_loss"]
        atr = index_signal["atr"]
        direction = index_signal["signal"]

        atm_strike = self.get_atm_strike(spot_price)
        option_type = "CE" if direction == "BUY" else "PE"
        contract_name = f"NIFTY {atm_strike} {option_type}"

        # 1. First priority: Try fetching real-time market LTP from Kotak Neo Broker
        live_ltp = None
        if self.broker and hasattr(self.broker, "get_live_option_ltp"):
            live_ltp = self.broker.get_live_option_ltp(atm_strike, option_type)

        if live_ltp and live_ltp > 5.0:
            option_entry_price = round(live_ltp, 1)
            price_source = "Kotak Neo Live LTP"
        else:
            latest_ts = df.index[-1] if hasattr(df, "index") and not df.empty else None
            option_entry_price = self.estimate_atm_premium(spot_price, atr, current_time=latest_ts)
            price_source = "DTE-Decay Realistic Model"
        
        # Calculate Option Stop-Loss & Target using Delta (0.5 for ATM)
        index_risk = abs(spot_price - index_sl)
        raw_option_risk = round(index_risk * self.config.OPTION_DELTA, 1)
        # Tight Initial Risk Cap: 3.0 pts at entry (Rs. 75 max risk/lot) until trailing SL moves above buy price
        base_sl_cap = getattr(self.config, "OPTION_MAX_SL_POINTS", 3.0)
        high_prem_sl_cap = getattr(self.config, "OPTION_HIGH_PREMIUM_SL_POINTS", 3.0)
        max_allowed_sl_points = high_prem_sl_cap if option_entry_price >= 120.0 else base_sl_cap
        option_risk = min(raw_option_risk, max_allowed_sl_points)
        option_risk = max(2.5, option_risk)

        option_sl = round(max(2.0, option_entry_price - option_risk), 1)
        unlimited_runner = bool(getattr(self.config, "OPTION_UNLIMITED_RUNNER", True))
        if unlimited_runner:
            option_target = 0.0
        else:
            min_target_pts = getattr(self.config, "OPTION_MIN_TARGET_POINTS", 15.0)
            option_target = round(option_entry_price + max(min_target_pts, option_risk * self.config.RISK_REWARD_RATIO), 1)

        return {
            "signal": "BUY",
            "option_action": f"BUY_{option_type}",
            "instrument": contract_name,
            "underlying_symbol": "^NSEI",
            "underlying_price": spot_price,
            "strike": atm_strike,
            "option_type": option_type,
            "price": option_entry_price,
            "price_source": price_source,
            "stop_loss": option_sl,
            "target": option_target,
            "unlimited_runner": unlimited_runner,
            "option_risk_per_share": option_risk,
            "index_atr": atr,
            "lot_size": self.config.OPTION_LOT_SIZE,
            "reason": f"Nifty Index {direction} -> {contract_name} Triggered ({index_signal['reason']})"
        }
