import os
import sys
import time
import argparse
import threading
from datetime import datetime, timedelta
from pathlib import Path

# Setup logging to both console and file
BASE_DIR = Path(__file__).resolve().parent
LOGS_DIR = BASE_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOGS_DIR / "bot.log"

class LoggerWriter:
    def __init__(self, filepath, stream):
        self.terminal = stream
        self.log = open(filepath, "a", encoding="utf-8")

    def write(self, message):
        try:
            self.terminal.write(message)
            self.terminal.flush()
        except UnicodeEncodeError:
            self.terminal.write(message.encode("ascii", "replace").decode("ascii"))
            self.terminal.flush()
        try:
            self.log.write(message)
            self.log.flush()
        except Exception:
            pass

    def flush(self):
        try:
            self.terminal.flush()
            self.log.flush()
        except Exception:
            pass

sys.stdout = LoggerWriter(LOG_FILE, sys.stdout)
sys.stderr = LoggerWriter(LOG_FILE, sys.stderr)

from data.data_fetcher import MarketDataFetcher
from data.google_sheets_sync import GoogleSheetsSync
from data.nse_holidays import get_nse_holiday_reason, get_fallback_holiday_reason
from strategies.nifty_options_strategy import NiftyOptionsStrategy
from risk.risk_manager import RiskManager
from execution.paper_engine import PaperExecutionEngine
from execution.kotak_broker import KotakNeoBroker
from learning.self_learning_engine import SelfLearningEngine
from notifications.telegram_notifier import TelegramNotifier
from dashboard.app import app
from config import settings

def start_dashboard_thread():
    """Runs the Flask web dashboard on a background daemon thread."""
    def _run():
        app.run(host=settings.DASHBOARD_HOST, port=settings.DASHBOARD_PORT, debug=False, use_reloader=False)
    t = threading.Thread(target=_run, daemon=True)
    t.start()
    print(f"[Dashboard] Running on http://{settings.DASHBOARD_HOST}:{settings.DASHBOARD_PORT}")

CI_EARLY_WAIT_START = "07:45"
CI_MAX_RUNTIME_MINUTES = 330
CI_MAX_HANDOFFS = 2

def should_exit_early_for_ci_standby(time_hm: str, ci_mode: bool) -> bool:
    """Prevents overnight/early CI crons from holding a runner for hours before morning window."""
    return bool(ci_mode and time_hm < CI_EARLY_WAIT_START)

def is_ci_handoff_due(elapsed_minutes: float, time_hm: str, ci_mode: bool, handoff_count: int = 0) -> bool:
    """Checks if a CI job is nearing GitHub's 6h limit while intraday session is still active."""
    return bool(
        ci_mode
        and handoff_count < CI_MAX_HANDOFFS
        and elapsed_minutes >= CI_MAX_RUNTIME_MINUTES
        and time_hm < settings.SQUARE_OFF_TIME
    )

def write_github_output(key: str, value: str):
    """Writes a key=value output variable for GitHub Actions steps."""
    output_path = os.getenv("GITHUB_OUTPUT")
    if output_path:
        try:
            with open(output_path, "a", encoding="utf-8") as f:
                f.write(f"{key}={value}\n")
        except Exception as e:
            print(f"[CI] Warning: unable to write GITHUB_OUTPUT: {e}")

def parse_option_contract(pos: dict) -> tuple:
    """Extracts (strike: int, option_type: str) from position dict or symbol like 'NIFTY 25900 CE'."""
    opt_type = str(pos.get("option_type") or "").upper()
    strike = pos.get("strike")
    parts = str(pos.get("symbol", "")).split()
    if not strike and len(parts) >= 2:
        try:
            strike = int(float(parts[1]))
        except (ValueError, TypeError):
            strike = None
    if not opt_type and len(parts) >= 3:
        opt_type = parts[2].upper()
    return strike, (opt_type if opt_type in ("CE", "PE") else "CE")

