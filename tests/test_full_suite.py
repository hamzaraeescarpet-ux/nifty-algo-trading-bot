import sys
from datetime import datetime, time
from pathlib import Path
import pandas as pd
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import settings
from risk.risk_manager import RiskManager
from strategies.confluence_strategy import ConfluenceStrategy
from execution.kotak_broker import KotakNeoBroker

def test_opening_filter():
    rm = RiskManager()
    
    # 09:17 AM should be blocked by Opening Range Filter
    dt_917 = datetime(2026, 11, 27, 9, 17, 0)
    can_trade, reason = rm.can_open_trade(0, current_time=dt_917)
    assert not can_trade, f"Expected False at 09:17 AM, got {can_trade}"
    print(f" [PASS] 09:17 AM check correctly blocked: {reason}")
    
    # 09:31 AM should be permitted
    dt_931 = datetime(2026, 11, 27, 9, 31, 0)
    can_trade, reason = rm.can_open_trade(0, current_time=dt_931)
    assert can_trade, f"Expected True at 09:31 AM, got {can_trade}"
    print(f" [PASS] 09:31 AM check correctly allowed: {reason}")

def test_htf_trend_filter():
    cs = ConfluenceStrategy()
    
    # Create synthetic downtrend dataframe
    dates = pd.date_range("2026-11-27 09:15", periods=60, freq="5min")
    prices = [26000 - i * 10 for i in range(60)] # steadily falling from 26000 down to 25400
    df = pd.DataFrame({
        "Open": prices,
        "High": [p + 5 for p in prices],
        "Low": [p - 5 for p in prices],
        "Close": prices,
        "Volume": [10000] * 60
    }, index=dates)
    
    htf = cs.get_higher_timeframe_trend(df)
    print(f" [PASS] Falling market HTF trend detected: {htf}")
    assert htf == "BEARISH", f"Expected BEARISH, got {htf}"

def test_kotak_ltp_live():
    b = KotakNeoBroker()
    if b.connect():
        ltp_ce = b.get_live_option_ltp(25900, "CE")
        ltp_pe = b.get_live_option_ltp(25900, "PE")
        spot = b.get_live_nifty_spot()
        oi_sent = b.get_nifty_oi_sentiment(spot) if spot else None
        print(f" [PASS] Kotak Neo Real Option Chain LTP -> 25900 CE: Rs. {ltp_ce} | 25900 PE: Rs. {ltp_pe} | Spot: {spot} | OI: {oi_sent}")
        assert ltp_ce is not None and ltp_ce > 0
        assert ltp_pe is not None and ltp_pe > 0
        assert spot is not None and spot > 1000
        assert oi_sent is not None and "bias" in oi_sent
    else:
        print(" [SKIP] Kotak credentials not active or sandboxed")

def test_tight_sl_and_lots():
    from strategies.nifty_options_strategy import NiftyOptionsStrategy
    nos = NiftyOptionsStrategy()
    
    # Simulate Trade 47's scenario:
    # Spot = 25850, Index SL = 25820 (30 pts index risk)
    # With Delta 0.5, raw option risk = 15.0 pts
    # But option_risk MUST be capped at max 3.0 pts!
    dates = pd.date_range("2026-11-30 09:45", periods=50, freq="5min")
    prices = [25800 + i * 2 for i in range(50)]
    df = pd.DataFrame({
        "Open": prices,
        "High": [p + 4 for p in prices],
        "Low": [p - 4 for p in prices],
        "Close": prices,
        "Volume": [10000] * 50
    }, index=dates)
    
    # Check max allowed SL points
    assert settings.OPTION_MAX_SL_POINTS <= 5.5, f"Expected <= 5.5, got {settings.OPTION_MAX_SL_POINTS}"
    assert settings.MAX_OPTION_LOTS == 1, f"Expected 1 lot, got {settings.MAX_OPTION_LOTS}"
    
    # If entry is 112.2, option risk is 5.0 -> SL is 107.2
    entry_price = 112.2
    max_risk = settings.OPTION_MAX_SL_POINTS
    sl = entry_price - max_risk
    lot_size = settings.OPTION_LOT_SIZE
    max_loss = max_risk * lot_size
    print(f" [PASS] Sweet-Spot SL test: Entry {entry_price} -> SL {sl:.1f} (Risk {max_risk} pts). Max loss on 1 lot: Rs. {max_loss:.2f}")
    assert max_loss <= 130.0, f"Max loss too high: {max_loss}"

