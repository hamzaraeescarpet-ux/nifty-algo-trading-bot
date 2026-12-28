import time
import pandas as pd
import yfinance as yf
from datetime import datetime, timedelta
from typing import Optional
from config import settings

class MarketDataFetcher:
    """
    Fetches real-time and historical market data for Indian Equities.
    Uses Yahoo Finance (.NS tickers) for paper trading & backtesting,
    with built-in caching and validation.
    """
    def __init__(self, config=settings):
        self.config = config

    def get_historical_data(
        self,
        symbol: str,
        interval: str = "5m",
        period: str = "5d"
    ) -> Optional[pd.DataFrame]:
        """
        Fetches historical intraday/daily candle data.
        Yahoo Finance intraday limits:
        - 5m: up to 60 days
        - 15m: up to 60 days
        - 1d: up to many years
        """
        # Ensure NSE suffix
        ticker = symbol if symbol.endswith(".NS") or symbol.startswith("^") else f"{symbol}.NS"

        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                df = yf.download(
                    tickers=ticker,
                    period=period,
                    interval=interval,
                    progress=False,
                    auto_adjust=True
                )

                if df is None or df.empty or len(df) < 20:
                    if attempt < max_attempts:
                        time.sleep(2)
                        continue
                    print(f"[DataFetcher] Warning: No/insufficient data received for {ticker}")
                    return None

                # Handle MultiIndex columns if returned by newer yfinance versions
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)

                # Standardize column names
                df = df[['Open', 'High', 'Low', 'Close', 'Volume']].copy()
                df.dropna(inplace=True)

                # Spot Index (^NSEI) returns Volume=0 on Yahoo Finance; enrich Proxy_Volume from NIFTYBEES.NS
                if ticker == "^NSEI" and df['Volume'].sum() == 0 and isinstance(df.index, pd.DatetimeIndex):
                    try:
                        bees_df = yf.download(
                            tickers="NIFTYBEES.NS",
                            period=period,
                            interval=interval,
                            progress=False,
                            auto_adjust=True
                        )
                        if bees_df is not None and not bees_df.empty:
                            if isinstance(bees_df.columns, pd.MultiIndex):
                                bees_df.columns = bees_df.columns.get_level_values(0)
                            if 'Volume' in bees_df.columns:
                                b_vol = bees_df['Volume'].copy()
                                if getattr(b_vol.index, "tz", None) is not None and getattr(df.index, "tz", None) is None:
                                    b_vol.index = b_vol.index.tz_localize(None)
                                elif getattr(b_vol.index, "tz", None) is None and getattr(df.index, "tz", None) is not None:
                                    b_vol.index = b_vol.index.tz_localize(df.index.tz)
                                elif getattr(b_vol.index, "tz", None) is not None and b_vol.index.tz != df.index.tz:
                                    b_vol.index = b_vol.index.tz_convert(df.index.tz)
                                df['Proxy_Volume'] = b_vol.reindex(
                                    df.index, method='nearest', tolerance=pd.Timedelta('5min')
                                ).fillna(0)
                    except Exception:
                        pass

                return df

            except Exception as e:
                if attempt < max_attempts:
                    time.sleep(2)
                    continue
                print(f"[DataFetcher] Error fetching data for {ticker}: {e}")
                return None
        return None

    def get_latest_candle(self, symbol: str, interval: str = "5m") -> Optional[pd.Series]:
        """Fetches the latest completed candle for real-time paper trading updates."""
        df = self.get_historical_data(symbol, interval=interval, period="1d")
        if df is not None and not df.empty:
            return df.iloc[-1]
        return None

    @staticmethod
    def merge_live_spot_candle(df: pd.DataFrame, live_spot: Optional[float], now_ist: Optional[datetime] = None, bar_minutes: int = 5) -> pd.DataFrame:
        """
        Eliminates Yahoo Finance 1-3 minute candle lag by patching/appending the
        active 5m bar using real-time Kotak Neo Nifty 50 Spot LTP.
        """
        if df is None or df.empty or live_spot is None or live_spot <= 1000:
            return df
        if not isinstance(df.index, pd.DatetimeIndex):
            return df

        now_dt = now_ist or settings.get_now_ist()
        bucket_min = (now_dt.minute // bar_minutes) * bar_minutes
        bucket_ts = now_dt.replace(minute=bucket_min, second=0, microsecond=0)

        out = df.copy()
        if out.index.tz is None:
            out.index = out.index.tz_localize(settings.IST)
        elif out.index.tz != settings.IST:
            out.index = out.index.tz_convert(settings.IST)

        last_ts = out.index[-1]
        spot_val = round(float(live_spot), 2)

        if last_ts == bucket_ts:
            out.iloc[-1, out.columns.get_loc('Close')] = spot_val
            out.iloc[-1, out.columns.get_loc('High')] = max(float(out.iloc[-1]['High']), spot_val)
            out.iloc[-1, out.columns.get_loc('Low')] = min(float(out.iloc[-1]['Low']), spot_val)
        elif last_ts < bucket_ts:
            new_row = {col: 0.0 for col in out.columns}
            new_row['Open'] = spot_val
            new_row['High'] = spot_val
            new_row['Low'] = spot_val
            new_row['Close'] = spot_val
            if 'Proxy_Volume' in out.columns and len(out) > 0:
                new_row['Proxy_Volume'] = float(out['Proxy_Volume'].iloc[-1])
            new_df = pd.DataFrame([new_row], index=pd.DatetimeIndex([bucket_ts], tz=settings.IST))
            out = pd.concat([out, new_df])

        return out