def get_option_mark_prices(pos: dict, spot_close: float, spot_high: float, spot_low: float, kotak_broker=None) -> tuple:
    """
    Returns (curr_price, high_price, low_price) for an open option position.
    Uses real-time Kotak Neo option_chain LTP first, falling back to spot-delta estimation.
    """
    strike, opt_type = parse_option_contract(pos)
    if kotak_broker and strike and hasattr(kotak_broker, "get_live_option_ltp"):
        live_ltp = kotak_broker.get_live_option_ltp(strike, opt_type)
        if live_ltp is not None and live_ltp > 0:
            price = round(float(live_ltp), 1)
            return price, price, price

    entry_price = float(pos["entry_price"])
    entry_spot = float(pos.get("entry_spot") or spot_close)
    if opt_type == "CE":
        curr = max(1.0, entry_price + (spot_close - entry_spot) * settings.OPTION_DELTA)
        high = max(curr, entry_price + (spot_high - entry_spot) * settings.OPTION_DELTA)
        low = max(1.0, min(curr, entry_price + (spot_low - entry_spot) * settings.OPTION_DELTA))
    else:
        curr = max(1.0, entry_price + (entry_spot - spot_close) * settings.OPTION_DELTA)
        high = max(curr, entry_price + (entry_spot - spot_low) * settings.OPTION_DELTA)
        low = max(1.0, min(curr, entry_price + (entry_spot - spot_high) * settings.OPTION_DELTA))
    return round(curr, 1), round(high, 1), round(low, 1)

def get_closed_candles_df(df, now_ist: datetime = None, bar_minutes: int = 5):
    """
    Returns DataFrame containing only completed candles so entry signals never fire
    on mid-candle intra-bar spikes. Exits still run every 10s on live option LTP.
    """
    if df is None or df.empty or len(df) < 2:
        return df
    now_dt = now_ist or settings.get_now_ist()
    last_ts = df.index[-1]
    if not hasattr(last_ts, "tzinfo"):
        return df
    try:
        bar_open = last_ts.astimezone(settings.IST) if last_ts.tzinfo is not None else last_ts.replace(tzinfo=settings.IST)
        if now_dt < (bar_open + timedelta(minutes=bar_minutes)):
            return df.iloc[:-1]
    except Exception:
        pass
    return df

def _is_live_order_ok(order_res) -> bool:
    if not isinstance(order_res, dict):
        return False
    stat = str(order_res.get("stat", "")).lower()
    if stat and stat not in ("ok", "success"):
        return False
    if order_res.get("errMsg") or order_res.get("error"):
        return False
    return bool(order_res.get("nOrdNo") or stat == "ok")

def execute_live_broker_entry(kotak_broker, strike: int, opt_type: str, quantity: int, trading_mode: str = None):
    """Places a real Kotak Neo F&O BUY order ONLY when TRADING_MODE == 'LIVE'."""
    mode = str(trading_mode if trading_mode is not None else settings.TRADING_MODE).upper()
    if mode != "LIVE":
        return {"skipped": True}
    if not kotak_broker or not kotak_broker.is_authenticated:
        print("[LIVE SAFETY] Kotak Neo not authenticated; aborting LIVE BUY order.")
        return None
    contract_info = kotak_broker.get_option_contract(strike, opt_type)
    if not contract_info or not contract_info.get("trading_symbol"):
        print(f"[LIVE SAFETY] Could not resolve Kotak F&O trading_symbol for {strike} {opt_type}.")
        return None
    trd_sym = contract_info["trading_symbol"]
    order_res = kotak_broker.place_option_order(
        trading_symbol=trd_sym,
        transaction_type="B",
        quantity=quantity,
        order_type="MKT",
        product="MIS",
    )
    if not _is_live_order_ok(order_res):
        print(f"[LIVE SAFETY] Broker BUY order rejected for {trd_sym}: {order_res}")
        return None
    return {
        "trading_symbol": trd_sym,
        "order_id": str(order_res.get("nOrdNo", "")),
        "ltp": contract_info.get("ltp"),
    }

def execute_live_broker_exit(kotak_broker, pos: dict, trading_mode: str = None) -> bool:
    """Places a real Kotak Neo F&O SELL exit order ONLY when TRADING_MODE == 'LIVE'."""
    mode = str(trading_mode if trading_mode is not None else settings.TRADING_MODE).upper()
    if mode != "LIVE":
        return True
    trd_sym = pos.get("broker_symbol")
    if not trd_sym:
        strike, opt_type = parse_option_contract(pos)
        if kotak_broker and strike:
            info = kotak_broker.get_option_contract(strike, opt_type)
            trd_sym = info.get("trading_symbol") if info else None
    if not trd_sym or not kotak_broker or not kotak_broker.is_authenticated:
        print(f"[LIVE SAFETY] Unable to execute broker SELL exit for {pos.get('symbol')}.")
        return False
    order_res = kotak_broker.place_option_order(
        trading_symbol=trd_sym,
        transaction_type="S",
        quantity=int(pos.get("quantity", settings.OPTION_LOT_SIZE)),
        order_type="MKT",
        product="MIS",
    )
    return _is_live_order_ok(order_res)