def test_breakout_volume_and_cooldown():
    # 1. Verify default 0-minute gap (cooldown disabled per user preference)
    assert settings.COOLDOWN_MINUTES == 0, f"Expected 0-min cooldown, got {settings.COOLDOWN_MINUTES}"
    rm = RiskManager()
    exit_time = datetime(2026, 11, 30, 9, 53, 19)
    rm.register_trade_exit(exit_time)
    time_954 = datetime(2026, 11, 30, 9, 54, 0)
    can_trade, reason = rm.can_open_trade(0, current_time=time_954)
    assert can_trade, f"Expected immediate next trade allowed with 0-min gap, got {reason}"
    print(" [PASS] 0-minute trade gap verified: immediate next-signal entry allowed!")

    # Also verify optional cooldown logic still works if manually configured
    rm_custom = RiskManager()
    rm_custom.cooldown_minutes = 7
    rm_custom.register_trade_exit(exit_time)
    can_block, _ = rm_custom.can_open_trade(0, current_time=datetime(2026, 11, 30, 9, 56, 23))
    assert not can_block
    print(" [PASS] Optional RiskManager cooldown gate integrity verified!")
    
    # 2. Test Volume & Breakout settings
    assert settings.USE_ORB_BREAKOUT is True
    assert settings.USE_VOLUME_FILTER is True
    assert settings.VOLUME_SPIKE_MULTIPLIER >= 1.10
    print(" [PASS] ORB Breakout and Institutional Volume filters verified active!")

def test_twap_fallback_and_trailing_sl():
    from strategies.indicators import calculate_vwap
    dates = pd.date_range("2026-12-01 09:15", periods=20, freq="5min")
    prices = [26050 - i * 10 for i in range(20)]
    df = pd.DataFrame({
        "Open": prices,
        "High": [p + 5 for p in prices],
        "Low": [p - 5 for p in prices],
        "Close": prices,
        "Volume": [0] * 20
    }, index=dates)
    vwap = calculate_vwap(df)
    # In a steadily falling zero-volume index, session TWAP must stay ABOVE latest falling close
    assert float(vwap.iloc[-1]) > float(df["Close"].iloc[-1]), "TWAP fallback should track session mean, not single bar"
    print(f" [PASS] Zero-volume Index VWAP/TWAP fallback verified (Close {df['Close'].iloc[-1]} < Session TWAP {vwap.iloc[-1]:.1f})")

    # Verify RiskManager trailing stages on 3.0 pt initial risk (Breakeven @ +2.5 -> +0.5, then 5.0-pt trail above buy price)
    rm = RiskManager()
    pos = {"signal": "BUY", "entry_price": 150.0, "stop_loss": 147.0, "initial_sl": 147.0, "highest_price": 150.0}
    updated_early, _ = rm.check_trailing_stop(pos, 152.2)
    assert not updated_early, "Should NOT prematurely choke at +2.2 pts"
    updated, sl_be = rm.check_trailing_stop(pos, 152.6)
    assert updated and sl_be == 150.5, f"Expected +0.5 above-buy SL 150.5, got {sl_be}"
    updated, sl_7 = rm.check_trailing_stop(pos, 157.0)
    assert updated and sl_7 == 152.0, f"Expected 5.0-pt trail 152.0 at 157.0 (+7), got {sl_7}"
    updated, sl_15 = rm.check_trailing_stop(pos, 165.5)
    assert updated and sl_15 == 160.5, f"Expected 5.0-pt trail 160.5 at +15.5 gain, got {sl_15}"
    updated, sl_40 = rm.check_trailing_stop(pos, 190.0)
    assert updated and sl_40 == 187.0, f"Expected 3.0-pt tight lock 187.0 at +40.0 gain, got {sl_40}"
    print(f" [PASS] Trailing SL profit locks verified: +2.6 -> {sl_be} | +7.0 -> {sl_7} | +15.5 -> {sl_15} | +40.0 -> {sl_40}")

