import time
import pyotp
from typing import Optional, Dict, Any
from config import settings

class KotakNeoBroker:
    """
    Kotak Neo Trade API v2 Integration:
    - Automated 2FA login using pyotp and Kotak Neo v2 TOTP SDK.
    - Live Option LTP & Quotes fetching for 100% authentic pricing.
    - Order execution (Intraday MIS / Normal CNC).
    - Position and Margin checking.
    """
    def __init__(self, config=settings):
        self.config = config
        self.client = None
        self.is_authenticated = False
        self._oc_cache = None
        self._oc_time = 0.0
        self._last_reconnect_attempt = 0.0

    def _try_reconnect(self) -> bool:
        """Attempts a throttled TOTP re-login if the mid-day broker session expired."""
        now_ts = time.time()
        if (now_ts - self._last_reconnect_attempt) < 60:
            return False
        self._last_reconnect_attempt = now_ts
        print("[KotakNeoBroker] Session refresh triggered. Re-authenticating...")
        return self.connect()

    def connect(self) -> bool:
        """Authenticates with Kotak Neo Trade API v2 using Consumer Key, TOTP & MPIN."""
        if not self.config.KOTAK_CONSUMER_KEY or not self.config.KOTAK_MOBILE_NUMBER:
            print("[KotakNeoBroker] Credentials not set. Running in Mock/Paper mode.")
            return False

        try:
            from neo_api_client import NeoAPI
            
            self.client = NeoAPI(
                consumer_key=self.config.KOTAK_CONSUMER_KEY,
                environment=self.config.KOTAK_ENVIRONMENT
            )
            
            print("[KotakNeoBroker] Initiating Kotak Neo v2 TOTP Login...")
            # Step 1: Generate dynamic TOTP code
            if self.config.KOTAK_TOTP_KEY:
                totp = pyotp.TOTP(self.config.KOTAK_TOTP_KEY).now()
            else:
                print("[KotakNeoBroker] Error: KOTAK_TOTP_KEY is required for automated 2FA login.")
                return False

            # Step 2: TOTP Login
            self.client.totp_login(
                mobile_number=self.config.KOTAK_MOBILE_NUMBER,
                ucc=self.config.KOTAK_UCC,
                totp=totp
            )
            
            # Step 3: Validate MPIN
            self.client.totp_validate(mpin=self.config.KOTAK_MPIN)
            self.is_authenticated = True
            print("[KotakNeoBroker] Connected to Kotak Neo Live Account successfully!")
            return True

        except Exception as e:
            print(f"[KotakNeoBroker] Authentication error: {e}")
            self.is_authenticated = False
            return False

    def _fetch_option_chain(self) -> Optional[Dict[str, Any]]:
        """Fetches and caches (10s) the NIFTY option chain with automatic session reconnect."""
        if not self.is_authenticated or self.client is None:
            return None

        now_ts = time.time()
        if self._oc_cache and (now_ts - self._oc_time) < 10:
            return self._oc_cache

        for attempt in range(2):
            try:
                resp = self.client.option_chain(exchange="nse_fo", underlying="NIFTY")
                if resp and isinstance(resp, dict) and ("call" in resp or "put" in resp):
                    self._oc_cache = resp
                    self._oc_time = now_ts
                    return resp
                if attempt == 0 and self._try_reconnect():
                    continue
                return None
            except Exception as e:
                if attempt == 0 and self._try_reconnect():
                    continue
                print(f"[KotakNeoBroker] Error fetching option_chain: {e}")
                return None
        return None

    def get_option_contract(self, strike: int, option_type: str) -> Optional[Dict[str, Any]]:
        """
        Resolves the nearest-expiry NIFTY option contract from Kotak Neo option_chain,
        returning trading_symbol (e.g. NIFTY26D2225550PE), live LTP, expiry, volume, and OI.
        """
        oc = self._fetch_option_chain()
        if not oc:
            return None

        try:
            contracts = oc.get("call" if option_type.upper() == "CE" else "put", [])
            strike_str = str(int(strike))
            today_str = self.config.get_now_ist().strftime("%Y-%m-%d")
            matches = []
            for item in contracts:
                inst = item.get("inst", {})
                if str(inst.get("strkPrc")) == strike_str:
                    quote = item.get("quote", {})
                    oi = item.get("oi", {})
                    ltp_raw = quote.get("ltp")
                    ltp = float(ltp_raw) if ltp_raw is not None else 0.0
                    exp = str(inst.get("exp", "9999-99-99"))
                    matches.append({
                        "trading_symbol": str(inst.get("symbol", "")),
                        "neo_symbol": str(inst.get("neoSymbol", "")),
                        "ltp": ltp,
                        "expiry": exp,
                        "volume": int(float(quote.get("vol") or 0)),
                        "oi": int(float(oi.get("cur") or 0)),
                    })

            if not matches:
                return None
            # Prefer nearest active expiry >= today
            upcoming = [m for m in matches if m["expiry"] >= today_str]
            pool = upcoming if upcoming else matches
            pool.sort(key=lambda m: m["expiry"])
            return pool[0]
        except Exception as e:
            print(f"[KotakNeoBroker] Could not parse option contract for {strike} {option_type}: {e}")
        return None

    def get_live_option_ltp(self, strike: int, option_type: str) -> Optional[float]:
        """Fetches real-time LTP of the nearest-expiry NIFTY option contract."""
        contract = self.get_option_contract(strike, option_type)
        if contract and contract.get("ltp", 0.0) > 0:
            return contract["ltp"]
        return None

    def get_live_nifty_spot(self) -> Optional[float]:
        """
        Fetches real-time Nifty 50 Spot LTP directly from Kotak Neo (0-sec lag)
        using option_chain['spot'] first, falling back to nse_cm quotes.
        """
        if not self.is_authenticated or self.client is None:
            return None
        oc = self._fetch_option_chain()
        if oc and isinstance(oc, dict):
            spot_info = oc.get("spot")
            if isinstance(spot_info, dict) and spot_info.get("ltp") is not None:
                try:
                    val = float(spot_info["ltp"])
                    if val > 1000:
                        return val
                except (ValueError, TypeError):
                    pass
        try:
            q = self.client.quotes(
                instrument_tokens=[{"instrument_token": "Nifty 50", "exchange_segment": "nse_cm"}],
                quote_type="ltp",
            )
            if isinstance(q, list) and q and q[0].get("ltp") is not None:
                val = float(q[0]["ltp"])
                if val > 1000:
                    return val
        except Exception:
            pass
        return None

    def get_nifty_oi_sentiment(self, spot_price: float, num_strikes: int = 3) -> Optional[Dict[str, Any]]:
        """
        Analyzes live ATM +- num_strikes Option Chain Open Interest & Volume
        to detect real-time short-covering / institutional positioning.
        """
        oc = self._fetch_option_chain()
        if not oc or not isinstance(oc, dict) or spot_price <= 0:
            return None

        step = getattr(self.config, "ATM_STRIKE_STEP", 50)
        atm = int(round(spot_price / step) * step)
        target_strikes = {str(atm + k * step) for k in range(-num_strikes, num_strikes + 1)}
        today_str = self.config.get_now_ist().strftime("%Y-%m-%d")

        def _agg_side(items):
            # Group by strike and pick nearest upcoming expiry per strike
            by_strike = {}
            for item in items or []:
                inst = item.get("inst", {})
                s_str = str(inst.get("strkPrc", ""))
                if s_str not in target_strikes:
                    continue
                exp = str(inst.get("exp", "9999-99-99"))
                if exp < today_str:
                    continue
                if s_str not in by_strike or exp < by_strike[s_str][0]:
                    by_strike[s_str] = (exp, item)

            tot_oi = 0.0
            tot_prev_oi = 0.0
            tot_vol = 0.0
            for _, item in by_strike.values():
                oi_d = item.get("oi", {}) or {}
                q_d = item.get("quote", {}) or {}
                tot_oi += float(oi_d.get("cur") or 0.0)
                tot_prev_oi += float(oi_d.get("prev") or 0.0)
                tot_vol += float(q_d.get("vol") or 0.0)
            return tot_oi, tot_prev_oi, tot_vol

        try:
            ce_oi, ce_prev, ce_vol = _agg_side(oc.get("call", []))
            pe_oi, pe_prev, pe_vol = _agg_side(oc.get("put", []))
            if ce_oi <= 0 and pe_oi <= 0:
                return None

            pcr = round(pe_oi / ce_oi, 2) if ce_oi > 0 else 1.0
            ce_unwinding = ce_prev > 0 and ce_oi < ce_prev
            pe_unwinding = pe_prev > 0 and pe_oi < pe_prev

            if pcr >= 1.15 or (ce_unwinding and pe_oi >= ce_oi):
                bias = "BULLISH"
            elif pcr <= 0.85 or (pe_unwinding and ce_oi >= pe_oi):
                bias = "BEARISH"
            else:
                bias = "NEUTRAL"

            return {
                "bias": bias,
                "pcr": pcr,
                "ce_oi": int(ce_oi),
                "pe_oi": int(pe_oi),
                "ce_vol": int(ce_vol),
                "pe_vol": int(pe_vol),
                "ce_unwinding": ce_unwinding,
                "pe_unwinding": pe_unwinding,
            }
        except Exception:
            return None

    def place_option_order(
        self,
        trading_symbol: str,
        transaction_type: str,  # "B" for Buy, "S" for Sell
        quantity: int,
        order_type: str = "MKT",
        price: str = "0",
        product: str = "MIS",
        exchange_segment: str = "nse_fo"
    ) -> Optional[Dict[str, Any]]:
        """Places a real NIFTY F&O option order on Kotak Neo API v2."""
        if not self.is_authenticated or self.client is None:
            print("[KotakNeoBroker] Not authenticated. Cannot place live F&O order.")
            return None
        if not trading_symbol or int(quantity) <= 0 or transaction_type not in ("B", "S"):
            print(f"[KotakNeoBroker] Invalid order params: {trading_symbol} {transaction_type} qty={quantity}")
            return None

        try:
            order_res = self.client.place_order(
                exchange_segment=exchange_segment,
                product=product,
                price=str(price),
                order_type=order_type,
                quantity=str(int(quantity)),
                validity="DAY",
                trading_symbol=trading_symbol,
                transaction_type=transaction_type
            )
            print(f"[KotakNeoBroker] LIVE F&O Order ({transaction_type} {quantity}x {trading_symbol}): {order_res}")
            return order_res
        except Exception as e:
            print(f"[KotakNeoBroker] Live F&O order failed for {trading_symbol}: {e}")
            return None

    def place_order(
        self,
        symbol: str,
        transaction_type: str,  # "B" for Buy, "S" for Sell
        quantity: int,
        order_type: str = "MKT",
        price: str = "0",
        product: str = "MIS",
        exchange_segment: str = "NSE"
    ) -> Optional[Dict[str, Any]]:
        """Places live order on Kotak Neo API (supports both NSE equity and nse_fo options)."""
        clean_symbol = symbol.replace(".NS", "-EQ") if exchange_segment == "NSE" else symbol
        return self.place_option_order(
            trading_symbol=clean_symbol,
            transaction_type=transaction_type,
            quantity=quantity,
            order_type=order_type,
            price=price,
            product=product,
            exchange_segment=exchange_segment
        )
