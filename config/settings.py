import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env file
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# --- ADAPTIVE SELF-LEARNING WEIGHTS ---
import json
ADAPTIVE_WEIGHTS_FILE = BASE_DIR / "config" / "adaptive_weights.json"

def load_adaptive_params():
    if ADAPTIVE_WEIGHTS_FILE.exists():
        try:
            with open(ADAPTIVE_WEIGHTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("parameters", {})
        except Exception:
            pass
    return {}

_adaptive = load_adaptive_params()

# --- TRADING MODE ---
# Mode: "PAPER" (virtual money simulation) or "LIVE" (Kotak Neo real orders)
TRADING_MODE = os.getenv("TRADING_MODE", "PAPER").upper()

# --- CAPITAL & RISK MANAGEMENT CONFIGURATION ---
INITIAL_CAPITAL = float(os.getenv("INITIAL_CAPITAL", 100000.0))  # ₹1,00,000 Starting Virtual Capital
RISK_PER_TRADE_PERCENT = float(os.getenv("RISK_PER_TRADE_PERCENT", 1.0))  # 1% risk per trade of total capital
MAX_DAILY_LOSS_PERCENT = float(os.getenv("MAX_DAILY_LOSS_PERCENT", 2.0))  # 2% Circuit Breaker (stops trading if hit)
MAX_OPEN_POSITIONS = int(os.getenv("MAX_OPEN_POSITIONS", 1))  # Strict 1 active trade at a time
COOLDOWN_MINUTES = int(os.getenv("COOLDOWN_MINUTES", 0))  # 0 = No artificial time gap between trades (closed-candle guard prevents same-bar double entry)
PAUSE_ON_1_LOSS_MINUTES = int(os.getenv("PAUSE_ON_1_LOSS_MINUTES", 5))    # 5-min pause after 1 loss trade
PAUSE_ON_2_LOSS_MINUTES = int(os.getenv("PAUSE_ON_2_LOSS_MINUTES", 10))   # 10-min pause after 2+ consecutive losses (no full-day lockout)
MAX_DAILY_TRADES = int(os.getenv("MAX_DAILY_TRADES", 0))  # 0 = Dynamic Situation-Driven (no fixed 4-trade cap; adapts to trend & risk)
RISK_REWARD_RATIO = max(3.0, float(_adaptive.get("risk_reward_ratio", os.getenv("RISK_REWARD_RATIO", 3.0))))  # 1:3 R:R (+15 pts target on 5 pt SL)
BREAKEVEN_R_RATIO = float(_adaptive.get("breakeven_r_ratio", 0.6))  # Adaptive Breakeven Trigger

# --- STRATEGY PARAMETERS (Advanced Confluence with Trend Strength & Momentum) ---
TIMEFRAME = "5m"  # 5-minute candles for intraday
SUPERTREND_PERIOD = int(_adaptive.get("supertrend_period", 10))
SUPERTREND_MULTIPLIER = float(_adaptive.get("supertrend_multiplier", 3.0))
EMA_FAST = int(_adaptive.get("ema_fast", 20))
EMA_SLOW = int(_adaptive.get("ema_slow", 50))
RSI_PERIOD = 14
RSI_BUY_MIN = min(48.0, float(_adaptive.get("rsi_buy_min", 48.0)))
RSI_BUY_MAX = max(75.0, float(_adaptive.get("rsi_buy_max", 75.0)))
RSI_SELL_MIN = min(25.0, float(_adaptive.get("rsi_sell_min", 25.0)))
RSI_SELL_MAX = max(52.0, float(_adaptive.get("rsi_sell_max", 52.0)))
ADX_PERIOD = 14
ADX_MIN_THRESHOLD = max(17.0, min(21.0, float(_adaptive.get("adx_min_threshold", 17.0))))  # Adaptive ADX (17-21) paired with micro-breakout bypass
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
ATR_PERIOD = 14
ATR_SL_MULTIPLIER = float(_adaptive.get("atr_sl_multiplier", 1.4))  # Tight, optimal volatility Stop Loss
MAX_EMA_DIST_ATR = float(os.getenv("MAX_EMA_DIST_ATR", 2.8))  # Overextension Guard: blocks chasing tops/bottoms > 2.8x ATR from EMA 20

# --- TIMEZONE & INTRADAY TIMINGS (IST) ---
from datetime import timezone, timedelta, datetime
IST = timezone(timedelta(hours=5, minutes=30))

def get_now_ist() -> datetime:
    """Returns current datetime in Indian Standard Time (IST)."""
    return datetime.now(IST)

MARKET_OPEN_TIME = "09:15"
TRADING_START_TIME = "09:30"  # 09:15-09:30 AM Opening Range filter (avoids opening traps & volatile fakeouts)
SQUARE_OFF_TIME = "15:10"     # Auto square-off all intraday positions before broker rush
MARKET_CLOSE_TIME = "15:30"

# --- MULTI-TIMEFRAME (MTF) TREND FILTER ---
HIGHER_TIMEFRAME = "15m"      # 15m Trend Alignment prevents counter-trend trap trades
USE_HTF_TREND_FILTER = True   # Never buy CE when 15m is Bearish, never buy PE when 15m is Bullish

# --- INSTITUTIONAL BREAKOUT & VOLUME SURGE (Big Runner Filters) ---
USE_ORB_BREAKOUT = True          # Only enter on Breakout above Opening Range/Day High (CE) or below Opening Range/Day Low (PE)
USE_PDH_PDL_BREAKOUT = True      # Previous Day High/Low (PDH/PDL) breakout boost for major rallies
USE_SQUEEZE_BREAKOUT = True      # Tight-box volatility squeeze breakout detector
USE_OI_SENTIMENT_FILTER = True   # Live Kotak Option Chain ATM OI & Short-Covering confirmation
USE_VOLUME_FILTER = True         # Institutional Volume Confirmation (filters low volume retail fakeouts)
VOLUME_SPIKE_MULTIPLIER = 1.15   # Volume must be at least 1.15x of 20-period moving average volume

# --- DEFAULT WATCHLIST & INSTRUMENTS ---
TRADE_OPTIONS = True              # Enable Nifty 50 Options Trading (CE / PE)
INDEX_SYMBOL = "^NSEI"            # Nifty 50 Spot Index
OPTION_LOT_SIZE = 25              # Standard Nifty 50 Lot Size
ATM_STRIKE_STEP = 50              # Nifty strikes are every 50 points (e.g. 25000, 25050)
OPTION_DELTA = 0.5                # Delta for ATM options
OPTION_MAX_SL_POINTS = float(os.getenv("OPTION_MAX_SL_POINTS", 3.0))  # Tight 3.0 pts initial SL (max Rs. 75 risk/lot before breakeven)
OPTION_HIGH_PREMIUM_SL_POINTS = float(os.getenv("OPTION_HIGH_PREMIUM_SL_POINTS", 3.0))  # Strict 3.0 pts initial SL across all premiums until trade moves above buy price
OPTION_UNLIMITED_RUNNER = os.getenv("OPTION_UNLIMITED_RUNNER", "true").lower() == "true"  # No fixed +15 exit cap; ride big rallies on Trailing SL
OPTION_MIN_TARGET_POINTS = float(os.getenv("OPTION_MIN_TARGET_POINTS", 15.0))  # Reference target used only if OPTION_UNLIMITED_RUNNER=false
MAX_OPTION_LOTS = int(os.getenv("MAX_OPTION_LOTS", 1))                # Strict 1 lot (25 qty) cap to prevent oversized losses

# Watchlist for Equity or Index
WATCHLIST = ["^NSEI"]

# --- GOOGLE SHEETS SETTINGS ---
GOOGLE_TOKEN_PATH = r"C:\Users\hamza\Downloads\python development\amro store\google_token.json"
GOOGLE_SHEET_NAME = "Nifty50_Algo_Trading_Journal"
GOOGLE_SHEET_URL = "https://docs.google.com/spreadsheets/d/1o37uPLPB9WrR97q3quvk8qFJm_JY5S5mJGgF4a-hhgE"

# --- WEB DASHBOARD SETTINGS ---
DASHBOARD_HOST = "127.0.0.1"
DASHBOARD_PORT = 5000

# --- KOTAK NEO CREDENTIALS (Neo API v2) ---
KOTAK_CONSUMER_KEY = os.getenv("KOTAK_CONSUMER_KEY", "be041d64-5362-4039-82c6-c51f04cfa14d")
KOTAK_UCC = os.getenv("KOTAK_UCC", "")
KOTAK_MOBILE_NUMBER = os.getenv("KOTAK_MOBILE_NUMBER", "")
KOTAK_MPIN = os.getenv("KOTAK_MPIN", "")
KOTAK_TOTP_KEY = os.getenv("KOTAK_TOTP_KEY", "")
KOTAK_ENVIRONMENT = os.getenv("KOTAK_ENVIRONMENT", "prod")

# --- TELEGRAM MOBILE NOTIFICATIONS ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