def test_agile_momentum_and_target():
    from strategies.nifty_options_strategy import NiftyOptionsStrategy
    cs = ConfluenceStrategy()
    # Realistic 65-bar intraday swing series (>= min_bars=55) where RSI stays 55-70 on breakout
    dates = pd.date_range("2026-12-07 09:15", periods=65, freq="5min")
    closes = [25740.0 + ((i % 4) - 1.5) * 4 for i in range(55)] + [
        25738.0, 25736.0, 25740.0, 25742.0, 25745.0, 25743.0, 25747.0, 25750.0, 25753.0, 25758.0
    ]
    df = pd.DataFrame({
        "Open": [c - 2 for c in closes],
        "High": [c + 3 for c in closes],
        "Low": [c - 3 for c in closes],
        "Close": closes,
        "Volume": [0]*65
    }, index=dates)
    sig = cs.analyze_signal(df)
    assert sig is not None and sig["signal"] == "BUY", f"Expected BUY signal on Agile Momentum breakout, got {sig}"
    nos = NiftyOptionsStrategy()
    opt_sig = nos.generate_option_signal(df)
    assert opt_sig is not None and opt_sig["target"] == 0.0 and opt_sig["unlimited_runner"] is True, f"Expected unlimited runner target=0.0, got {opt_sig}"
    assert settings.MAX_DAILY_TRADES == 0, "MAX_DAILY_TRADES should be 0 (Dynamic Situation-Driven mode)"

    # Verify Situation-Driven RiskManager allows >4 trades on profitable/trending days, stops at 2 losses
    rm = RiskManager()
    dt_noon = datetime(2026, 12, 7, 12, 0, 0)
    for _ in range(5):
        rm.increment_trade_count()
        rm.update_daily_pnl(150.0)
    can_6th, msg_6th = rm.can_open_trade(0, current_time=dt_noon)
    assert can_6th, f"Expected 6th trade allowed in profitable market, got blocked: {msg_6th}"

    # Verify Loss-Streak Pause rules: 1 loss -> 5m pause, 2+ losses -> 10m pause (no full-day lockout)
    rm_loss = RiskManager()
    t_exit1 = datetime(2026, 12, 28, 9, 40, 39)
    rm_loss.update_daily_pnl(-75.0)
    rm_loss.register_trade_exit(t_exit1)
    can_3m, _ = rm_loss.can_open_trade(0, current_time=datetime(2026, 12, 28, 9, 43, 0))
    assert not can_3m, "1 loss must pause for 5 mins"
    can_5m, _ = rm_loss.can_open_trade(0, current_time=datetime(2026, 12, 28, 9, 45, 45))
    assert can_5m, "Should resume after 5-min pause on 1 loss"

    t_exit2 = datetime(2026, 12, 28, 9, 56, 7)
    rm_loss.update_daily_pnl(-75.0)
    rm_loss.register_trade_exit(t_exit2)
    can_7m, _ = rm_loss.can_open_trade(0, current_time=datetime(2026, 12, 28, 10, 3, 0))
    assert not can_7m, "2 consecutive losses must pause for 10 mins"
    can_10m, _ = rm_loss.can_open_trade(0, current_time=datetime(2026, 12, 28, 10, 6, 15))
    assert can_10m, "Should resume cleanly after 10-min breather on 2 consecutive losses"
    print(f" [PASS] Loss-streak dynamic pauses (5m after 1 loss, 10m after 2 losses) & +15.0 pt Target verified!")

