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
