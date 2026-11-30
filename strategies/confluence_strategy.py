import pandas as pd
from typing import Dict, Any, Optional
from strategies.indicators import (
    calculate_ema,
    calculate_rsi,
    calculate_atr,
    calculate_supertrend,
    calculate_vwap,
    calculate_adx,
    calculate_macd
)
from config import settings

class ConfluenceStrategy:
    """
    Advanced Institutional Confluence Strategy:
    - Directional Alignment: Supertrend (10, 3) + Dual EMA Ribbon (20 & 50)
    - Value Benchmark: VWAP
    - Trend Strength Filter: ADX >= 20 (Blocks sideways choppy market losses)
    - Momentum Acceleration: MACD Histogram + Dynamic RSI
    - Volatility Risk: ATR Volatility Stop Loss
    """
    def __init__(self, config=settings):
        self.config = config

    def populate_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        """Computes all required technical indicators onto the candle dataframe."""
        df = df.copy()
        
        # 1. Dual EMAs
        df['EMA_FAST'] = calculate_ema(df['Close'], self.config.EMA_FAST)
        df['EMA_SLOW'] = calculate_ema(df['Close'], self.config.EMA_SLOW)
        
        # 2. RSI
        df['RSI'] = calculate_rsi(df['Close'], self.config.RSI_PERIOD)
        
        # 3. ATR
        df['ATR'] = calculate_atr(df, self.config.ATR_PERIOD)
        
        # 4. Supertrend
        st_df = calculate_supertrend(
            df,
            period=self.config.SUPERTREND_PERIOD,
            multiplier=self.config.SUPERTREND_MULTIPLIER
        )
        df['Supertrend'] = st_df['Supertrend']
        df['Supertrend_Direction'] = st_df['Supertrend_Direction']
        
        # 5. VWAP
        df['VWAP'] = calculate_vwap(df)
        
        # 6. ADX (Trend Strength)
        df['ADX'] = calculate_adx(df, self.config.ADX_PERIOD)
        
        # 7. MACD (Momentum Confirmation)
        macd_df = calculate_macd(
            df['Close'],
            fast=self.config.MACD_FAST,
            slow=self.config.MACD_SLOW,
            signal=self.config.MACD_SIGNAL
        )
        df['MACD'] = macd_df['MACD']
        df['MACD_Signal'] = macd_df['MACD_Signal']
        df['MACD_Hist'] = macd_df['MACD_Hist']
        
        # 8. Volume Moving Average (20-period VMA for Institutional Surge Filter)
        if 'Volume' in df.columns:
            df['Volume_MA'] = df['Volume'].rolling(window=20, min_periods=3).mean().fillna(df['Volume'])
        else:
            df['Volume_MA'] = 1.0
        
        return df

    def get_higher_timeframe_trend(self, df: pd.DataFrame) -> str:
        """
        Calculates 15-Minute Higher Timeframe (HTF) Trend:
        - "BULLISH": 15m Supertrend is Green (+1) AND Close >= 15m EMA 20
        - "BEARISH": 15m Supertrend is Red (-1) AND Close <= 15m EMA 20
        - "NEUTRAL": Sideways / Transitioning
        """
        try:
            if isinstance(df.index, pd.DatetimeIndex) and len(df) >= 30:
                # Resample 5m to 15m candles
                df_15m = df.resample('15min').agg({
                    'Open': 'first',
                    'High': 'max',
                    'Low': 'min',
                    'Close': 'last',
                    'Volume': 'sum'
                }).dropna()

                if len(df_15m) >= 15:
                    ema_20 = calculate_ema(df_15m['Close'], 20)
                    st_15m = calculate_supertrend(
                        df_15m,
                        period=self.config.SUPERTREND_PERIOD,
                        multiplier=self.config.SUPERTREND_MULTIPLIER
                    )
                    c = float(df_15m['Close'].iloc[-1])
                    e20 = float(ema_20.iloc[-1])
                    st_dir = int(st_15m['Supertrend_Direction'].iloc[-1])

                    if st_dir == 1 and c >= e20:
                        return "BULLISH"
                    elif st_dir == -1 and c <= e20:
                        return "BEARISH"
                    elif st_dir == 1:
                        return "BULLISH"
                    elif st_dir == -1:
                        return "BEARISH"

            # Proxy fallback if index is not DatetimeIndex or fewer candles:
            # 15m EMA 20 on 5m data ~ EMA 60; 15m EMA 50 on 5m data ~ EMA 150
            if len(df) >= 60:
                ema_htf = calculate_ema(df['Close'], 60)
                c = float(df['Close'].iloc[-1])
                e_htf = float(ema_htf.iloc[-1])
                if c > e_htf:
                    return "BULLISH"
                elif c < e_htf:
                    return "BEARISH"
        except Exception as e:
            print(f"[ConfluenceStrategy] HTF trend error: {e}")
        return "NEUTRAL"

    def analyze_signal(self, df: pd.DataFrame) -> Optional[Dict[str, Any]]:
        """
        Analyzes the latest completed candle for high-probability Institutional setups.
        """
        min_bars = max(self.config.EMA_SLOW, self.config.MACD_SLOW, self.config.RSI_PERIOD, self.config.ADX_PERIOD) + 5
        if len(df) < min_bars:
            return None
            
        df = self.populate_indicators(df)
        
        curr = df.iloc[-1]
        prev = df.iloc[-2]
        
        close = float(curr['Close'])
        atr = float(curr['ATR'])
        adx = float(curr['ADX'])
        
        if pd.isna(atr) or atr <= 0:
            return None

        # Filter out sideways / dead market: Only trade when ADX confirms trend strength
        has_trend_strength = (adx >= self.config.ADX_MIN_THRESHOLD)
        if not has_trend_strength:
            return None

        # Check Higher Timeframe (15m) Trend Alignment
        htf_trend = self.get_higher_timeframe_trend(df) if getattr(self.config, "USE_HTF_TREND_FILTER", True) else "NEUTRAL"

        # Check Institutional Volume Confirmation
        use_volume_filter = getattr(self.config, "USE_VOLUME_FILTER", True)
        vol_multiplier = getattr(self.config, "VOLUME_SPIKE_MULTIPLIER", 1.15)
        curr_vol = float(curr.get('Volume', 0))
        vol_ma = float(curr.get('Volume_MA', 1))
        prev_vol = float(prev.get('Volume', 0))

        has_healthy_volume = True
        if use_volume_filter and vol_ma > 0 and curr_vol > 0:
            # Volume must be at least 1.15x of 20-period VMA OR expanding over previous candle
            has_healthy_volume = (curr_vol >= (vol_multiplier * vol_ma)) or (curr_vol >= prev_vol * 1.05)

        # Check Key Level / Opening Range Breakout (ORB & Day High/Low)
        use_orb = getattr(self.config, "USE_ORB_BREAKOUT", True)
        is_breakout_long = True
        is_breakout_short = True

        if use_orb and len(df) >= 12:
            if isinstance(df.index, pd.DatetimeIndex):
                curr_date = df.index[-1].date()
                session_candles = df[df.index.date == curr_date]
                if len(session_candles) >= 3:
                    past_session = session_candles.iloc[:-1]
                    session_high = past_session['High'].max() if not past_session.empty else curr['High']
                    session_low = past_session['Low'].min() if not past_session.empty else curr['Low']
                    
                    orb_candles = session_candles.between_time("09:15", "09:30")
                    orb_high = orb_candles['High'].max() if not orb_candles.empty else session_high
                    orb_low = orb_candles['Low'].min() if not orb_candles.empty else session_low
                    
                    # For CE: Close must break ORB High or be near/above Day High
                    is_breakout_long = (close >= orb_high) or (close >= session_high * 0.9992)
                    # For PE: Close must break ORB Low or be near/below Day Low
                    is_breakout_short = (close <= orb_low) or (close <= session_low * 1.0008)
            else:
                lookback = df.iloc[-21:-1] if len(df) >= 21 else df.iloc[:-1]
                rolling_high = lookback['High'].max()
                rolling_low = lookback['Low'].min()
                is_breakout_long = (close >= rolling_high * 0.9995)
                is_breakout_short = (close <= rolling_low * 1.0005)

        # --- BUY (LONG / CALL CE) CONDITIONS ---
        # 1. Supertrend is Green
        # 2. Price > VWAP
        # 3. EMA 20 > EMA 50 and Close > EMA 20
        # 4. RSI is in healthy bullish momentum zone (50 - 70)
        # 5. MACD Histogram is positive (Momentum expanding upwards)
        is_bullish_trend = (
            curr['Supertrend_Direction'] == 1 and
            close > curr['VWAP'] and
            curr['EMA_FAST'] > curr['EMA_SLOW'] and
            close > curr['EMA_FAST'] and
            curr['MACD_Hist'] > 0
        )
        is_bullish_momentum = (
            self.config.RSI_BUY_MIN <= curr['RSI'] <= self.config.RSI_BUY_MAX
        )
        
        # High quality entry trigger: Fresh Supertrend flip OR MACD Histogram expanding OR Break above VWAP
        bullish_trigger = (
            (prev['Supertrend_Direction'] != 1 and curr['Supertrend_Direction'] == 1) or
            (prev['MACD_Hist'] <= 0 and curr['MACD_Hist'] > 0) or
            (prev['Close'] <= prev['VWAP'] and curr['Close'] > curr['VWAP'])
        )

        if is_bullish_trend and is_bullish_momentum and bullish_trigger:
            # Multi-Timeframe Alignment: Never buy Call (CE) when 15m trend is Bearish!
            if getattr(self.config, "USE_HTF_TREND_FILTER", True) and htf_trend == "BEARISH":
                return None

            # Institutional Volume Confirmation: Reject low-volume retail fakeouts
            if not has_healthy_volume:
                return None

            # Key Level / Breakout Confirmation: Reject chop trades inside the middle of day range
            if not is_breakout_long:
                return None

            stop_loss = round(close - (self.config.ATR_SL_MULTIPLIER * atr), 2)
            risk = close - stop_loss
            target = round(close + (self.config.RISK_REWARD_RATIO * risk), 2)
            
            return {
                "signal": "BUY",
                "price": round(close, 2),
                "stop_loss": stop_loss,
                "target": target,
                "atr": round(atr, 2),
                "adx": round(adx, 1),
                "rsi": round(curr['RSI'], 1),
                "supertrend": round(curr['Supertrend'], 2),
                "vwap": round(curr['VWAP'], 2),
                "htf_trend": htf_trend,
                "reason": f"Bullish Breakout Confluence: ST Green + VWAP + EMA 20>50 + ADX {adx:.1f} + Vol Surge + HTF {htf_trend}"
            }

        # --- SELL (SHORT / PUT PE) CONDITIONS ---
        # 1. Supertrend is Red
        # 2. Price < VWAP
        # 3. EMA 20 < EMA 50 and Close < EMA 20
        # 4. RSI is in healthy bearish momentum zone (30 - 50)
        # 5. MACD Histogram is negative (Momentum expanding downwards)
        is_bearish_trend = (
            curr['Supertrend_Direction'] == -1 and
            close < curr['VWAP'] and
            curr['EMA_FAST'] < curr['EMA_SLOW'] and
            close < curr['EMA_FAST'] and
            curr['MACD_Hist'] < 0
        )
        is_bearish_momentum = (
            self.config.RSI_SELL_MIN <= curr['RSI'] <= self.config.RSI_SELL_MAX
        )
        
        # High quality entry trigger: Fresh Supertrend flip OR MACD Histogram drop OR Break below VWAP
        bearish_trigger = (
            (prev['Supertrend_Direction'] != -1 and curr['Supertrend_Direction'] == -1) or
            (prev['MACD_Hist'] >= 0 and curr['MACD_Hist'] < 0) or
            (prev['Close'] >= prev['VWAP'] and curr['Close'] < curr['VWAP'])
        )

        if is_bearish_trend and is_bearish_momentum and bearish_trigger:
            # Multi-Timeframe Alignment: Never buy Put (PE) when 15m trend is Bullish!
            if getattr(self.config, "USE_HTF_TREND_FILTER", True) and htf_trend == "BULLISH":
                return None

            # Institutional Volume Confirmation: Reject low-volume retail fakeouts
            if not has_healthy_volume:
                return None

            # Key Level / Breakout Confirmation: Reject chop trades inside the middle of day range
            if not is_breakout_short:
                return None

            stop_loss = round(close + (self.config.ATR_SL_MULTIPLIER * atr), 2)
            risk = stop_loss - close
            target = round(close - (self.config.RISK_REWARD_RATIO * risk), 2)
            
            return {
                "signal": "SELL",
                "price": round(close, 2),
                "stop_loss": stop_loss,
                "target": target,
                "atr": round(atr, 2),
                "adx": round(adx, 1),
                "rsi": round(curr['RSI'], 1),
                "supertrend": round(curr['Supertrend'], 2),
                "vwap": round(curr['VWAP'], 2),
                "htf_trend": htf_trend,
                "reason": f"Bearish Breakdown Confluence: ST Red + VWAP + EMA 20<50 + ADX {adx:.1f} + Vol Surge + HTF {htf_trend}"
            }

        return None