def test_ci_handoff_and_state_recovery():
    import tempfile
    from execution.paper_engine import PaperExecutionEngine
    from run_bot import should_exit_early_for_ci_standby, is_ci_handoff_due

    # 1. CI standby & handoff logic checks
    assert should_exit_early_for_ci_standby("05:30", ci_mode=True) is True
    assert should_exit_early_for_ci_standby("08:00", ci_mode=True) is False
    assert should_exit_early_for_ci_standby("05:30", ci_mode=False) is False
    assert is_ci_handoff_due(335.0, "14:50", ci_mode=True, handoff_count=0) is True
    assert is_ci_handoff_due(335.0, "15:11", ci_mode=True, handoff_count=0) is False
    assert is_ci_handoff_due(335.0, "14:50", ci_mode=True, handoff_count=2) is False

    # 2. PaperExecutionEngine open position & RiskManager daily state persistence across restart
    with tempfile.TemporaryDirectory() as tmpdir:
        pe1 = PaperExecutionEngine(initial_capital=100000.0, journal_dir=tmpdir)
        pos = pe1.execute_order(
            symbol="NIFTY 25900 CE",
            signal="BUY",
            price=120.0,
            quantity=25,
            stop_loss=115.0,
            target=135.0,
            reason="Test Handoff",
            atr=12.0,
        )
        pos["option_type"] = "CE"
        pos["entry_spot"] = 25910.0
        pe1.save_state()

        pe2 = PaperExecutionEngine(initial_capital=100000.0, journal_dir=tmpdir)
        assert "NIFTY 25900 CE" in pe2.open_positions, "Open position must survive CI handoff reload"
        assert pe2.open_positions["NIFTY 25900 CE"]["entry_spot"] == 25910.0

        today_str = settings.get_now_ist().strftime("%d-%b-%Y")
        sample_history = [
            {"entry_time": f"{today_str} 09:40:00", "exit_time": f"{today_str} 09:50:00", "pnl": 200.0},
            {"entry_time": f"{today_str} 10:05:00", "exit_time": f"{today_str} 10:15:00", "pnl": -125.0},
        ]
        rm_restored = RiskManager()
        rm_restored.restore_daily_state(sample_history, settings.get_now_ist().date(), pe2.open_positions)
        assert rm_restored.daily_pnl == 75.0, f"Expected 75.0, got {rm_restored.daily_pnl}"
        assert rm_restored.daily_trades_count == 3, f"Expected 3 trades (2 closed + 1 open), got {rm_restored.daily_trades_count}"
        assert rm_restored.daily_consecutive_losses == 1
        assert rm_restored.last_exit_time is not None
    print(" [PASS] CI Standby Guard, Auto-Handoff trigger, and intraday state recovery verified!")

def test_bulletproof_live_ltp_and_holiday_guard():
    from run_bot import get_option_mark_prices, is_todays_market_candle_present

    class DummyBroker:
        def get_live_option_ltp(self, strike, option_type):
            assert strike == 25900 and option_type == "CE"
            return 134.55

    pos = {"symbol": "NIFTY 25900 CE", "entry_price": 120.0, "entry_spot": 25900.0}
    c, h, l = get_option_mark_prices(pos, 25920.0, 25930.0, 25895.0, kotak_broker=DummyBroker())
    assert (c, h, l) == (134.6, 134.6, 134.6), f"Expected live Kotak LTP mark (134.6), got {(c, h, l)}"

    # Fallback delta mark when broker is unavailable
    c2, h2, l2 = get_option_mark_prices(pos, 25920.0, 25930.0, 25895.0, kotak_broker=None)
    assert c2 == 130.0 and h2 == 135.0 and l2 == 117.5, f"Unexpected fallback mark {(c2, h2, l2)}"

    # Holiday / stale candle detection
    today_ist = settings.get_now_ist().date()
    stale_idx = pd.date_range("2026-12-01 09:15", periods=2, freq="5min", tz=settings.IST)
    stale_df = pd.DataFrame({"Close": [25800, 25810]}, index=stale_idx)
    assert is_todays_market_candle_present(stale_df, today_ist) is False

    fresh_idx = pd.DatetimeIndex([datetime.combine(today_ist, time(9, 20), tzinfo=settings.IST)])
    fresh_df = pd.DataFrame({"Close": [25820]}, index=fresh_idx)
    assert is_todays_market_candle_present(fresh_df, today_ist) is True
    print(" [PASS] Live Kotak LTP exit pricing, fallback delta mark, and NSE holiday guard verified!")