def is_todays_market_candle_present(df, current_day) -> bool:
    """Checks if the latest DataFrame bar belongs to today's IST trading date (filters NSE holidays & pre-open stale bars)."""
    if df is None or df.empty:
        return False
    last_ts = df.index[-1]
    if not hasattr(last_ts, "date"):
        return True
    try:
        if getattr(last_ts, "tzinfo", None) is not None:
            candle_date = last_ts.astimezone(settings.IST).date()
        else:
            candle_date = last_ts.date()
        return candle_date == current_day
    except Exception:
        return True

def handle_holiday_exit(paper_broker, notifier, current_day, holiday_reason: str):
    """Logs holiday reason, sends a single Telegram holiday alert per day, and saves state."""
    day_key = current_day.strftime("%Y-%m-%d")
    print(f"\n[Market Holiday] Today ({current_day.strftime('%d-%b-%Y')}) NSE is closed: {holiday_reason}. Exiting cleanly.")
    if getattr(paper_broker, "last_holiday_notified", "") != day_key:
        notifier.send_eod_summary(
            trade_history=paper_broker.trade_history,
            current_date=current_day,
            balance=paper_broker.balance,
            initial_capital=paper_broker.initial_capital,
            is_holiday=True,
            holiday_reason=holiday_reason,
        )
        paper_broker.last_holiday_notified = day_key
        paper_broker.save_state()
    else:
        print(f"[Market Holiday] Telegram holiday alert already sent earlier today ({day_key}).")

def is_market_open(now_ist: datetime = None) -> bool:
    """Checks if today is a weekday and current time is within Indian market hours (09:15 to 15:10 IST)."""
    if now_ist is None:
        now_ist = settings.get_now_ist()
    # Monday = 0, Friday = 4, Saturday = 5, Sunday = 6
    if now_ist.weekday() >= 5:
        return False
    time_str = now_ist.strftime("%H:%M")
    return settings.MARKET_OPEN_TIME <= time_str < settings.SQUARE_OFF_TIME

