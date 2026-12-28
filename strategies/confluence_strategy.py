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
        
        # 8. Volume Moving Average (uses direct Volume or Proxy_Volume from NIFTYBEES.NS)
        if 'Volume' in df.columns and df['Volume'].sum() > 0:
            df['Effective_Volume'] = df['Volume']
            df['Volume_Source'] = 'DIRECT'
        elif 'Proxy_Volume' in df.columns and df['Proxy_Volume'].sum() > 0:
            df['Effective_Volume'] = df['Proxy_Volume']
            df['Volume_Source'] = 'PROXY'
        else:
            df['Effective_Volume'] = 0.0
            df['Volume_Source'] = 'NONE'

        df['Volume_MA'] = df['Effective_Volume'].rolling(window=20, min_periods=3).mean().fillna(df['Effective_Volume'])
        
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

    def analyze_signal(self, df: pd.DataFrame, oi_sentiment: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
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

        # Top/Bottom Overextension Guard: avoid chasing moves already stretched > 2.8x ATR from EMA 20
        max_ema_dist_atr = float(getattr(self.config, "MAX_EMA_DIST_ATR", 2.8))
        ema_fast_val = float(curr['EMA_FAST'])
        if max_ema_dist_atr > 0 and abs(close - ema_fast_val) > (max_ema_dist_atr * atr):
            return None

        # Micro 3-bar swing high/low & MACD expansion check (Agile Momentum Bypass for swing markets)
        h3 = float(df['High'].iloc[-4:-1].max()) if len(df) >= 4 else float(prev['High'])
        l3 = float(df['Low'].iloc[-4:-1].min()) if len(df) >= 4 else float(prev['Low'])
        curr_macd = float(curr['MACD_Hist'])
        prev_macd = float(prev['MACD_Hist'])
        is_micro_breakout = (close > h3) or (close < l3)
        is_macd_accelerating = abs(curr_macd) > abs(prev_macd)

        # Tight-Box Volatility Squeeze Breakout (catches first explosion out of 40-min consolidation)
        squeeze_long = False
        squeeze_short = False
        if getattr(self.config, "USE_SQUEEZE_BREAKOUT", True) and len(df) >= 10:
            box_df = df.iloc[-9:-1]
            box_high = float(box_df['High'].max())
            box_low = float(box_df['Low'].min())
            avg_box_atr = float(box_df['ATR'].mean())
            is_tight_box = avg_box_atr > 0 and (box_high - box_low) <= (1.8 * avg_box_atr)
            open_p = float(curr['Open'])
            if is_tight_box:
                squeeze_long = (
                    close > box_high
                    and (close - open_p) >= (0.45 * atr)
                    and close > float(curr['VWAP'])
                    and curr_macd > prev_macd
                    and (self.config.RSI_BUY_MIN <= curr['RSI'] <= self.config.RSI_BUY_MAX)
                )
                squeeze_short = (
                    close < box_low
                    and (open_p - close) >= (0.45 * atr)
                    and close < float(curr['VWAP'])
                    and curr_macd < prev_macd
                    and (self.config.RSI_SELL_MIN <= curr['RSI'] <= self.config.RSI_SELL_MAX)
                )

        # Agile Strength Filter: Allow when ADX confirms trend, MACD breaks 3-bar swing, OR Tight-Box Squeeze explodes
        has_trend_strength = (
            (adx >= self.config.ADX_MIN_THRESHOLD)
            or (is_macd_accelerating and is_micro_breakout)
            or squeeze_long
            or squeeze_short
        )
        if not has_trend_strength:
            return None

        # Check Higher Timeframe (15m) Trend Alignment
        htf_trend = self.get_higher_timeframe_trend(df) if getattr(self.config, "USE_HTF_TREND_FILTER", True) else "NEUTRAL"

        # Check Institutional Volume Confirmation (supports Direct Volume or NIFTYBEES Proxy_Volume)
        use_volume_filter = getattr(self.config, "USE_VOLUME_FILTER", True)
        vol_multiplier = getattr(self.config, "VOLUME_SPIKE_MULTIPLIER", 1.15)
        vol_source = str(curr.get('Volume_Source', 'NONE'))
        curr_vol = float(curr.get('Effective_Volume', 0))
        vol_ma = float(curr.get('Volume_MA', 1))
        prev_vol = float(prev.get('Effective_Volume', 0))

        has_healthy_volume = True
        if use_volume_filter and vol_ma > 0 and curr_vol > 0:
            if vol_source == 'PROXY':
                # ETF proxy filters out dead/illiquid lunch chop (<0.50x MA) without blocking steady index rallies
                has_healthy_volume = (curr_vol >= (0.50 * vol_ma)) or (curr_vol >= prev_vol * 0.90)
            else:
                has_healthy_volume = (curr_vol >= (vol_multiplier * vol_ma)) or (curr_vol >= prev_vol * 1.05)
        elif use_volume_filter and vol_source == 'PROXY' and curr_vol == 0 and vol_ma > 0:
            # Explicit zero volume on a live proxy-enabled feed indicates illiquid/halted bar
            has_healthy_volume = False

        # Check Key Level / Opening Range Breakout (ORB & Previous Day High/Low PDH/PDL)
        use_orb = getattr(self.config, "USE_ORB_BREAKOUT", True)
        use_pdh_pdl = getattr(self.config, "USE_PDH_PDL_BREAKOUT", True)
        is_breakout_long = True
        is_breakout_short = True
        fresh_orb_long = False
        fresh_orb_short = False
        fresh_pdh_breakout = False
        fresh_pdl_breakdown = False

        if len(df) >= 12 and isinstance(df.index, pd.DatetimeIndex):
            curr_date = df.index[-1].date()
            session_candles = df[df.index.date == curr_date]
            prev_close = float(prev['Close'])

            if use_pdh_pdl:
                prev_days_df = df[df.index.date < curr_date]
                if not prev_days_df.empty:
                    prev_date = prev_days_df.index[-1].date()
                    prev_session = prev_days_df[prev_days_df.index.date == prev_date]
                    pdh = float(prev_session['High'].max())
                    pdl = float(prev_session['Low'].min())
                    fresh_pdh_breakout = prev_close <= pdh and close > pdh
                    fresh_pdl_breakdown = prev_close >= pdl and close < pdl

            if len(session_candles) >= 4:
                past_session = session_candles.iloc[:-1]
                session_high = float(past_session['High'].max()) if not past_session.empty else float(curr['High'])
                session_low = float(past_session['Low'].min()) if not past_session.empty else float(curr['Low'])

                orb_candles = session_candles.between_time("09:15", "09:30")
                orb_high = float(orb_candles['High'].max()) if not orb_candles.empty else session_high
                orb_low = float(orb_candles['Low'].min()) if not orb_candles.empty else session_low

                fresh_orb_long = (prev_close <= orb_high and close > orb_high) or (close > session_high)
                fresh_orb_short = (prev_close >= orb_low and close < orb_low) or (close < session_low)

                if use_orb:
                    # Allow breakout beyond ORB/PDH/Squeeze OR continuation aligned with 15m HTF
                    is_breakout_long = (close >= orb_high) or (close >= session_high * 0.999) or fresh_pdh_breakout or squeeze_long or (htf_trend == "BULLISH")
                    is_breakout_short = (close <= orb_low) or (close <= session_low * 1.001) or fresh_pdl_breakdown or squeeze_short or (htf_trend == "BEARISH")

        # Live Kotak Option Chain OI Sentiment & Short-Covering check
        oi_bias = str(oi_sentiment.get("bias", "NEUTRAL")).upper() if isinstance(oi_sentiment, dict) else "NEUTRAL"
        oi_pcr = float(oi_sentiment.get("pcr", 1.0)) if isinstance(oi_sentiment, dict) else 1.0
        use_oi = getattr(self.config, "USE_OI_SENTIMENT_FILTER", True) and isinstance(oi_sentiment, dict)

        # --- BUY (LONG / CALL CE) CONDITIONS ---
        # 1. Supertrend is Green
        # 2. Price > VWAP (or Session TWAP)
        # 3. Price > EMA 20 AND (EMA 20 > EMA 50 OR EMA 20 sloping upward)
        # 4. RSI is in healthy bullish momentum zone (48 - 74)
        # 5. MACD Histogram is positive
        is_bullish_trend = (
            curr['Supertrend_Direction'] == 1 and
            close > curr['VWAP'] and
            close > curr['EMA_FAST'] and
            (curr['EMA_FAST'] > curr['EMA_SLOW'] or curr['EMA_FAST'] > prev['EMA_FAST']) and
            curr['MACD_Hist'] > 0
        )
        is_bullish_momentum = (
            self.config.RSI_BUY_MIN <= curr['RSI'] <= self.config.RSI_BUY_MAX
        )
        
        # Entry trigger: Fresh Supertrend flip OR MACD expanding OR Break above VWAP OR Fresh ORB/3-bar breakout
        bullish_trigger = (
            (prev['Supertrend_Direction'] != 1 and curr['Supertrend_Direction'] == 1) or
            (prev['MACD_Hist'] <= 0 and curr['MACD_Hist'] > 0) or
            (prev['Close'] <= prev['VWAP'] and curr['Close'] > curr['VWAP']) or
            fresh_orb_long or
            fresh_pdh_breakout or
            squeeze_long or
            (close > h3 and curr_macd > prev_macd)
        )

        if ((is_bullish_trend and is_bullish_momentum) or squeeze_long) and bullish_trigger:
            if use_oi and oi_bias == "BEARISH" and oi_pcr <= 0.75:
                return None

            # Multi-Timeframe Alignment: Allow V-reversal/PDH/Squeeze/OI-Short-Covering immediate entry
            oi_bull_boost = use_oi and oi_bias == "BULLISH" and adx >= 19.0
            strong_v_reversal = ((adx >= 22.0 or fresh_pdh_breakout or squeeze_long or oi_bull_boost) and has_healthy_volume and is_breakout_long)
            if getattr(self.config, "USE_HTF_TREND_FILTER", True) and htf_trend == "BEARISH" and not strong_v_reversal:
                return None

            # Institutional Volume Confirmation: Reject low-volume retail fakeouts
            if not has_healthy_volume:
                return None

            # Key Level / Breakout Confirmation
            if not is_breakout_long:
                return None

            stop_loss = round(close - (self.config.ATR_SL_MULTIPLIER * atr), 2)
            risk = close - stop_loss
            target = round(close + (self.config.RISK_REWARD_RATIO * risk), 2)
            htf_tag = "V-REVERSAL" if (htf_trend == "BEARISH" and strong_v_reversal) else htf_trend
            tags = ["ST Green" if curr['Supertrend_Direction'] == 1 else "Squeeze Box", "VWAP", "EMA20", f"ADX {adx:.1f}", f"HTF {htf_tag}"]
            if fresh_pdh_breakout:
                tags.append("PDH Breakout")
            if squeeze_long:
                tags.append("Squeeze")
            if oi_bull_boost:
                tags.append(f"OI Bullish(PCR {oi_pcr})")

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
                "htf_trend": htf_tag,
                "reason": "Bullish Confluence: " + " + ".join(tags)
            }

        # --- SELL (SHORT / PUT PE) CONDITIONS ---
        # 1. Supertrend is Red
        # 2. Price < VWAP (or Session TWAP)
        # 3. Price < EMA 20 AND (EMA 20 < EMA 50 OR EMA 20 sloping downward)
        # 4. RSI is in healthy bearish momentum zone (26 - 52)
        # 5. MACD Histogram is negative
        is_bearish_trend = (
            curr['Supertrend_Direction'] == -1 and
            close < curr['VWAP'] and
            close < curr['EMA_FAST'] and
            (curr['EMA_FAST'] < curr['EMA_SLOW'] or curr['EMA_FAST'] < prev['EMA_FAST']) and
            curr['MACD_Hist'] < 0
        )
        is_bearish_momentum = (
            self.config.RSI_SELL_MIN <= curr['RSI'] <= self.config.RSI_SELL_MAX
        )
        
        # Entry trigger: Fresh Supertrend flip OR MACD drop OR Break below VWAP OR Fresh ORB/3-bar breakdown
        bearish_trigger = (
            (prev['Supertrend_Direction'] != -1 and curr['Supertrend_Direction'] == -1) or
            (prev['MACD_Hist'] >= 0 and curr['MACD_Hist'] < 0) or
            (prev['Close'] >= prev['VWAP'] and curr['Close'] < curr['VWAP']) or
            fresh_orb_short or
            fresh_pdl_breakdown or
            squeeze_short or
            (close < l3 and curr_macd < prev_macd)
        )

        if ((is_bearish_trend and is_bearish_momentum) or squeeze_short) and bearish_trigger:
            if use_oi and oi_bias == "BULLISH" and oi_pcr >= 1.35:
                return None

            # Multi-Timeframe Alignment: Allow V-reversal/PDL/Squeeze/OI-Short-Covering immediate entry
            oi_bear_boost = use_oi and oi_bias == "BEARISH" and adx >= 19.0
            strong_v_reversal = ((adx >= 22.0 or fresh_pdl_breakdown or squeeze_short or oi_bear_boost) and has_healthy_volume and is_breakout_short)
            if getattr(self.config, "USE_HTF_TREND_FILTER", True) and htf_trend == "BULLISH" and not strong_v_reversal:
                return None

            # Institutional Volume Confirmation: Reject low-volume retail fakeouts
            if not has_healthy_volume:
                return None

            # Key Level / Breakout Confirmation
            if not is_breakout_short:
                return None

            stop_loss = round(close + (self.config.ATR_SL_MULTIPLIER * atr), 2)
            risk = stop_loss - close
            target = round(close - (self.config.RISK_REWARD_RATIO * risk), 2)
            htf_tag = "V-REVERSAL" if (htf_trend == "BULLISH" and strong_v_reversal) else htf_trend
            tags = ["ST Red" if curr['Supertrend_Direction'] == -1 else "Squeeze Box", "VWAP", "EMA20", f"ADX {adx:.1f}", f"HTF {htf_tag}"]
            if fresh_pdl_breakdown:
                tags.append("PDL Breakdown")
            if squeeze_short:
                tags.append("Squeeze")
            if oi_bear_boost:
                tags.append(f"OI Bearish(PCR {oi_pcr})")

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
                "htf_trend": htf_tag,
                "reason": "Bearish Confluence: " + " + ".join(tags)
            }

        return None