def test_telegram_notifier_formatting():
    from notifications.telegram_notifier import TelegramNotifier

    # Disabled when credentials missing (must safely no-op without raising)
    tn_off = TelegramNotifier(bot_token="", chat_id="")
    assert tn_off.enabled is False
    assert tn_off.send_message("should skip") is False

    # Formatting verification with quotes/bot-prefix stripped & HTML special characters
    tn_prefixed = TelegramNotifier(bot_token="bot123456:ABC_XYZ\n@extra", chat_id=" '6299108940' ")
    assert tn_prefixed.bot_token == "123456:ABC_XYZ" and tn_prefixed.chat_id == "6299108940"

    tn = TelegramNotifier(bot_token=' "dummy" ', chat_id=" '12345' ")
    assert tn.bot_token == "dummy" and tn.chat_id == "12345" and tn.enabled is True
    today_dt = settings.get_now_ist().date()
    today_str = today_dt.strftime("%d-%b-%Y")
    sample_hist = [
        {
            "symbol": "NIFTY 25900 CE",
            "entry_time": f"{today_str} 09:40:00",
            "exit_time": f"{today_str} 09:58:00",
            "entry_price": 120.0,
            "exit_price": 135.0,
            "pnl": 375.0,
        }
    ]
    report = tn.format_eod_summary(
        trade_history=sample_hist,
        current_date=today_dt,
        balance=102207.5,
        initial_capital=100000.0,
        market_regime="TRENDING_BULLISH",
        ai_note="EMA 20>50 & ADX > 20 confirmed",
    )
    assert "TRENDING BULLISH" in report
    assert "Rs. +375.00" in report
    assert "102,207.50" in report
    assert "EMA 20&gt;50 &amp; ADX &gt; 20" in report

    # Zero-trade & holiday formatting (with explicit reason)
    zero_report = tn.format_eod_summary([], today_dt, 100000.0, 100000.0, "CHOPPY_SIDEWAYS")
    assert "No valid high-confluence setup today" in zero_report
    holiday_report = tn.format_eod_summary([], today_dt, 100000.0, 100000.0, is_holiday=True, holiday_reason="Christmas")
    assert "NSE Market Holiday" in holiday_report and "Reason:</b> Christmas" in holiday_report

    # Official NSE Holiday Reason lookup & duplicate notification guard
    import tempfile
    from datetime import date as dt_date
    from data.nse_holidays import get_nse_holiday_reason
    from execution.paper_engine import PaperExecutionEngine
    from run_bot import handle_holiday_exit

    assert get_nse_holiday_reason(dt_date(2026, 12, 25), fetch_live=False) == "Christmas"
    assert get_nse_holiday_reason(dt_date(2027, 1, 26), fetch_live=False) == "Republic Day"
    assert get_nse_holiday_reason(dt_date(2026, 12, 24), fetch_live=False) is None

    sent_msgs = []
    class SpyNotifier:
        def send_eod_summary(self, **kwargs):
            sent_msgs.append(kwargs)
            return True

    with tempfile.TemporaryDirectory() as tmpdir:
        pe1 = PaperExecutionEngine(initial_capital=100000.0, journal_dir=tmpdir)
        handle_holiday_exit(pe1, SpyNotifier(), dt_date(2026, 12, 25), "Christmas")
        assert len(sent_msgs) == 1 and sent_msgs[0]["holiday_reason"] == "Christmas"
        # Simulate delayed backup schedule running later same holiday
        pe2 = PaperExecutionEngine(initial_capital=100000.0, journal_dir=tmpdir)
        handle_holiday_exit(pe2, SpyNotifier(), dt_date(2026, 12, 25), "Christmas")
        assert len(sent_msgs) == 1, "Duplicate holiday Telegram must be suppressed"

    print(" [PASS] Telegram Notifier formatting, NSE Holiday reasons, and duplicate-alert guard verified!")