def run_simulation(fetcher, opt_strategy, risk_manager, paper_broker, self_learning_engine=None):
    """
    Simulates recent market session candle-by-candle.
    Allows testing when market is closed at night or on weekends!
    """
    print("\n" + "=" * 65)
    print("  [OFF-MARKET REPLAY SIMULATION: NIFTY 50 OPTIONS]")
    print(f"  Underlying: {settings.INDEX_SYMBOL} | Lot Size: {settings.OPTION_LOT_SIZE}")
    print("=" * 65)

    df = fetcher.get_historical_data(settings.INDEX_SYMBOL, interval=settings.TIMEFRAME, period="5d")
    if df is None or df.empty:
        print("[Simulation] Error: Unable to fetch historical data for simulation.")
        return

    print(f"[Simulation] Loaded {len(df)} candles. Simulating candle feed...")
    min_lookback = max(settings.EMA_SLOW, settings.RSI_PERIOD, settings.ATR_PERIOD) + 2

    # Step through recent candles (last 100 candles)
    start_idx = max(min_lookback, len(df) - 120)
    for i in range(start_idx, len(df)):
        sub_df = df.iloc[:i+1]
        latest_candle = sub_df.iloc[-1]
        ts = sub_df.index[-1]
        
        # Format time for display
        ts_str = ts.strftime("%Y-%m-%d %H:%M") if hasattr(ts, 'strftime') else str(ts)
        spot_close = float(latest_candle['Close'])
        spot_high = float(latest_candle['High'])
        spot_low = float(latest_candle['Low'])

        # 1. Check existing open positions
        open_keys = list(paper_broker.open_positions.keys())
        for symbol in open_keys:
            pos = paper_broker.open_positions[symbol]
            opt_type = pos.get("option_type", "CE")
            entry_spot = pos.get("entry_spot", spot_close)
            
            # Approximate current option high/low based on spot movement & delta
            if opt_type == "CE":
                spot_diff = spot_close - entry_spot
                curr_opt_price = max(1.0, pos["entry_price"] + spot_diff * settings.OPTION_DELTA)
                curr_opt_high = max(curr_opt_price, pos["entry_price"] + (spot_high - entry_spot) * settings.OPTION_DELTA)
                curr_opt_low = max(1.0, min(curr_opt_price, pos["entry_price"] + (spot_low - entry_spot) * settings.OPTION_DELTA))
            else:  # PE
                spot_diff = entry_spot - spot_close
                curr_opt_price = max(1.0, pos["entry_price"] + spot_diff * settings.OPTION_DELTA)
                curr_opt_high = max(curr_opt_price, pos["entry_price"] + (entry_spot - spot_low) * settings.OPTION_DELTA)
                curr_opt_low = max(1.0, min(curr_opt_price, pos["entry_price"] + (entry_spot - spot_high) * settings.OPTION_DELTA))

            # 1. Active Trailing Stop & Profit Locking evaluated FIRST (tracks candle high)
            updated, new_sl = risk_manager.check_trailing_stop(
                position=pos,
                current_price=curr_opt_price,
                high_price=curr_opt_high,
                low_price=curr_opt_low
            )
            if updated:
                old_sl = pos['stop_loss']
                paper_broker.update_trailing_sl(symbol, new_sl)
                print(f"  [TRAILING SL] {symbol}: SL moved from Rs. {old_sl} to Rs. {new_sl} (Profit Locked!)")

            # 2. Evaluate Exits against Target and (newly updated) Trailing SL
            closed = paper_broker.update_and_check_exits(
                symbol=symbol,
                high_price=curr_opt_high,
                low_price=curr_opt_low,
                close_price=curr_opt_price
            )
            if closed:
                pnl_str = f"Rs. {closed['pnl']:+,.2f} ({closed['pnl_percent']:+,.2f}%)"
                tag = "[PROFIT]" if closed['pnl'] > 0 else ("[BREAKEVEN]" if closed['pnl'] == 0 else "[LOSS]")
                print(f"  {tag} {symbol} Exit @ Rs. {closed['exit_price']} | PnL: {pnl_str} | Reason: {closed['exit_reason']}")
                risk_manager.update_daily_pnl(closed['pnl'])
                risk_manager.register_trade_exit(settings.get_now_ist())

        # Update market context for Dynamic Trade Allocation & Profit Rider
        try:
            from strategies.indicators import calculate_adx
            adx_series = calculate_adx(sub_df)
            curr_adx = float(adx_series.iloc[-1]) if not adx_series.empty else 20.0
            regime = "TRENDING" if curr_adx >= 25.0 else "CHOPPY"
            risk_manager.update_market_context(regime=regime, adx=curr_adx)
        except Exception:
            pass

        # 2. Check for fresh option entry signal
        sim_now = ts if isinstance(ts, datetime) else settings.get_now_ist()
        can_trade, reason = risk_manager.can_open_trade(len(paper_broker.open_positions), current_time=sim_now)
        if can_trade:
            signal_data = opt_strategy.generate_option_signal(sub_df)
            if signal_data is not None:
                contract = signal_data["instrument"]
                if contract not in paper_broker.open_positions:
                    opt_entry = signal_data["price"]
                    opt_sl = signal_data["stop_loss"]
                    opt_tgt = signal_data["target"]
                    risk_per_share = signal_data["option_risk_per_share"]

                    # Calculate quantity in lots
                    risk_amount = risk_manager.risk_per_trade_amount
                    total_shares = max(settings.OPTION_LOT_SIZE, int((risk_amount / risk_per_share) // settings.OPTION_LOT_SIZE) * settings.OPTION_LOT_SIZE)
                    total_shares = min(total_shares, settings.OPTION_LOT_SIZE * settings.MAX_OPTION_LOTS)

                    pos = paper_broker.execute_order(
                        symbol=contract,
                        signal="BUY",
                        price=opt_entry,
                        quantity=total_shares,
                        stop_loss=opt_sl,
                        target=opt_tgt,
                        reason=signal_data["reason"],
                        atr=signal_data["index_atr"]
                    )
                    risk_manager.increment_trade_count()
                    pos["option_type"] = signal_data["option_type"]
                    pos["entry_spot"] = spot_price = signal_data["underlying_price"]
                    paper_broker.save_state()
                    print(f"\n[{ts_str}] [SIGNAL] BUY {total_shares}x {contract} @ Rs. {opt_entry}")
                    print(f"   SL: Rs. {opt_sl} | Target: Rs. {opt_tgt} | Spot: {spot_price}")

        # Sleep briefly for simulation effect
        time.sleep(0.1)

    print("\n[Simulation] Completed replay simulation!")
    paper_broker.print_performance_table()
    
    if paper_broker.sheets_sync:
        paper_broker.sheets_sync.update_summaries_from_history(
            paper_broker.trade_history,
            paper_broker.balance,
            paper_broker.initial_capital
        )

    # Run AI Self-Learning Cycle on simulation results
    if self_learning_engine:
        self_learning_engine.run_eod_cycle(
            paper_broker.trade_history,
            data_fetcher=fetcher,
            sheets_sync=paper_broker.sheets_sync
        )

def main():
    parser = argparse.ArgumentParser(description="Nifty 50 Options Algo Trading Bot")
    parser.add_argument("--simulate", action="store_true", help="Run off-market candle replay simulation")
    args = parser.parse_args()

    print("=" * 70)
    print("   [NIFTY 50 OPTIONS ALGO TRADING BOT - INSTITUTIONAL GRADE]")
    print(f"   Mode: {settings.TRADING_MODE}")
    print(f"   Virtual Capital: Rs. {settings.INITIAL_CAPITAL:,.2f}")
    print(f"   Risk Per Trade: {settings.RISK_PER_TRADE_PERCENT}% | Max Daily Loss: {settings.MAX_DAILY_LOSS_PERCENT}%")
    print(f"   Option Lot Size: {settings.OPTION_LOT_SIZE} | Strike Step: {settings.ATM_STRIKE_STEP}")
    print("=" * 70)

    # 1. Start Web Dashboard Thread
    start_dashboard_thread()

    # 2. Initialize Google Sheets
    print("[GoogleSheets] Initializing Google Sheets connection...")
    sheets_sync = GoogleSheetsSync(
        token_path=settings.GOOGLE_TOKEN_PATH,
        sheet_name=settings.GOOGLE_SHEET_NAME
    )
    if sheets_sync.sheet_url:
        print(f"[GoogleSheets] Live Journal Link: {sheets_sync.sheet_url}")

    # 3. Initialize Core Engines
    fetcher = MarketDataFetcher()
    kotak_broker = KotakNeoBroker()
    if settings.KOTAK_CONSUMER_KEY and settings.KOTAK_MOBILE_NUMBER and settings.KOTAK_TOTP_KEY:
        print("[KotakNeo] Connecting to Kotak Neo v2 for real tick-by-tick option prices...")
        kotak_broker.connect()
    opt_strategy = NiftyOptionsStrategy(broker=kotak_broker)
    risk_manager = RiskManager(initial_capital=settings.INITIAL_CAPITAL)
    paper_broker = PaperExecutionEngine(
        initial_capital=settings.INITIAL_CAPITAL,
        sheets_sync=sheets_sync
    )
    self_learning_engine = SelfLearningEngine()
    notifier = TelegramNotifier()
    if notifier.enabled:
        print(f"[Telegram] Mobile notifications ENABLED (chat_id={notifier.chat_id}).")
    else:
        print(
            f"[Telegram] Mobile notifications DISABLED "
            f"(TELEGRAM_BOT_TOKEN set={bool(notifier.bot_token)}, TELEGRAM_CHAT_ID set={bool(notifier.chat_id)})."
        )

    # If simulation requested, run it right away
    if args.simulate:
        run_simulation(fetcher, opt_strategy, risk_manager, paper_broker, self_learning_engine)
        if os.getenv("GITHUB_ACTIONS") or os.getenv("CI"):
            print("[Simulation] Completed on GitHub Actions CI. Exiting cleanly.")
            return

        print(f"\n[Info] Dashboard is active at http://{settings.DASHBOARD_HOST}:{settings.DASHBOARD_PORT}")
        print("[Info] Press Ctrl+C to stop dashboard server.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            return

    # Pre-checks for Live Trading
    ci_mode = bool(os.getenv("GITHUB_ACTIONS") or os.getenv("CI"))
    session_start_mono = time.monotonic()
    try:
        handoff_count = int(os.getenv("HANDOFF_COUNT", "0") or 0)
    except ValueError:
        handoff_count = 0

    now_ist = settings.get_now_ist()
    time_hm = now_ist.strftime("%H:%M")

    # Weekend check
    if now_ist.weekday() >= 5:
        print(f"\n[Market Closed] Today is {now_ist.strftime('%A')} ({now_ist.strftime('%d-%b-%Y')}).")
        print("[Market Closed] Indian Stock Exchanges (NSE/BSE) are closed on weekends.")
        print("[Market Closed] Bot finished for today.")
        return

    # Post-market check
    if time_hm >= settings.SQUARE_OFF_TIME:
        print(f"\n[Market Closed] Today's session ended at {settings.SQUARE_OFF_TIME} IST (Current time: {time_hm} IST).")
        print("[Market Closed] No new intraday trading allowed after square-off time.")
        print("[Market Closed] For off-market replay simulation, run with '--simulate'. Exiting cleanly.")
        return

    # Early-morning CI standby guard (exit fast if triggered overnight before 07:45 IST)
    if should_exit_early_for_ci_standby(time_hm, ci_mode):
        print(f"\n[CI Standby Guard] Current time is {time_hm} IST (before {CI_EARLY_WAIT_START} IST morning window).")
        print("[CI Standby Guard] Exiting cleanly in seconds so runner stays free for morning session.")
        return

    # Official NSE Holiday check (exits immediately with exact holiday reason like 'Christmas')
    holiday_reason = get_nse_holiday_reason(now_ist.date())
    if holiday_reason:
        handle_holiday_exit(paper_broker, notifier, now_ist.date(), holiday_reason)
        return

    # Pre-market wait (e.g. 07:45 to 09:15 IST)
    if time_hm < settings.MARKET_OPEN_TIME:
        print(f"\n[Bot Engine] Standing by. Market opens at {settings.MARKET_OPEN_TIME} IST (Current: {time_hm} IST).")
        while True:
            now_ist = settings.get_now_ist()
            time_hm = now_ist.strftime("%H:%M")
            if time_hm >= settings.MARKET_OPEN_TIME:
                print(f"[{now_ist.strftime('%H:%M:%S')} IST] Indian Market is now OPEN! Starting algorithmic trading...")
                break
            time.sleep(15)

    print(f"\n[Bot Engine] Active trading loop started at {settings.get_now_ist().strftime('%H:%M:%S')} IST...")
    iteration = 1
    stale_holiday_scans = 0
    last_traded_candle_ts = None
    current_day = settings.get_now_ist().date()
    risk_manager.restore_daily_state(paper_broker.trade_history, current_day, paper_broker.open_positions)
    if handoff_count == 0:
        notifier.send_session_start(settings.TRADING_MODE, paper_broker.balance)
    if risk_manager.daily_trades_count > 0 or paper_broker.open_positions:
        print(
            f"[Bot Engine] Restored intraday state: {risk_manager.daily_trades_count} trade(s), "
            f"Daily PnL Rs. {risk_manager.daily_pnl:+,.2f}, Open Positions: {len(paper_broker.open_positions)}"
        )

    try:
        while True:
            now_ist = settings.get_now_ist()
            time_hm = now_ist.strftime("%H:%M")
            now_str = now_ist.strftime("%H:%M:%S")

            # Check new day reset
            if now_ist.date() != current_day:
                current_day = now_ist.date()
                stale_holiday_scans = 0
                risk_manager.reset_daily_metrics()
                print(f"\n[{now_str} IST] New trading day started. Resetting daily metrics.")

            # Graceful CI Handoff before GitHub Actions 6-hour hard timeout
            elapsed_minutes = (time.monotonic() - session_start_mono) / 60.0
            if is_ci_handoff_due(elapsed_minutes, time_hm, ci_mode, handoff_count):
                paper_broker.save_state()
                write_github_output("needs_handoff", "true")
                print(
                    f"\n[{now_str} IST] [CI Handoff] Session reached {elapsed_minutes:.1f} mins "
                    f"(before {settings.SQUARE_OFF_TIME} IST). Saved state & requesting seamless continuation run."
                )
                break

            # 15:10 IST EOD Square-off check
            if time_hm >= settings.SQUARE_OFF_TIME:
                print(f"\n[{now_str} IST] Intraday Square-off time reached ({settings.SQUARE_OFF_TIME} IST)!")
                # Force square-off all open positions at authentic live LTP / spot-delta mark
                open_keys = list(paper_broker.open_positions.keys())
                eod_spot = None
                if open_keys:
                    eod_df = fetcher.get_historical_data(settings.INDEX_SYMBOL, interval=settings.TIMEFRAME, period="1d")
                    if eod_df is not None and not eod_df.empty:
                        eod_spot = float(eod_df.iloc[-1]["Close"])

                for symbol in open_keys:
                    pos = paper_broker.open_positions[symbol]
                    ref_spot = eod_spot if eod_spot is not None else float(pos.get("entry_spot") or 0.0)
                    curr_opt_price, _, _ = get_option_mark_prices(
                        pos, ref_spot, ref_spot, ref_spot, kotak_broker=kotak_broker
                    )
                    execute_live_broker_exit(kotak_broker, pos)
                    closed = paper_broker.update_and_check_exits(
                        symbol=symbol,
                        high_price=curr_opt_price,
                        low_price=curr_opt_price,
                        close_price=curr_opt_price,
                        force_square_off=True
                    )
                    if closed:
                        pnl_str = f"Rs. {closed['pnl']:+,.2f} ({closed['pnl_percent']:+,.2f}%)"
                        print(f"  [SQUARE-OFF] {symbol} Closed! Exit: Rs. {closed['exit_price']} | PnL: {pnl_str} | Reason: {closed['exit_reason']}")
                        risk_manager.update_daily_pnl(closed['pnl'])
                        notifier.send_trade_exit(closed, risk_manager.daily_pnl, paper_broker.balance)

                print(f"[{now_str} IST] Finalizing EOD summaries on Google Sheets...")
                if paper_broker.sheets_sync:
                    try:
                        paper_broker.sheets_sync.update_summaries_from_history(
                            paper_broker.trade_history,
                            paper_broker.balance,
                            paper_broker.initial_capital
                        )
                    except Exception as e:
                        print(f"[{now_str} IST] Google Sheets EOD sync warning: {e}")

                # AI Self-Learning & Auto-Optimization Cycle
                eod_regime = risk_manager.market_regime
                eod_ai_note = ""
                try:
                    eod_weights = self_learning_engine.run_eod_cycle(
                        paper_broker.trade_history,
                        data_fetcher=fetcher,
                        sheets_sync=paper_broker.sheets_sync
                    )
                    if isinstance(eod_weights, dict):
                        eod_regime = eod_weights.get("market_regime", eod_regime)
                        logs = eod_weights.get("learning_logs", [])
                        if logs:
                            eod_ai_note = logs[-1].get("pattern_identified") or logs[-1].get("action_taken") or ""
                except Exception as e:
                    print(f"[{now_str} IST] Self-Learning EOD warning: {e}")

                notifier.send_eod_summary(
                    trade_history=paper_broker.trade_history,
                    current_date=current_day,
                    balance=paper_broker.balance,
                    initial_capital=paper_broker.initial_capital,
                    market_regime=eod_regime,
                    ai_note=eod_ai_note,
                )

                paper_broker.print_performance_table()
                print(f"[{now_str} IST] All trades recorded. Google Sheets synced. Trading day finished successfully!")
                break

            try:
                # Fetch latest Nifty 50 5m candles + patch real-time Kotak Neo Spot (0-sec lag!)
                df = fetcher.get_historical_data(settings.INDEX_SYMBOL, interval=settings.TIMEFRAME, period="5d")
                if df is not None and not df.empty:
                    live_spot = kotak_broker.get_live_nifty_spot() if kotak_broker.is_authenticated else None
                    if live_spot:
                        df = fetcher.merge_live_spot_candle(df, live_spot, now_ist=now_ist, bar_minutes=5)
                    latest = df.iloc[-1]
                    spot_close = float(latest['Close'])
                    spot_high = float(latest['High'])
                    spot_low = float(latest['Low'])
                    has_today_candle = is_todays_market_candle_present(df, current_day)

                    # A. Manage active positions (uses live Kotak Option Chain LTP first!)
                    open_keys = list(paper_broker.open_positions.keys())
                    for symbol in open_keys:
                        pos = paper_broker.open_positions[symbol]
                        curr_opt_price, curr_opt_high, curr_opt_low = get_option_mark_prices(
                            pos, spot_close, spot_high, spot_low, kotak_broker=kotak_broker
                        )

                        # 1. Active Trailing Stop & Profit Locking evaluated FIRST
                        updated, new_sl = risk_manager.check_trailing_stop(
                            position=pos,
                            current_price=curr_opt_price,
                            high_price=curr_opt_high,
                            low_price=curr_opt_low
                        )
                        if updated:
                            old_sl = pos['stop_loss']
                            paper_broker.update_trailing_sl(symbol, new_sl)
                            print(f"[TRAILING SL] {symbol}: Stop-Loss moved from Rs. {old_sl} to Rs. {new_sl} (Profit Locked!)")

                        # 2. Evaluate Exits against Target (if fixed > 0) and (newly updated) Trailing SL
                        pos_tgt = pos.get("target") or 0
                        would_exit = (curr_opt_low <= pos["stop_loss"]) or (pos_tgt > 0 and curr_opt_high >= pos_tgt)
                        if would_exit:
                            execute_live_broker_exit(kotak_broker, pos)
                        closed = paper_broker.update_and_check_exits(
                            symbol=symbol,
                            high_price=curr_opt_high,
                            low_price=curr_opt_low,
                            close_price=curr_opt_price,
                            force_square_off=False
                        )
                        if closed:
                            pnl_str = f"Rs. {closed['pnl']:+,.2f} ({closed['pnl_percent']:+,.2f}%)"
                            tag = "[PROFIT]" if closed['pnl'] > 0 else ("[BREAKEVEN]" if closed['pnl'] == 0 else "[LOSS]")
                            print(f"[{tag}] {symbol} Closed! Exit: Rs. {closed['exit_price']} | PnL: {pnl_str} | Reason: {closed['exit_reason']}")
                            risk_manager.update_daily_pnl(closed['pnl'])
                            risk_manager.register_trade_exit(settings.get_now_ist())
                            notifier.send_trade_exit(closed, risk_manager.daily_pnl, paper_broker.balance)

                    if not has_today_candle:
                        if time_hm >= "09:45" and not paper_broker.open_positions:
                            stale_holiday_scans += 1
                            if stale_holiday_scans >= 5:
                                reason_str = get_fallback_holiday_reason(current_day)
                                handle_holiday_exit(paper_broker, notifier, current_day, reason_str)
                                break
                        elif iteration % 10 == 1:
                            print(f"[{now_str} IST] Waiting for today's first live NSE candle...")
                    else:
                        stale_holiday_scans = 0

                        # Update market context for Dynamic Trade Allocation & Profit Rider
                        try:
                            from strategies.indicators import calculate_adx
                            adx_series = calculate_adx(df)
                            curr_adx = float(adx_series.iloc[-1]) if not adx_series.empty else 20.0
                            regime = "TRENDING" if curr_adx >= 25.0 else "CHOPPY"
                            risk_manager.update_market_context(regime=regime, adx=curr_adx)
                        except Exception:
                            pass

                        # B. Immediate execution when all indicators align (no 5m bar-close delay; 1 entry max per bar)
                        can_trade, reason = risk_manager.can_open_trade(len(paper_broker.open_positions), current_time=settings.get_now_ist())
                        if can_trade:
                            latest_bar_ts = df.index[-1] if (df is not None and not df.empty) else None
                            if latest_bar_ts is not None and latest_bar_ts == last_traded_candle_ts:
                                signal_data = None
                            else:
                                signal_data = opt_strategy.generate_option_signal(df)
                            if signal_data is not None:
                                contract = signal_data["instrument"]
                                if contract not in paper_broker.open_positions:
                                    opt_entry = signal_data["price"]
                                    opt_sl = signal_data["stop_loss"]
                                    opt_tgt = signal_data["target"]
                                    risk_per_share = signal_data["option_risk_per_share"]

                                    risk_amount = risk_manager.risk_per_trade_amount
                                    total_shares = max(settings.OPTION_LOT_SIZE, int((risk_amount / risk_per_share) // settings.OPTION_LOT_SIZE) * settings.OPTION_LOT_SIZE)
                                    total_shares = min(total_shares, settings.OPTION_LOT_SIZE * settings.MAX_OPTION_LOTS)

                                    live_exec = execute_live_broker_entry(
                                        kotak_broker,
                                        signal_data.get("strike"),
                                        signal_data["option_type"],
                                        total_shares,
                                    )
                                    if live_exec is None:
                                        continue

                                    pos = paper_broker.execute_order(
                                        symbol=contract,
                                        signal="BUY",
                                        price=opt_entry,
                                        quantity=total_shares,
                                        stop_loss=opt_sl,
                                        target=opt_tgt,
                                        reason=signal_data["reason"],
                                        atr=signal_data["index_atr"]
                                    )
                                    last_traded_candle_ts = latest_bar_ts
                                    risk_manager.increment_trade_count()
                                    pos["strike"] = signal_data.get("strike")
                                    pos["option_type"] = signal_data["option_type"]
                                    pos["entry_spot"] = signal_data["underlying_price"]
                                    if isinstance(live_exec, dict) and live_exec.get("trading_symbol"):
                                        pos["broker_symbol"] = live_exec["trading_symbol"]
                                        pos["broker_order_id"] = live_exec.get("order_id", "")
                                    paper_broker.save_state()
                                    notifier.send_trade_entry(pos)
                                    tgt_disp = f"Rs. {opt_tgt}" if opt_tgt > 0 else "Unlimited (Trailing SL)"
                                    print(f"\n[{now_str} IST] [SIGNAL] BUY {total_shares}x {contract} @ Rs. {opt_entry}")
                                    print(f"   SL: Rs. {opt_sl} | Target: {tgt_disp} | Underlying Spot: {pos['entry_spot']}")
                else:
                    if iteration % 10 == 1:
                        print(f"[{now_str} IST] Waiting for next market candle update...")

            except Exception as e:
                print(f"[{now_str} IST] Market scan warning: {e}")

            iteration += 1
            # Poll every 10s when an option trade is open for rapid SL/Trailing reaction; 30s when scanning
            time.sleep(10 if paper_broker.open_positions else 30)

    except KeyboardInterrupt:
        print("\n[Bot Engine] Stopping bot...")
        paper_broker.print_performance_table()

if __name__ == "__main__":
    main()