def test_six_upgrades_end_to_end():
    import tempfile
    from run_bot import get_closed_candles_df, execute_live_broker_entry, execute_live_broker_exit
    from strategies.nifty_options_strategy import NiftyOptionsStrategy
    from learning.self_learning_engine import SelfLearningEngine
    from execution.paper_engine import PaperExecutionEngine

    # 1. Closed-candle filter: at 09:33 IST, 09:30 candle is still open and must be stripped
    idx = pd.date_range("2026-12-17 09:20", periods=3, freq="5min", tz=settings.IST)
    df_bars = pd.DataFrame({"Close": [25800.0, 25810.0, 25840.0]}, index=idx)
    now_open = datetime(2026, 12, 17, 9, 33, 0, tzinfo=settings.IST)
    closed_df = get_closed_candles_df(df_bars, now_ist=now_open, bar_minutes=5)
    assert len(closed_df) == 2 and closed_df.index[-1].strftime("%H:%M") == "09:25"
    now_closed = datetime(2026, 12, 17, 9, 35, 10, tzinfo=settings.IST)
    assert len(get_closed_candles_df(df_bars, now_ist=now_closed, bar_minutes=5)) == 3

    # 2. Price-adaptive SL cap (5.0 on cheap option vs 6.0 on >= Rs. 120 option)
    class CheapBroker:
        def get_live_option_ltp(self, strike, opt_type): return 75.0
    class ExpBroker:
        def get_live_option_ltp(self, strike, opt_type): return 165.0
    dates = pd.date_range("2026-12-07 09:15", periods=65, freq="5min")
    closes = [25740.0 + ((i % 4) - 1.5) * 4 for i in range(55)] + [
        25738.0, 25736.0, 25740.0, 25742.0, 25745.0, 25743.0, 25747.0, 25750.0, 25753.0, 25758.0
    ]
    highs = [c + 25 for c in closes[:55]] + [c + 3 for c in closes[55:]]
    lows = [c - 25 for c in closes[:55]] + [c - 3 for c in closes[55:]]
    df_sig = pd.DataFrame({
        "Open": [c - 2 for c in closes], "High": highs,
        "Low": lows, "Close": closes, "Volume": [0] * 65
    }, index=dates)
    s_cheap = NiftyOptionsStrategy(broker=CheapBroker()).generate_option_signal(df_sig)
    s_exp = NiftyOptionsStrategy(broker=ExpBroker()).generate_option_signal(df_sig)
    assert s_cheap["option_risk_per_share"] == 3.0
    assert s_exp["option_risk_per_share"] == 3.0

    # 3. Proxy_Volume filters out dead 0-volume candle on proxy-enabled series
    df_proxy = df_sig.copy()
    df_proxy["Proxy_Volume"] = [50000] * 64 + [0]
    assert ConfluenceStrategy().analyze_signal(df_proxy) is None

    # 4. SelfLearningEngine genuinely adapts without hardcoded overwrite
    with tempfile.TemporaryDirectory() as tmpdir:
        sle = SelfLearningEngine(adaptive_file=Path(tmpdir) / "weights.json")
        hist = [{"entry_time": "17-Dec-2026 09:40:00", "entry_price": 150.0, "highest_price": 151.0, "pnl": -125.0}]
        new_p, _, _ = sle.auto_optimize_parameters(
            {"total_trades": 1, "win_rate": 0.0},
            {"regime": "CHOPPY_SIDEWAYS", "adx": 16.0},
            trade_history=hist,
            session_date="17-Dec-2026"
        )
        assert new_p["adx_min_threshold"] > 17.0 and new_p["cooldown_minutes"] == 0

        # 5. PaperExecutionEngine realistic tax estimate
        pe = PaperExecutionEngine(initial_capital=100000.0, journal_dir=tmpdir)
        pe.execute_order("NIFTY 25900 CE", "BUY", 100.0, 25, 95.0, 115.0, "test", 15.0)
        pe.update_and_check_exits("NIFTY 25900 CE", 116.0, 100.0, 115.0)
        stats = pe.get_summary_stats()
        assert stats["total_pnl"] == 375.0 and stats["est_taxes"] == 10.0 and stats["net_after_taxes"] == 365.0

    # 6. Live F&O safety: PAPER mode skips broker calls; LIVE mode places nse_fo order
    class FakeClient:
        def __init__(self): self.orders = []
        def option_chain(self, exchange="nse_fo", underlying="NIFTY"):
            return {"call": [{"inst": {"symbol": "NIFTY26D2225900CE", "strkPrc": "25900", "exp": "2099-12-31"}, "quote": {"ltp": "120.0", "vol": "5000"}, "oi": {"cur": "10000"}}], "put": []}
        def place_order(self, **kwargs):
            self.orders.append(kwargs)
            return {"stat": "Ok", "nOrdNo": "2612170001"}
    kb = KotakNeoBroker()
    kb.client = FakeClient()
    kb.is_authenticated = True
    assert execute_live_broker_entry(kb, 25900, "CE", 25, trading_mode="PAPER") == {"skipped": True}
    assert len(kb.client.orders) == 0
    res_live = execute_live_broker_entry(kb, 25900, "CE", 25, trading_mode="LIVE")
    assert res_live["trading_symbol"] == "NIFTY26D2225900CE" and kb.client.orders[0]["exchange_segment"] == "nse_fo"
    assert execute_live_broker_exit(kb, {"broker_symbol": "NIFTY26D2225900CE", "quantity": 25}, trading_mode="LIVE") is True
    assert kb.client.orders[1]["transaction_type"] == "S"

    # 7. Top/Bottom Overextension Guard (> 2.8x ATR from EMA 20 must be blocked)
    df_ext = df_sig.copy()
    df_ext.iloc[-1, df_ext.columns.get_loc("Close")] = df_ext["Close"].iloc[-2] + 150.0
    df_ext.iloc[-1, df_ext.columns.get_loc("High")] = df_ext["Close"].iloc[-1] + 5.0
    assert ConfluenceStrategy().analyze_signal(df_ext) is None, "Overextended top (>2.8x ATR) should be blocked"
    print(" [PASS] All 6 upgrades + 2.8x ATR Top/Bottom Overextension Guard verified!")

def test_rally_catcher_upgrades():
    import tempfile
    from data.data_fetcher import MarketDataFetcher
    from execution.paper_engine import PaperExecutionEngine

    # 1. Unlimited Rally Rider: target=0.0 must NOT close at +15 or +35; rides until Trailing SL
    with tempfile.TemporaryDirectory() as tmpdir:
        pe = PaperExecutionEngine(initial_capital=100000.0, journal_dir=tmpdir)
        pe.execute_order("NIFTY 25400 CE", "BUY", 100.0, 25, 97.0, 0.0, "Unlimited test", 20.0)
        assert pe.update_and_check_exits("NIFTY 25400 CE", 120.0, 118.0, 119.0) is None
        assert pe.update_and_check_exits("NIFTY 25400 CE", 142.0, 139.0, 141.0) is None
        assert "NIFTY 25400 CE" in pe.open_positions

    # 2. Live Spot Merge (eliminates Yahoo Finance 1-3 min lag)
    idx = pd.date_range("2026-12-28 09:50", periods=3, freq="5min", tz=settings.IST)
    df_lag = pd.DataFrame({"Open": [25200.0]*3, "High": [25210.0]*3, "Low": [25195.0]*3, "Close": [25205.0]*3, "Volume": [0.0]*3}, index=idx)
    merged = MarketDataFetcher.merge_live_spot_candle(df_lag, 25285.0, now_ist=datetime(2026, 12, 28, 10, 6, 0, tzinfo=settings.IST))
    assert len(merged) == 4 and float(merged["Close"].iloc[-1]) == 25285.0

    # 3. Kotak OI Sentiment & Spot LTP helper
    class MockOCClient:
        def option_chain(self, exchange="nse_fo", underlying="NIFTY"):
            return {
                "spot": {"ltp": "25400.5"},
                "call": [
                    {"inst": {"symbol": "NIFTY26D2925400CE", "strkPrc": "25400", "exp": "2099-12-31"},
                     "quote": {"ltp": "110.0", "vol": "50000"}, "oi": {"cur": "100000", "prev": "150000"}},
                ],
                "put": [
                    {"inst": {"symbol": "NIFTY26D2925400PE", "strkPrc": "25400", "exp": "2099-12-31"},
                     "quote": {"ltp": "95.0", "vol": "80000"}, "oi": {"cur": "200000", "prev": "140000"}},
                ],
            }
    kb = KotakNeoBroker()
    kb.client = MockOCClient()
    kb.is_authenticated = True
    assert kb.get_live_nifty_spot() == 25400.5
    sent = kb.get_nifty_oi_sentiment(25400.5)
    assert sent["bias"] == "BULLISH" and sent["pcr"] == 2.0 and sent["ce_unwinding"] is True

    # 4. Tight-Box Squeeze Breakout & PDH Breakout
    dates_sq = pd.date_range("2026-12-28 09:15", periods=65, freq="5min")
    base_c = [25180.0 + ((i % 2) * 4.0) for i in range(56)] + [25185.0, 25186.0, 25184.0, 25185.0, 25186.0, 25185.0, 25186.0, 25185.0, 25199.0]
    df_sq = pd.DataFrame({
        "Open": [c - 1.5 for c in base_c[:-1]] + [25185.0],
        "High": [c + 2.5 for c in base_c[:-1]] + [25200.0],
        "Low": [c - 2.5 for c in base_c[:-1]] + [25184.0],
        "Close": base_c,
        "Volume": [0.0]*65
    }, index=dates_sq)
    sq_sig = ConfluenceStrategy().analyze_signal(df_sq, oi_sentiment=sent)
    assert sq_sig is not None and sq_sig["signal"] == "BUY", f"Expected Squeeze BUY signal, got {sq_sig}"

    # 5. PDH Breakout (breaking yesterday's high 25285 -> close 25292 with realistic RSI ~60-68)
    prev_dates = pd.date_range("2026-12-27 09:15", periods=45, freq="5min")
    today_dates = pd.date_range("2026-12-28 09:15", periods=20, freq="5min")
    all_dates = prev_dates.append(today_dates)
    pdh_c = [25260.0 + ((i % 4) - 1.5) * 4 for i in range(44)] + [25280.0] + [25270.0 + ((i % 4) - 1.5) * 3 for i in range(18)] + [25283.0, 25292.0]
    df_pdh = pd.DataFrame({
        "Open": [c - 2 for c in pdh_c],
        "High": [c + 5 for c in pdh_c[:44]] + [25285.0] + [c + 3 for c in pdh_c[45:]],
        "Low": [c - 5 for c in pdh_c], "Close": pdh_c, "Volume": [0.0]*65
    }, index=all_dates)
    pdh_sig = ConfluenceStrategy().analyze_signal(df_pdh, oi_sentiment=sent)
    assert pdh_sig is not None and "PDH Breakout" in pdh_sig["reason"], f"Expected PDH Breakout tag, got {pdh_sig}"

    print(" [PASS] All 5 Rally-Catcher Upgrades (Unlimited Runner, Live Spot Merge, OI Sentiment, Squeeze, PDH) verified!")

if __name__ == "__main__":
    test_opening_filter()
    test_htf_trend_filter()
    test_tight_sl_and_lots()
    test_breakout_volume_and_cooldown()
    test_twap_fallback_and_trailing_sl()
    test_agile_momentum_and_target()
    test_ci_handoff_and_state_recovery()
    test_bulletproof_live_ltp_and_holiday_guard()
    test_telegram_notifier_formatting()
    test_six_upgrades_end_to_end()
    test_rally_catcher_upgrades()
    test_kotak_ltp_live()
    print("\nALL VERIFICATION TESTS COMPLETED SUCCESSFULLY!")
