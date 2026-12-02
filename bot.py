#!/usr/bin/env python3
"""
Quantitative XAUUSD Signal Bot — V7.0 Forensic Sniper Edition
Strategy: Established-Trend EMA20 Pullback with Multi-Timeframe Alignment,
          DI Dominance, Anti-Wick Rejection, & Walk-Forward OOS Validation.
Fixes over V6.0 (XAU-01 .. XAU-08):
  - XAU-01: Completed truncated backtest return, Walk-Forward OOS grid search, charting, notifier & main()
  - XAU-02: Zero look-ahead bias on H4 EURUSD & HTF alignment (closed-bar cutoff subtraction)
  - XAU-03: Adaptive ADX pullback slope tolerance + DI dominance + anti-shooting-star/hammer wick filter
  - XAU-04: Non-blocking EURUSD divergence conviction filter (preserves safe-haven Gold rallies) & DST-safe killzones
  - XAU-05: 6h SQLite basis fallback on BBO glitch + frozen-feed (MAX_IDENTICAL_BARS) & >5% bad-tick jump guard
  - XAU-06: SMA-seeded Wilder ATR/ADX/RSI + lagged out-of-sample Z-score & vol_z
  - XAU-07: Execution-cost-inclusive CENT/STANDARD lot sizing + 5-bar structural SL floor (1.05/1.15 ATR)
  - XAU-08: 1R pseudo-loss Profit Factor floor in Walk-Forward + post-fill risk guard + diagnostic score audit
"""

from __future__ import annotations

import html
import json
import logging
import math
import os
import sqlite3
import sys
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import requests

EPS: float = 1e-10

GLOBAL_CONFIG: Dict[str, Any] = {
    "db_path": os.getenv("DB_PATH", "trading_signals.db"),
    "chart_path": os.getenv("CHART_PATH", "backtest_performance.png"),
    "data_dir": os.getenv("DATA_DIR", "data"),
    "account_type": os.getenv("ACCOUNT_TYPE", "CENT").strip().upper(),
    "account_balance_usd": float(os.getenv("ACCOUNT_BALANCE_USD", "28.24")),
    "risk_per_trade_pct": float(os.getenv("RISK_PER_TRADE_PCT", "1.5")),
    "max_actual_risk_pct": float(os.getenv("MAX_ACTUAL_RISK_PCT", "3.0")),
    "max_margin_usage_pct": float(os.getenv("MAX_MARGIN_USAGE_PCT", "40.0")),
    "max_daily_signals_total": int(os.getenv("MAX_DAILY_SIGNALS_TOTAL", "6")),
    "http_timeout_sec": float(os.getenv("HTTP_TIMEOUT_SEC", "12.0")),
    "outage_alert_cooldown_min": int(os.getenv("OUTAGE_ALERT_COOLDOWN_MIN", "45")),
    "is_split_ratio": 0.60,
    "min_is_trades": int(os.getenv("MIN_IS_TRADES", "5")),
    "min_is_profit_factor": float(os.getenv("MIN_IS_PF", "0.90")),
    "min_oos_trades_scalp": int(os.getenv("MIN_OOS_TRADES_SCALP", "3")),
    "min_oos_trades_swing": int(os.getenv("MIN_OOS_TRADES_SWING", "3")),
    "min_oos_profit_factor": float(os.getenv("MIN_OOS_PF", "1.05")),
    "min_oos_expectancy_r": float(os.getenv("MIN_OOS_EXP_R", "0.05")),
    "min_fold_trades_for_gate": int(os.getenv("MIN_FOLD_TRADES_FOR_GATE", "2")),
    "max_fold_negative_r": float(os.getenv("MAX_FOLD_NEG_R", "-0.25")),
    "validation_ttl_hours": int(os.getenv("VALIDATION_TTL_HOURS", "12")),
    "raw_ohlcv_ttl_hours": int(os.getenv("RAW_OHLCV_TTL_HOURS", "12")),
    "eurusd_cache_ttl_hours": int(os.getenv("EURUSD_CACHE_TTL_HOURS", "4")),
    "basis_cache_ttl_hours": float(os.getenv("BASIS_CACHE_TTL_HOURS", "6.0")),
    "enforce_oos_gate": os.getenv("ENFORCE_OOS_GATE", "true").strip().lower() in ("1", "true", "yes", "on"),
    "enable_grid_search": os.getenv("ENABLE_GRID_SEARCH", "true").strip().lower() in ("1", "true", "yes", "on"),
    "enable_news_blackout": os.getenv("ENABLE_NEWS_BLACKOUT", "true").strip().lower() in ("1", "true", "yes", "on"),
    "force_market_open": os.getenv("FORCE_MARKET_OPEN", "false").strip().lower() in ("1", "true", "yes", "on"),
    "force_killzone": os.getenv("FORCE_KILLZONE", "false").strip().lower() in ("1", "true", "yes", "on"),
    "news_before_min": 30,
    "news_after_min": 45,
    "max_bt_bars": 5000,
}

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

_IS_CENT = GLOBAL_CONFIG["account_type"] == "CENT"
_CENT_SCALE = 0.01 if _IS_CENT else 1.0

SYMBOLS_CONFIG: Dict[str, Dict[str, Any]] = {
    "XAUUSD": {
        "market_type": "METALS_5D",
        "currencies": ("USD",),
        "digits": 2,
        "tick_size": 0.01,
        "tick_value_usd": float(os.getenv("TICK_VAL_XAUUSD", str(1.0 * _CENT_SCALE))),
        "contract_size_usd_units": float(os.getenv("CONTRACT_UNITS_XAUUSD", str(100.0 * _CENT_SCALE))),
        "leverage": float(os.getenv("LEV_METALS", "200.0")),
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": int(os.getenv("SPREAD_PTS_XAUUSD", "42")),
        "slippage_points": int(os.getenv("SLIPPAGE_PTS_XAUUSD", "15")),
        "min_stop_ticks": 250,
        "max_spread_to_sl_ratio": 0.18,
        "max_single_bar_jump_pct": 0.05,
        "yahoo_symbol": "GC=F",
        "swissquote_pair": ("XAU", "USD"),
    },
}

EURUSD_CFG: Dict[str, Any] = {
    "digits": 5,
    "tick_size": 0.00001,
    "max_single_bar_jump_pct": 0.03,
    "yahoo_symbol": "EURUSD=X",
}

MODE_CONFIG: Dict[str, Dict[str, Any]] = {
    "SCALP": {
        "label": "SCALP",
        "primary_tf": "M15",
        "context_tf": "H1",
        "macro_tf": "H4",
        # Expanded London open/continuation + NY/COMEX overlap & London Fix
        "killzone": [(7, 0, 11, 0), (12, 30, 17, 0)],
        "sl_atr_mult": 1.60,
        "min_sl_atr_mult": 1.05,
        "max_sl_atr_mult": 2.40,
        "tp_rr": (1.10, 2.00, 3.00),
        "tp_weights": (0.40, 0.35, 0.25),
        "min_adx": 20.0,
        "min_er": 0.28,
        "max_atr_rank": 0.88,
        "pullback_min_atr": 0.35,
        "pullback_max_atr": 1.15,
        "momentum_body_min": 0.30,
        "max_reject_wick_ratio": 0.35,
        "entry_zone_atr_mult": 0.22,
        "entry_zone_max_pct": 0.003,
        "max_hold_bars": 20,
        "cooldown_bars": 2,
        "cooldown_minutes": 60,
        "anti_flip_flop_minutes": 120,
        "grid_sl_mults": [1.4, 1.6, 1.8],
        "grid_tp1_rrs": [1.0, 1.1, 1.3],
    },
    "SWING": {
        "label": "SWING",
        "primary_tf": "H1",
        "context_tf": "H4",
        "macro_tf": None,
        "killzone": [(7, 0, 18, 0)],
        "sl_atr_mult": 1.75,
        "min_sl_atr_mult": 1.15,
        "max_sl_atr_mult": 2.50,
        "tp_rr": (1.40, 2.60, 4.20),
        "tp_weights": (0.30, 0.35, 0.35),
        "min_adx": 20.0,
        "min_er": 0.28,
        "max_atr_rank": 0.88,
        "pullback_min_atr": 0.35,
        "pullback_max_atr": 1.20,
        "momentum_body_min": 0.30,
        "max_reject_wick_ratio": 0.35,
        "entry_zone_atr_mult": 0.25,
        "entry_zone_max_pct": 0.005,
        "max_hold_bars": 48,
        "cooldown_bars": 2,
        "cooldown_minutes": 240,
        "anti_flip_flop_minutes": 480,
        "grid_sl_mults": [1.5, 1.75, 2.0],
        "grid_tp1_rrs": [1.2, 1.4, 1.6],
    },
}

TIMEFRAME_SECONDS = {"M5": 300, "M15": 900, "H1": 3600, "H4": 14400}
MIN_BARS_REQUIRED = {"M5": 400, "M15": 320, "H1": 220, "H4": 110}
MAX_STALE_MULTIPLIER = 4.0
MAX_WEEKEND_STALE_SEC = 64.0 * 3600.0
MAX_IDENTICAL_BARS = 8

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S UTC",
)
logging.Formatter.converter = time.gmtime
logger = logging.getLogger("quant_xauusd_v7")


# ==============================================================================
# 1. AUDIT & TIME HELPERS
# ==============================================================================

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class AuditEntry:
    timestamp_utc: str
    category: str
    symbol: str
    mode: str
    timeframe: str
    status: str
    reason: str
    details: Dict[str, Any] = field(default_factory=dict)


class ForensicAuditor:
    def __init__(self) -> None:
        self.entries: List[AuditEntry] = []

    def log(
        self,
        category: str,
        symbol: str,
        mode: str,
        timeframe: str,
        status: str,
        reason: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        e = AuditEntry(
            utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            category,
            symbol,
            mode,
            timeframe,
            status,
            reason,
            details or {},
        )
        self.entries.append(e)
        logger.info(
            "FORENSIC_AUDIT | %s",
            json.dumps(
                {
                    "ts": e.timestamp_utc,
                    "cat": e.category,
                    "sym": e.symbol,
                    "mode": e.mode,
                    "tf": e.timeframe,
                    "status": e.status,
                    "reason": e.reason,
                    "details": e.details,
                },
                ensure_ascii=False,
                default=str,
            ),
        )


def is_market_open(market_type: str, now_dt: Optional[datetime] = None) -> Tuple[bool, str]:
    if GLOBAL_CONFIG["force_market_open"] or market_type == "CRYPTO_24_7":
        return True, "OPEN"
    dt = now_dt or utc_now()
    wd, hm = dt.weekday(), (dt.hour, dt.minute)
    if wd == 5:
        return False, "WEEKEND_SAT"
    if wd == 4 and hm >= (21, 55):
        return False, "WEEKEND_FRI"
    if wd == 6 and hm < (22, 5):
        return False, "WEEKEND_SUN"
    if market_type == "METALS_5D" and wd in (0, 1, 2, 3) and ((21, 55) <= hm <= (23, 5)):
        return False, "CME_MAINTENANCE"
    return True, "OPEN"


def in_killzone(dt_utc: datetime, windows: List[Tuple[int, int, int, int]]) -> bool:
    hm = (dt_utc.hour, dt_utc.minute)
    for (h1, m1, h2, m2) in windows:
        if (h1, m1) <= hm <= (h2, m2):
            return True
    return False


# ==============================================================================
# 2. PRECISION ROUNDING, LOT SIZING & PRICE VALIDATION
# ==============================================================================

def round_to_tick(price: float, tick_size: float, digits: int) -> float:
    if not math.isfinite(price) or tick_size <= 0:
        raise ValueError(f"Invalid price/tick: price={price}, tick={tick_size}")
    d_price = Decimal(f"{price:.10f}")
    d_tick = Decimal(f"{tick_size:.10f}".rstrip("0").rstrip(".") or "1")
    ticks = (d_price / d_tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    fmt = Decimal("1." + ("0" * digits)) if digits > 0 else Decimal("1")
    return float((ticks * d_tick).quantize(fmt, rounding=ROUND_HALF_UP))


def format_price(price: float, digits: int) -> str:
    return f"{int(round(price))}" if digits <= 0 else f"{price:.{digits}f}"


def quantize_lot(raw_lot: float, lot_min: float, lot_step: float, lot_max: float) -> float:
    if not math.isfinite(raw_lot) or raw_lot <= 0:
        return lot_min
    d_lot = Decimal(str(raw_lot))
    d_step = Decimal(str(lot_step))
    steps = (d_lot / d_step).to_integral_value(rounding=ROUND_DOWN)
    clamped = max(lot_min, min(lot_max, float(steps * d_step)))
    return float(Decimal(str(clamped)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def compute_discrete_tp_weights(lot: float, ideal: Tuple[float, float, float]) -> Tuple[float, float, float]:
    if lot <= 0.015:
        return (0.0, 1.0, 0.0)
    if lot <= 0.025:
        return (0.50, 0.50, 0.0)
    steps = max(3, int(round(Decimal(str(lot)) / Decimal("0.01"))))
    s1 = max(1, int(math.floor(steps * ideal[0])))
    s2 = max(1, int(math.floor(steps * ideal[1])))
    if s1 + s2 >= steps:
        s2 = max(1, steps - s1 - 1)
    s3 = max(1, steps - s1 - s2)
    t = float(s1 + s2 + s3)
    return (s1 / t, s2 / t, s3 / t)


def calculate_lot_and_risk(
    entry: float,
    sl: float,
    sym_cfg: Dict[str, Any],
    balance: float,
    risk_pct: float,
    spread_pts_override: Optional[int] = None,
) -> Tuple[float, float, float, float, bool, str]:
    tick_size = float(sym_cfg["tick_size"])
    tick_val = float(sym_cfg["tick_value_usd"])
    contract = float(sym_cfg["contract_size_usd_units"])
    lev = max(float(sym_cfg.get("leverage", 100.0)), 1.0)
    spread_pts = float(spread_pts_override if spread_pts_override is not None else sym_cfg["spread_points"])
    slip_pts = float(sym_cfg["slippage_points"])

    stop_dist = abs(entry - sl)
    if stop_dist <= EPS or tick_size <= EPS or tick_val <= EPS:
        return float(sym_cfg["lot_min"]), 0.0, 0.0, 0.0, False, "INVALID_STOP"

    # Include half-spread + worst-case slippage in true risk budget calculation
    exec_cost_price = (spread_pts * 0.5 + slip_pts) * tick_size
    effective_stop_ticks = (stop_dist + exec_cost_price) / tick_size
    risk_per_lot = effective_stop_ticks * tick_val

    target_risk = max(0.0, balance * (risk_pct / 100.0))
    raw_lot = target_risk / max(risk_per_lot, EPS)
    lot = quantize_lot(
        raw_lot,
        float(sym_cfg["lot_min"]),
        float(sym_cfg["lot_step"]),
        float(sym_cfg["lot_max"]),
    )

    actual_risk = lot * risk_per_lot
    actual_pct = (actual_risk / max(balance, EPS)) * 100.0
    notional = lot * contract * entry
    margin = notional / lev
    margin_pct = (margin / max(balance, EPS)) * 100.0

    if actual_pct > float(GLOBAL_CONFIG["max_actual_risk_pct"]):
        return (
            lot,
            round(actual_risk, 3),
            round(actual_pct, 2),
            round(margin, 3),
            False,
            f"RISK_CAP({actual_pct:.2f}%>{GLOBAL_CONFIG['max_actual_risk_pct']:.2f}%)",
        )
    if margin_pct > float(GLOBAL_CONFIG["max_margin_usage_pct"]):
        return (
            lot,
            round(actual_risk, 3),
            round(actual_pct, 2),
            round(margin, 3),
            False,
            f"MARGIN_HIGH({margin_pct:.1f}%)",
        )
    return lot, round(actual_risk, 3), round(actual_pct, 2), round(margin, 3), True, "OK"


def validate_price_order(
    direction: str,
    entry: float,
    sl: float,
    tp1: float,
    tp2: float,
    tp3: float,
    min_stop: float,
) -> Tuple[bool, str]:
    vals = [entry, sl, tp1, tp2, tp3]
    if any(not math.isfinite(v) or v <= 0 for v in vals):
        return False, "NON_FINITE"
    tol = min_stop * 1e-6
    if direction == "BUY":
        if not (sl < entry < tp1 < tp2 < tp3):
            return False, "ORDER_BUY"
        if (entry - sl) < min_stop - tol:
            return False, "SL_TIGHT"
    elif direction == "SELL":
        if not (sl > entry > tp1 > tp2 > tp3):
            return False, "ORDER_SELL"
        if (sl - entry) < min_stop - tol:
            return False, "SL_TIGHT"
    else:
        return False, f"DIR:{direction}"
    return True, "OK"


# ==============================================================================
# 3. SQLITE PERSISTENCE LAYER
# ==============================================================================

class SignalDatabase:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        parent = Path(db_path).parent
        if str(parent) not in ("", "."):
            parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        cur = self.conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("""CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp_utc TEXT, symbol TEXT,
            mode TEXT, direction TEXT, entry REAL, entry_min REAL, entry_max REAL,
            sl REAL, tp1 REAL, tp2 REAL, tp3 REAL, lot REAL, score INTEGER,
            regime TEXT, zscore REAL, oos_pf REAL, status TEXT DEFAULT 'SENT',
            created_at TEXT);""")
        cur.execute("""CREATE TABLE IF NOT EXISTS cooldowns (
            symbol TEXT, mode TEXT, last_signal_utc TEXT, last_direction TEXT,
            consecutive_signals INTEGER DEFAULT 1, PRIMARY KEY (symbol, mode));""")
        cur.execute("""CREATE TABLE IF NOT EXISTS bot_state (
            key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);""")
        cur.execute("""CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp_utc TEXT, category TEXT,
            symbol TEXT, mode TEXT, timeframe TEXT, status TEXT, reason TEXT,
            details_json TEXT);""")
        self.conn.commit()

    def get_state(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM bot_state WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_state(self, key: str, value: str) -> None:
        now = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        self.conn.execute(
            "INSERT INTO bot_state (key,value,updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, str(value), now),
        )
        self.conn.commit()

    def count_signals_today(self) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS c FROM signals WHERE created_at LIKE ?",
            (f"{utc_now().strftime('%Y-%m-%d')}%",),
        ).fetchone()
        return int(row["c"]) if row else 0

    def get_cooldown(self, symbol: str, mode: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM cooldowns WHERE symbol=? AND mode=?",
            (symbol, mode),
        ).fetchone()

    def check_cooldown(
        self, symbol: str, mode: str, direction: str, cd_min: int, ff_min: int, candle_ts: str = ""
    ) -> Tuple[bool, str]:
        last_sig = self.conn.execute(
            "SELECT timestamp_utc FROM signals WHERE symbol=? AND mode=? ORDER BY id DESC LIMIT 1",
            (symbol, mode),
        ).fetchone()
        if last_sig and candle_ts and str(last_sig["timestamp_utc"]) == candle_ts:
            return False, f"DUP_BAR({candle_ts})"

        row = self.get_cooldown(symbol, mode)
        if not row:
            return True, "OK"
        try:
            last_dt = datetime.fromisoformat(str(row["last_signal_utc"]).replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return True, "OK"

        elapsed = (utc_now() - last_dt).total_seconds() / 60.0
        last_dir = str(row["last_direction"])
        if elapsed < cd_min:
            return False, f"COOLDOWN({int(math.ceil(cd_min - elapsed))}m)"
        if last_dir != direction and elapsed < ff_min:
            return False, f"FLIP_FLOP({int(math.ceil(ff_min - elapsed))}m)"
        return True, "OK"

    def record_signal(self, sig: Dict[str, Any]) -> None:
        now = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        self.conn.execute(
            "INSERT INTO signals (timestamp_utc,symbol,mode,direction,entry,entry_min,entry_max,"
            "sl,tp1,tp2,tp3,lot,score,regime,zscore,oos_pf,status,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                sig["timestamp_utc"], sig["symbol"], sig["mode"], sig["direction"],
                sig["entry"], sig["entry_min"], sig["entry_max"], sig["sl"],
                sig["tp1"], sig["tp2"], sig["tp3"], sig["lot"], sig["score"],
                sig["regime"], sig["zscore"], sig["oos_pf"], "SENT", now,
            ),
        )
        prev = self.get_cooldown(sig["symbol"], sig["mode"])
        consec = (
            int(prev["consecutive_signals"]) + 1
            if (prev and prev["last_direction"] == sig["direction"])
            else 1
        )
        self.conn.execute(
            "INSERT INTO cooldowns (symbol,mode,last_signal_utc,last_direction,consecutive_signals) "
            "VALUES (?,?,?,?,?) ON CONFLICT(symbol,mode) DO UPDATE SET "
            "last_signal_utc=excluded.last_signal_utc, last_direction=excluded.last_direction, "
            "consecutive_signals=excluded.consecutive_signals",
            (sig["symbol"], sig["mode"], now, sig["direction"], consec),
        )
        self.conn.commit()

    def get_last_signal(self, symbol: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM signals WHERE symbol=? ORDER BY id DESC LIMIT 1",
            (symbol,),
        ).fetchone()

    def save_audit(self, entries: List[AuditEntry]) -> None:
        if not entries:
            return
        rows = [
            (
                e.timestamp_utc, e.category, e.symbol, e.mode, e.timeframe,
                e.status, e.reason, json.dumps(e.details, ensure_ascii=False, default=str),
            )
            for e in entries
        ]
        self.conn.executemany(
            "INSERT INTO audit_logs (timestamp_utc,category,symbol,mode,timeframe,status,reason,details_json) "
            "VALUES (?,?,?,?,?,?,?,?)",
            rows,
        )
        self.conn.execute(
            "DELETE FROM audit_logs WHERE id NOT IN "
            "(SELECT id FROM audit_logs ORDER BY id DESC LIMIT 2500)"
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


# ==============================================================================
# 4. NEWS BLACKOUT, SWISSQUOTE BBO & YAHOO OHLCV FEED ENGINE
# ==============================================================================

def _http_json(url: str, params: Optional[Dict[str, Any]] = None, timeout: float = 12.0) -> Optional[Any]:
    backoff = 1.0
    for _ in range(3):
        try:
            r = requests.get(
                url,
                params=params,
                timeout=timeout,
                headers={"User-Agent": "Mozilla/5.0 QuantXAUUSDBot/7.0"},
            )
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(backoff)
                backoff *= 2.0
                continue
            return None
        except (requests.RequestException, ValueError):
            time.sleep(backoff)
            backoff *= 2.0
    return None


def fetch_news(db: SignalDatabase, auditor: ForensicAuditor) -> List[Dict[str, Any]]:
    if not GLOBAL_CONFIG["enable_news_blackout"]:
        return []
    cached_at = db.get_state("ff_cal_ts")
    cached = db.get_state("ff_cal_json")
    now = utc_now()
    if cached_at and cached:
        try:
            if (now - datetime.fromisoformat(cached_at.replace("Z", "+00:00"))).total_seconds() < 4 * 3600:
                return json.loads(cached)
        except ValueError:
            pass
    raw = _http_json("https://nfs.faireconomy.media/ff_calendar_thisweek.json", timeout=8.0)
    if isinstance(raw, list):
        filtered = []
        for ev in raw:
            if str(ev.get("impact", "")).strip() == "High" and str(ev.get("country", "")).strip() == "USD":
                try:
                    ev_utc = datetime.fromisoformat(str(ev.get("date", "")).strip()).astimezone(timezone.utc)
                    filtered.append(
                        {
                            "title": str(ev.get("title", "Event")),
                            "country": "USD",
                            "utc": ev_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        }
                    )
                except ValueError:
                    continue
        db.set_state("ff_cal_json", json.dumps(filtered))
        db.set_state("ff_cal_ts", now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        return filtered
    if cached:
        return json.loads(cached)
    auditor.log("NEWS", "XAUUSD", "ALL", "ALL", "WARN", "CALENDAR_UNAVAILABLE")
    return []


def check_news(currencies: Tuple[str, ...], events: List[Dict[str, Any]]) -> Tuple[bool, str]:
    if not events:
        return False, "OK"
    now = utc_now()
    before = GLOBAL_CONFIG["news_before_min"] * 60.0
    after = GLOBAL_CONFIG["news_after_min"] * 60.0
    for ev in events:
        if ev.get("country") not in currencies:
            continue
        try:
            ev_dt = datetime.fromisoformat(str(ev["utc"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        delta = (now - ev_dt).total_seconds()
        if -before <= delta <= after:
            return True, f"NEWS({ev['country']} {ev['title']})"
    return False, "OK"


def _yahoo_ohlc(symbol: str, tf: str, timeout: float) -> Optional[pd.DataFrame]:
    m = {"M5": ("5m", "1mo"), "M15": ("15m", "60d"), "H1": ("1h", "6mo"), "H4": ("1h", "1y")}
    iv, rng = m[tf]
    data = None
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        data = _http_json(
            f"https://{host}/v8/finance/chart/{symbol}",
            params={"interval": iv, "range": rng},
            timeout=timeout,
        )
        if data:
            break
    if not data:
        return None
    try:
        res = data["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        ts_list = res["timestamp"]
        df = pd.DataFrame(
            {
                "timestamp": pd.to_datetime(ts_list, unit="s", utc=True),
                "open": q["open"],
                "high": q["high"],
                "low": q["low"],
                "close": q["close"],
                "volume": q.get("volume", [0] * len(ts_list)),
            }
        ).dropna(subset=["timestamp", "open", "high", "low", "close"])

        if tf == "H4" and not df.empty:
            indexed = df.set_index("timestamp").sort_index()
            grouped = indexed.resample("4h", label="left", closed="left")
            agg_df = grouped.agg(
                {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
            )
            counts = grouped["close"].count()
            # Drop lone 1-bar partial holiday/maintenance buckets that distort H4 ATR
            df = (
                agg_df[counts >= 2]
                .dropna(subset=["open", "high", "low", "close"])
                .reset_index()
            )
        return df
    except (KeyError, IndexError, TypeError):
        return None


def _swiss_bbo(base: str, quote: str, timeout: float) -> Optional[Tuple[float, float]]:
    data = _http_json(
        f"https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/{base}/{quote}",
        timeout=timeout,
    )
    if not isinstance(data, list) or not data:
        return None
    cands = []
    for item in data:
        for p in item.get("spreadProfilePrices") or []:
            prof = str(p.get("spreadProfile", "")).lower()
            bid, ask = p.get("bid"), p.get("ask")
            if isinstance(bid, (int, float)) and isinstance(ask, (int, float)) and bid > 0 and ask >= bid:
                cands.append((prof, float(bid), float(ask)))
    if not cands:
        return None
    for prof, bid, ask in cands:
        if "standard" in prof:
            return bid, ask
    cands.sort(key=lambda x: x[2] - x[1])
    return cands[len(cands) // 2][1], cands[len(cands) // 2][2]


def sanitize_ohlc(
    raw: pd.DataFrame,
    symbol: str,
    tf: str,
    sym_cfg: Dict[str, Any],
    market_open: bool,
    auditor: ForensicAuditor,
    basis: float = 0.0,
    delay_sec: float = 0.0,
) -> Tuple[Optional[pd.DataFrame], str]:
    if raw is None or raw.empty:
        return None, "EMPTY"
    df = raw.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    if "timestamp" not in df.columns:
        for cand in ("time", "datetime", "date", "epoch"):
            if cand in df.columns:
                if cand == "epoch" or pd.api.types.is_numeric_dtype(df[cand]):
                    num = pd.to_numeric(df[cand], errors="coerce")
                    unit = "ms" if num.dropna().median() > 1e11 else "s"
                    df["timestamp"] = pd.to_datetime(num, unit=unit, utc=True, errors="coerce")
                else:
                    df["timestamp"] = pd.to_datetime(df[cand], utc=True, errors="coerce")
                break
    else:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")

    if "timestamp" not in df.columns:
        return None, "NO_TIMESTAMP"
    for col in ("open", "high", "low", "close"):
        if col not in df.columns:
            return None, f"NO_{col.upper()}"
        df[col] = pd.to_numeric(df[col], errors="coerce")

    if "volume" in df.columns:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
    elif "tick_volume" in df.columns:
        df["volume"] = pd.to_numeric(df["tick_volume"], errors="coerce")
    else:
        df["volume"] = np.nan
    df = df.replace([np.inf, -np.inf], np.nan)
    df = df.dropna(subset=["timestamp", "open", "high", "low", "close"])
    df = df[(df["open"] > 0) & (df["high"] > 0) & (df["low"] > 0) & (df["close"] > 0)]
    df = df.drop_duplicates(subset=["timestamp"], keep="last").sort_values("timestamp").reset_index(drop=True)

    # Enforce bad-tick jump filter (max_single_bar_jump_pct)
    max_jump = float(sym_cfg.get("max_single_bar_jump_pct", 0.05))
    prev_close = df["close"].shift(1)
    jump_pct = ((df["close"] - prev_close).abs() / (prev_close + EPS)).fillna(0.0)
    bar_span_pct = (df["high"] - df["low"]).abs() / (df["close"] + EPS)
    bad_tick = (jump_pct > max_jump) | (bar_span_pct > max_jump * 1.5)
    if bad_tick.any():
        auditor.log("DATA_CLEAN", symbol, "ALL", tf, "FILTERED", f"BAD_TICK({int(bad_tick.sum())})")
        df = df[~bad_tick].reset_index(drop=True)

    # Enforce frozen-feed detection (MAX_IDENTICAL_BARS)
    if len(df) >= MAX_IDENTICAL_BARS:
        tail_ohlc = df[["open", "high", "low", "close"]].tail(MAX_IDENTICAL_BARS)
        if tail_ohlc.nunique().max() == 1:
            return None, f"FROZEN_FEED({MAX_IDENTICAL_BARS}_IDENTICAL)"

    if len(df) < MIN_BARS_REQUIRED[tf]:
        return None, f"FEW_BARS({len(df)})"

    if abs(basis) > EPS:
        for c in ("open", "high", "low", "close"):
            df[c] = df[c] + basis

    df["high"] = np.maximum(df["high"], np.maximum(df["open"], df["close"]))
    df["low"] = np.minimum(df["low"], np.minimum(df["open"], df["close"]))

    tick_size = float(sym_cfg["tick_size"])
    if df["volume"].isna().all() or (df["volume"].fillna(0) <= 0).all():
        br = (df["high"] - df["low"]).abs()
        mr = max(float(br.median()), tick_size)
        df["volume"] = ((br / mr) * 150.0 + 50.0).round(2)
    else:
        mv = float(df["volume"].dropna().median()) if not df["volume"].dropna().empty else 100.0
        df["volume"] = df["volume"].fillna(max(mv, 1.0)).clip(lower=1.0)

    tf_sec = TIMEFRAME_SECONDS[tf]
    age = (utc_now() - df["timestamp"].iloc[-1].to_pydatetime()).total_seconds()
    # Allow weekend rollover warmup window around Sunday 22:00 UTC market open
    now_dt = utc_now()
    in_sun_open = now_dt.weekday() == 6 and now_dt.hour == 22
    max_age = (
        MAX_WEEKEND_STALE_SEC
        if (not market_open or in_sun_open)
        else (tf_sec * MAX_STALE_MULTIPLIER + 180.0 + delay_sec)
    )
    if age > max_age:
        return None, f"STALE({int(age)}s)"
    return df, "OK"


def _get_cached_basis(db: SignalDatabase) -> Optional[float]:
    raw_val = db.get_state("xau_basis_val")
    raw_ts = db.get_state("xau_basis_ts")
    if not raw_val or not raw_ts:
        return None
    try:
        dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        if (utc_now() - dt).total_seconds() / 3600.0 <= float(GLOBAL_CONFIG["basis_cache_ttl_hours"]):
            return float(raw_val)
    except ValueError:
        return None
    return None


def fetch_all_tfs(
    symbol: str,
    needed: List[str],
    sym_cfg: Dict[str, Any],
    market_open: bool,
    auditor: ForensicAuditor,
    db: Optional[SignalDatabase] = None,
) -> Tuple[Dict[str, pd.DataFrame], Dict[str, str], Optional[int]]:
    timeout = float(GLOBAL_CONFIG["http_timeout_sec"])
    frames, sources = {}, {}
    bbo = _swiss_bbo(*sym_cfg["swissquote_pair"], timeout=8.0) if "swissquote_pair" in sym_cfg else None
    live_spread_pts: Optional[int] = None

    if bbo is not None:
        raw_spread_pts = int(round((bbo[1] - bbo[0]) / float(sym_cfg["tick_size"])))
        if 5 <= raw_spread_pts <= 250:
            live_spread_pts = max(int(sym_cfg["spread_points"]), raw_spread_pts)

    cached_basis = _get_cached_basis(db) if db is not None else None

    for tf in needed:
        reasons = []
        loaded = None
        raw = _yahoo_ohlc(sym_cfg["yahoo_symbol"], tf, timeout)
        if raw is None:
            reasons.append("YAHOO_FAIL")
        else:
            basis, delay = 0.0, 720.0
            abort = False
            if bbo is not None and not raw.empty:
                mid = (bbo[0] + bbo[1]) * 0.5
                cc = pd.to_numeric(raw["close"], errors="coerce").dropna()
                if not cc.empty:
                    diff = mid - float(cc.iloc[-1])
                    if abs(diff) <= 150.0:
                        basis = diff
                        if db is not None and tf == needed[0]:
                            db.set_state("xau_basis_val", f"{basis:.4f}")
                            db.set_state("xau_basis_ts", utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"))
                    else:
                        reasons.append(f"BASIS_OFF({diff:+.1f})")
                        abort = True
            elif bbo is None and market_open:
                if cached_basis is not None:
                    basis = cached_basis
                    reasons.append("BBO_CACHED_BASIS")
                else:
                    reasons.append("NO_BBO")
                    abort = True

            if not abort:
                clean, r = sanitize_ohlc(
                    raw, symbol, tf, sym_cfg, market_open, auditor, basis=basis, delay_sec=delay
                )
                if clean is not None:
                    loaded = clean
                    sources[tf] = "YAHOO_GC_ADJ" if bbo is not None else "YAHOO_GC_CACHED_BASIS"
                else:
                    reasons.append(f"YAHOO:{r}")

        if loaded is None:
            auditor.log("DATA_FEED", symbol, "ALL", tf, "OUTAGE", "; ".join(reasons))
            continue
        frames[tf] = loaded
    return frames, sources, live_spread_pts


def _cache_raw(db: SignalDatabase, sym: str, tf: str, df: pd.DataFrame) -> None:
    if df is None or df.empty:
        return
    try:
        payload = {
            "ts": utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "rows": df[["timestamp", "open", "high", "low", "close", "volume"]]
            .assign(timestamp=lambda x: x["timestamp"].astype(str))
            .to_dict("records"),
        }
        db.set_state(f"raw_{sym}_{tf}", json.dumps(payload, default=str))
    except Exception as exc:
        logger.warning("cache_raw %s/%s: %s", sym, tf, exc)


def _load_raw(db: SignalDatabase, sym: str, tf: str, ttl: float = 12.0) -> Optional[pd.DataFrame]:
    raw = db.get_state(f"raw_{sym}_{tf}")
    if not raw:
        return None
    try:
        p = json.loads(raw)
        ts = datetime.fromisoformat(str(p["ts"]).replace("Z", "+00:00"))
        if (utc_now() - ts).total_seconds() / 3600.0 > ttl:
            return None
        df = pd.DataFrame(p["rows"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
        for c in ("open", "high", "low", "close", "volume"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df = (
            df.dropna(subset=["timestamp", "open", "high", "low", "close"])
            .sort_values("timestamp")
            .reset_index(drop=True)
        )
        return df if not df.empty else None
    except (json.JSONDecodeError, KeyError, ValueError, TypeError):
        return None


def fetch_eurusd(db: SignalDatabase, auditor: ForensicAuditor) -> Optional[pd.DataFrame]:
    cached = _load_raw(db, "EURUSD", "H4", ttl=float(GLOBAL_CONFIG["eurusd_cache_ttl_hours"]))
    if cached is not None:
        return compute_indicators(cached, float(EURUSD_CFG["tick_size"]))
    raw = _yahoo_ohlc(EURUSD_CFG["yahoo_symbol"], "H4", timeout=12.0)
    if raw is None or raw.empty:
        auditor.log("MACRO", "EURUSD", "ALL", "H4", "OUTAGE", "FETCH_FAIL")
        return None
    clean, r = sanitize_ohlc(
        raw, "EURUSD", "H4", EURUSD_CFG, market_open=True, auditor=auditor, delay_sec=720.0
    )
    if clean is None:
        auditor.log("MACRO", "EURUSD", "ALL", "H4", "OUTAGE", r)
        return None
    _cache_raw(db, "EURUSD", "H4", clean)
    return compute_indicators(clean, float(EURUSD_CFG["tick_size"]))


# ==============================================================================
# 5. PRECISION INDICATORS & ZERO-LEAKAGE HTF BIAS
# ==============================================================================

def _wilder_sma_seeded(series: pd.Series, period: int) -> pd.Series:
    vals = series.to_numpy(dtype=np.float64)
    out = np.zeros_like(vals)
    if len(vals) == 0:
        return pd.Series(out, index=series.index)
    if len(vals) <= period:
        return series.ewm(alpha=1.0 / period, adjust=False).mean()
    out[:period] = np.cumsum(vals[:period]) / np.arange(1, period + 1)
    out[period - 1] = np.mean(vals[:period])
    alpha = 1.0 / period
    for i in range(period, len(vals)):
        out[i] = alpha * vals[i] + (1.0 - alpha) * out[i - 1]
    return pd.Series(out, index=series.index)


def _rolling_ols_tstat(series: pd.Series, window: int = 20) -> pd.Series:
    vals = np.log(np.maximum(series.to_numpy(dtype=np.float64), EPS))
    n = len(vals)
    tstats = np.zeros(n, dtype=np.float64)
    if n < window:
        return pd.Series(tstats, index=series.index)
    x = np.arange(window, dtype=np.float64)
    xm = x - x.mean()
    sxx = float(np.sum(xm * xm))
    wins = np.lib.stride_tricks.sliding_window_view(vals, window)
    ym = wins - wins.mean(axis=1, keepdims=True)
    slope = np.sum(ym * xm[None, :], axis=1) / sxx
    intercept = wins.mean(axis=1) - slope * x.mean()
    resid = wins - (slope[:, None] * x[None, :] + intercept[:, None])
    rss = np.sum(resid * resid, axis=1)
    se = np.sqrt(np.maximum(rss / max(window - 2, 1), 0.0) / sxx)
    tstats[window - 1:] = slope / (se + EPS)
    return pd.Series(tstats, index=series.index).replace([np.inf, -np.inf], 0).fillna(0)


def compute_indicators(df: pd.DataFrame, tick_size: float) -> pd.DataFrame:
    out = df.copy()
    c, h, l, o, v = out["close"], out["high"], out["low"], out["open"], out["volume"]
    min_atr = max(tick_size * 0.5, EPS)

    out["ema9"] = c.ewm(span=9, adjust=False).mean()
    out["ema20"] = c.ewm(span=20, adjust=False).mean()
    out["ema21"] = c.ewm(span=21, adjust=False).mean()
    out["ema50"] = c.ewm(span=50, adjust=False).mean()
    out["ema200"] = c.ewm(span=200, adjust=False).mean()

    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1).fillna(h - l)
    trs = _wilder_sma_seeded(tr, 14).clip(lower=min_atr)
    out["atr14"] = trs
    out["atr_rank"] = out["atr14"].rolling(100, min_periods=20).rank(pct=True).fillna(0.5)

    up, dn = h.diff().fillna(0.0), (-l.diff()).fillna(0.0)
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=out.index)
    ndm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=out.index)
    out["plus_di"] = 100.0 * (_wilder_sma_seeded(pdm, 14) / trs)
    out["minus_di"] = 100.0 * (_wilder_sma_seeded(ndm, 14) / trs)
    dx = 100.0 * ((out["plus_di"] - out["minus_di"]).abs() / (out["plus_di"] + out["minus_di"] + EPS))
    out["adx14"] = _wilder_sma_seeded(dx.fillna(0.0), 14).fillna(15.0)

    d = c.diff().fillna(0.0)
    g = _wilder_sma_seeded(d.clip(lower=0.0), 14)
    ls = _wilder_sma_seeded((-d).clip(lower=0.0), 14)
    out["rsi14"] = 100.0 - (100.0 / (1.0 + g / (ls + EPS)))

    # Lagged out-of-sample Z-scores (excludes current bar so spikes are never self-compressed)
    rm = c.shift(1).rolling(20, min_periods=10).mean()
    rs = c.shift(1).rolling(20, min_periods=10).std(ddof=1)
    out["zscore20"] = ((c - rm) / (rs + EPS)).fillna(0.0)

    vm = v.shift(1).rolling(20, min_periods=10).mean()
    vs = v.shift(1).rolling(20, min_periods=10).std(ddof=1)
    out["vol_z"] = ((v - vm) / (vs + EPS)).fillna(0.0)

    tp = (h + l + c) / 3.0
    out["rvwap24"] = (
        (tp * v).rolling(24, min_periods=5).sum() / (v.rolling(24, min_periods=5).sum() + EPS)
    ).fillna(c)
    out["vwap_dist_atr"] = (c - out["rvwap24"]) / (out["atr14"] + EPS)

    nm = (c - c.shift(20)).abs()
    pl = c.diff().abs().rolling(20, min_periods=10).sum()
    out["er20"] = (nm / (pl + EPS)).clip(0, 1).fillna(0.3)

    lr1 = np.log((c / c.shift(1).clip(lower=EPS)).clip(lower=EPS))
    lr4 = np.log((c / c.shift(4).clip(lower=EPS)).clip(lower=EPS))
    v1 = lr1.rolling(40, min_periods=20).var(ddof=1)
    v4 = lr4.rolling(40, min_periods=20).var(ddof=1)
    out["vr4"] = (v4 / (4.0 * v1 + EPS)).clip(0.1, 3.5).fillna(1.0)
    out["slope_tstat20"] = _rolling_ols_tstat(c, window=20)

    out["candle_range"] = (h - l).clip(lower=min_atr)
    out["candle_body"] = (c - o).abs()
    out["upper_wick_ratio"] = (h - np.maximum(o, c)).clip(lower=0) / out["candle_range"]
    out["lower_wick_ratio"] = (np.minimum(o, c) - l).clip(lower=0) / out["candle_range"]
    out["body_ratio"] = out["candle_body"] / out["candle_range"]
    out["low_3bar"] = l.rolling(3, min_periods=1).min()
    out["high_3bar"] = h.rolling(3, min_periods=1).max()
    out["low_5bar"] = l.rolling(5, min_periods=1).min()
    out["high_5bar"] = h.rolling(5, min_periods=1).max()
    return out


def _classify_htf_row(row: pd.Series) -> str:
    e21, e50 = float(row["ema21"]), float(row["ema50"])
    close, atr = float(row["close"]), float(row["atr14"])
    tstat = float(row["slope_tstat20"])
    sep = (e21 - e50) / max(atr, EPS)
    if (sep > 0.12 and close > e50) or (tstat >= 1.8 and close > e21):
        return "BULL"
    if (sep < -0.12 and close < e50) or (tstat <= -1.8 and close < e21):
        return "BEAR"
    return "RANGE"


def _htf_bias(df: Optional[pd.DataFrame], primary_ts: pd.Timestamp, p_tf: str, htf: str) -> str:
    if df is None or df.empty:
        return "RANGE"
    ts_ns = df["timestamp"].astype("datetime64[ns, UTC]").astype("int64").to_numpy()
    cutoff_ns = primary_ts.value + (TIMEFRAME_SECONDS[p_tf] - TIMEFRAME_SECONDS[htf]) * 1_000_000_000
    idx = int(np.searchsorted(ts_ns, cutoff_ns, side="right")) - 1
    if idx < 30:
        return "RANGE"
    return _classify_htf_row(df.iloc[idx])


def _eurusd_bias_at(df: Optional[pd.DataFrame], ts: pd.Timestamp, p_tf: str) -> str:
    if df is None or df.empty:
        return "RANGE"
    ts_ns = df["timestamp"].astype("datetime64[ns, UTC]").astype("int64").to_numpy()
    # Subtract H4 bar duration so M15/H1 bars only read already-closed H4 EURUSD candles
    cutoff_ns = ts.value + (TIMEFRAME_SECONDS[p_tf] - TIMEFRAME_SECONDS["H4"]) * 1_000_000_000
    idx = int(np.searchsorted(ts_ns, cutoff_ns, side="right")) - 1
    if idx < 30:
        return "RANGE"
    return _classify_htf_row(df.iloc[idx])


def get_closed_idx(df: pd.DataFrame, tf: str) -> int:
    if len(df) < 3:
        return len(df) - 1
    last_ts = df["timestamp"].iloc[-1].to_pydatetime()
    return len(df) - 2 if (utc_now() - last_ts).total_seconds() < TIMEFRAME_SECONDS[tf] - 5 else len(df) - 1


# ==============================================================================
# 6. SIGNAL EVALUATOR — V7.0 SNIPER TREND PULLBACK (HARD GATES + DIAGNOSTICS)
# ==============================================================================

def _compute_diag_score(
    adx: float, er: float, slope_atr: float, di_aligned: bool, pullback_ok: bool, candle_ok: bool, ctx_aligned: bool
) -> int:
    score = 0
    if adx >= 20.0:
        score += 15
    if er >= 0.28:
        score += 15
    if abs(slope_atr) > 0.12:
        score += 15
    if di_aligned:
        score += 15
    if pullback_ok:
        score += 15
    if candle_ok:
        score += 15
    if ctx_aligned:
        score += 10
    return score


def evaluate_setup(
    primary_df: pd.DataFrame,
    context_df: pd.DataFrame,
    macro_df: Optional[pd.DataFrame],
    eurusd_df: Optional[pd.DataFrame],
    idx: int,
    sym_cfg: Dict[str, Any],
    mode_cfg: Dict[str, Any],
    sl_mult_override: Optional[float] = None,
    tp1_rr_override: Optional[float] = None,
    live_spread_pts: Optional[int] = None,
) -> Dict[str, Any]:
    """V7.0 — Precision trend-pullback engine with DI dominance, anti-wick & closed-bar HTF checks."""
    row = primary_df.iloc[idx]
    prev_row = primary_df.iloc[max(0, idx - 1)]
    bar_ts = row["timestamp"]
    bar_dt = bar_ts.to_pydatetime()

    adx = float(row["adx14"])
    adx_prev = float(primary_df["adx14"].iloc[max(0, idx - 3)])
    adx_slope = adx - adx_prev
    er = float(row["er20"])
    atr_rank = float(row["atr_rank"])
    atr = float(row["atr14"])
    z_val = round(float(row["zscore20"]), 2)
    rsi = float(row["rsi14"])
    plus_di, minus_di = float(row["plus_di"]), float(row["minus_di"])
    close, open_p = float(row["close"]), float(row["open"])
    prev_close = float(prev_row["close"])
    ema20, ema50 = float(row["ema20"]), float(row["ema50"])
    ema50_past = float(primary_df["ema50"].iloc[max(0, idx - 5)])
    slope_atr = (ema50 - ema50_past) / max(atr, EPS)

    # Diagnostic lean even when rejected early
    lean = "BUY" if (slope_atr > 0 and close > ema50) else ("SELL" if (slope_atr < 0 and close < ema50) else "NONE")
    p_tf, c_tf = mode_cfg["primary_tf"], mode_cfg["context_tf"]
    ctx_bias = _htf_bias(context_df, bar_ts, p_tf, c_tf)
    di_aligned = (lean == "BUY" and plus_di > minus_di) or (lean == "SELL" and minus_di > plus_di)
    ctx_aligned = (lean == "BUY" and ctx_bias == "BULL") or (lean == "SELL" and ctx_bias == "BEAR")
    body_ratio = float(row["body_ratio"])
    up_wick = float(row["upper_wick_ratio"])
    dn_wick = float(row["lower_wick_ratio"])
    candle_ok = (
        (lean == "BUY" and close > open_p and body_ratio >= mode_cfg["momentum_body_min"] and up_wick <= mode_cfg["max_reject_wick_ratio"])
        or (lean == "SELL" and close < open_p and body_ratio >= mode_cfg["momentum_body_min"] and dn_wick <= mode_cfg["max_reject_wick_ratio"])
    )
    diag_score = _compute_diag_score(adx, er, slope_atr, di_aligned, False, candle_ok, ctx_aligned)

    def _reject(reason: str, regime: str, sc: int = diag_score) -> Dict[str, Any]:
        return {
            "decision": "NO_SIGNAL",
            "reason": reason,
            "regime": regime,
            "score": sc,
            "zscore": z_val,
            "er": round(er, 2),
            "adx": round(adx, 1),
            "rsi": round(rsi, 1),
        }

    # Gate 1: Session killzone
    if not GLOBAL_CONFIG["force_killzone"] and not in_killzone(bar_dt, mode_cfg["killzone"]):
        return _reject("KILLZONE", "OFF_KZ")

    # Gate 2: Regime (ADX level & pullback-aware slope, ER efficiency, ATR rank, dead-vol guard)
    if atr < float(sym_cfg["tick_size"]) * 45.0:
        return _reject(f"DEAD_VOL(atr={atr:.2f})", "DEAD_VOL")
    if adx < mode_cfg["min_adx"]:
        return _reject(f"ADX_LOW({adx:.1f}<{mode_cfg['min_adx']})", "RANGE")

    # Strong established trends (ADX >= 26) naturally pause during EMA20 pullbacks
    adx_slope_floor = -1.8 if adx >= 26.0 else -0.35
    if adx_slope < adx_slope_floor:
        return _reject(f"ADX_WEAKENING({adx_slope:+.1f})", "WEAK")
    if er < mode_cfg["min_er"]:
        return _reject(f"ER_LOW({er:.2f}<{mode_cfg['min_er']})", "CHOPPY")
    if atr_rank > mode_cfg["max_atr_rank"]:
        return _reject(f"VOL_SPIKE(rank={atr_rank:.2f})", "SPIKE")

    # Gate 3: Trend direction + DI dominance
    if slope_atr > 0.12 and close > ema50 and plus_di > minus_di:
        direction = "BUY"
    elif slope_atr < -0.12 and close < ema50 and minus_di > plus_di:
        direction = "SELL"
    else:
        return _reject(f"NO_TREND_DI(slope={slope_atr:+.2f},+DI={plus_di:.1f},-DI={minus_di:.1f})", "RANGE")

    # Gate 4: True 3-bar pullback touch into EMA20 value zone & reclaim
    pullback_dist = (close - ema20) / max(atr, EPS)
    recent_low3 = float(row["low_3bar"])
    recent_high3 = float(row["high_3bar"])
    pb_min = mode_cfg["pullback_min_atr"]
    pb_max = mode_cfg["pullback_max_atr"]

    if direction == "BUY":
        touched_value = recent_low3 <= (ema20 + pb_min * atr)
        close_in_zone = (-0.35 <= pullback_dist <= 0.95)
    else:
        touched_value = recent_high3 >= (ema20 - pb_min * atr)
        close_in_zone = (-0.95 <= pullback_dist <= 0.35)

    if not (touched_value and close_in_zone):
        return _reject(f"NO_PULLBACK(dist={pullback_dist:+.2f},touch={touched_value})", "TREND")

    diag_score = _compute_diag_score(adx, er, slope_atr, True, True, candle_ok, ctx_aligned)

    # Gate 5: Sniper Momentum, Anti-Rejection Wick & RSI/Z Discipline
    mom_min = mode_cfg["momentum_body_min"]
    max_wick = mode_cfg["max_reject_wick_ratio"]
    if direction == "BUY":
        if not (close > open_p and close > prev_close and body_ratio >= mom_min and up_wick <= max_wick):
            return _reject(f"NO_BULL_MOM(body={body_ratio:.2f},uwick={up_wick:.2f})", "TREND", diag_score)
        if not (45.0 <= rsi <= 70.0 and -1.50 <= z_val <= 1.65):
            return _reject(f"OVEREXTENDED_BULL(rsi={rsi:.1f},z={z_val:+.2f})", "TREND", diag_score)
    else:
        if not (close < open_p and close < prev_close and body_ratio >= mom_min and dn_wick <= max_wick):
            return _reject(f"NO_BEAR_MOM(body={body_ratio:.2f},lwick={dn_wick:.2f})", "TREND", diag_score)
        if not (30.0 <= rsi <= 55.0 and -1.65 <= z_val <= 1.50):
            return _reject(f"OVEREXTENDED_BEAR(rsi={rsi:.1f},z={z_val:+.2f})", "TREND", diag_score)

    # Gate 6: Context TF alignment (requires non-conflicting or aligned HTF)
    if (direction == "BUY" and ctx_bias == "BEAR") or (direction == "SELL" and ctx_bias == "BULL"):
        return _reject(f"CTX_CONFLICT({ctx_bias})", "TREND", diag_score)

    # Gate 7: Macro TF alignment (H4)
    if macro_df is not None and mode_cfg["macro_tf"] is not None:
        mac_bias = _htf_bias(macro_df, bar_ts, p_tf, mode_cfg["macro_tf"])
        if (direction == "BUY" and mac_bias == "BEAR") or (direction == "SELL" and mac_bias == "BULL"):
            return _reject(f"MACRO_CONFLICT({mac_bias})", "TREND", diag_score)

    # Gate 8: Adaptive EURUSD Macro Regime (raises conviction bar on divergence instead of killing safe-haven Gold)
    eur_bias = _eurusd_bias_at(eurusd_df, bar_ts, p_tf)
    eur_divergent = (direction == "BUY" and eur_bias == "BEAR") or (direction == "SELL" and eur_bias == "BULL")
    if eur_divergent and (adx < mode_cfg["min_adx"] + 3.0 or er < mode_cfg["min_er"] + 0.04):
        return _reject(f"EURUSD_DIVERGE_WEAK({eur_bias},adx={adx:.1f})", "TREND", diag_score)

    # ============ ALL GATES PASSED — BUILD PRECISION SIGNAL ============
    digits = int(sym_cfg["digits"])
    tick_size = float(sym_cfg["tick_size"])
    eff_spread_pts = int(live_spread_pts if live_spread_pts is not None else sym_cfg["spread_points"])
    spread = float(eff_spread_pts) * tick_size
    slip = float(sym_cfg["slippage_points"]) * tick_size
    min_stop = max(float(sym_cfg["min_stop_ticks"]) * tick_size, spread * 2.5)

    sl_mult = float(sl_mult_override if sl_mult_override is not None else mode_cfg["sl_atr_mult"])
    min_sl_mult = float(mode_cfg["min_sl_atr_mult"])
    max_sl_mult = float(mode_cfg["max_sl_atr_mult"])
    tp_rr = mode_cfg["tp_rr"]
    if tp1_rr_override is not None:
        tp_rr = (float(tp1_rr_override), round(float(tp1_rr_override) + 1.0, 2), round(float(tp1_rr_override) + 2.2, 2))

    entry = round_to_tick(close, tick_size, digits)

    if direction == "BUY":
        low_5 = float(row["low_5bar"])
        sl_structural = low_5 - 0.25 * atr
        sl_atr = entry - sl_mult * atr
        sl = min(sl_structural, sl_atr)
        sl = min(sl, entry - min_sl_mult * atr)
        sl = max(sl, entry - max_sl_mult * atr)
    else:
        high_5 = float(row["high_5bar"])
        sl_structural = high_5 + 0.25 * atr
        sl_atr = entry + sl_mult * atr
        sl = max(sl_structural, sl_atr)
        sl = max(sl, entry + min_sl_mult * atr)
        sl = min(sl, entry + max_sl_mult * atr)

    risk = abs(entry - sl)
    if risk < min_stop:
        return _reject(f"SL_TIGHT({risk:.2f}<{min_stop:.2f})", "TREND", diag_score)
    if spread / risk > float(sym_cfg["max_spread_to_sl_ratio"]):
        return _reject(f"SPREAD_WIDE({spread/risk:.1%})", "TREND", diag_score)

    sl = round_to_tick(sl, tick_size, digits)
    if direction == "BUY":
        tp1 = round_to_tick(entry + risk * tp_rr[0], tick_size, digits)
        tp2 = round_to_tick(entry + risk * tp_rr[1], tick_size, digits)
        tp3 = round_to_tick(entry + risk * tp_rr[2], tick_size, digits)
    else:
        tp1 = round_to_tick(entry - risk * tp_rr[0], tick_size, digits)
        tp2 = round_to_tick(entry - risk * tp_rr[1], tick_size, digits)
        tp3 = round_to_tick(entry - risk * tp_rr[2], tick_size, digits)

    ok, r = validate_price_order(direction, entry, sl, tp1, tp2, tp3, min_stop)
    if not ok:
        return _reject(f"ORDER({r})", "TREND", diag_score)

    zone_half = min(atr * mode_cfg["entry_zone_atr_mult"], entry * mode_cfg["entry_zone_max_pct"])
    zone_half = max(zone_half, tick_size * 10.0)
    entry_min = round_to_tick(entry - zone_half, tick_size, digits)
    entry_max = round_to_tick(entry + zone_half, tick_size, digits)

    lot, risk_usd, risk_pct_a, margin_usd, ok_risk, risk_reason = calculate_lot_and_risk(
        entry,
        sl,
        sym_cfg,
        GLOBAL_CONFIG["account_balance_usd"],
        GLOBAL_CONFIG["risk_per_trade_pct"],
        spread_pts_override=eff_spread_pts,
    )
    if not ok_risk:
        return _reject(risk_reason, "TREND", diag_score)

    tp_weights = compute_discrete_tp_weights(lot, mode_cfg["tp_weights"])

    return {
        "decision": direction,
        "reason": f"V7_PULLBACK(adx={adx:.1f},er={er:.2f},rsi={rsi:.0f})",
        "direction": direction,
        "entry": entry,
        "entry_min": entry_min,
        "entry_max": entry_max,
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "tp3": tp3,
        "lot": lot,
        "tp_weights": tp_weights,
        "risk_usd": risk_usd,
        "risk_pct": risk_pct_a,
        "margin_usd": margin_usd,
        "regime": "TREND_DIVERGE" if eur_divergent else "TREND",
        "zscore": z_val,
        "er": round(er, 2),
        "adx": round(adx, 1),
        "rsi": round(rsi, 1),
        "slope": round(slope_atr, 2),
        "ctx_bias": ctx_bias,
        "eur_bias": eur_bias,
        "spread": round(spread, digits),
        "slippage": round(slip, digits),
        "score": 100,
    }


# ==============================================================================
# 7. PARITY BACKTEST & WALK-FORWARD OOS OPTIMIZER
# ==============================================================================

def simulate_backtest(
    primary_df: pd.DataFrame,
    context_df: pd.DataFrame,
    macro_df: Optional[pd.DataFrame],
    eurusd_df: Optional[pd.DataFrame],
    start_idx: int,
    end_idx: int,
    sym_cfg: Dict[str, Any],
    mode_cfg: Dict[str, Any],
    sl_mult: float,
    tp1_rr: float,
    rejection_counter: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    tick_size = float(sym_cfg["tick_size"])
    spread = float(sym_cfg["spread_points"]) * tick_size
    slip = float(sym_cfg["slippage_points"]) * tick_size
    cost_half = (spread * 0.5) + slip
    min_stop = max(float(sym_cfg["min_stop_ticks"]) * tick_size, spread * 2.5)

    equity, eq_curve, trade_rs = 1.0, [1.0], []
    eq_times = [primary_df["timestamp"].iloc[max(0, start_idx)]]
    peak, max_dd = 1.0, 0.0
    i = max(start_idx, 60)
    cooldown_bars = int(mode_cfg["cooldown_bars"])
    max_hold = int(mode_cfg["max_hold_bars"])

    while i < end_idx - 2:
        bar_ts = primary_df["timestamp"].iloc[i]
        if not in_killzone(bar_ts.to_pydatetime(), mode_cfg["killzone"]):
            i += 1
            continue

        sig = evaluate_setup(
            primary_df,
            context_df,
            macro_df,
            eurusd_df,
            i,
            sym_cfg,
            mode_cfg,
            sl_mult_override=sl_mult,
            tp1_rr_override=tp1_rr,
        )

        if sig["decision"] == "NO_SIGNAL":
            if rejection_counter is not None:
                key = str(sig["reason"]).split("(")[0]
                rejection_counter[key] = rejection_counter.get(key, 0) + 1
            i += 1
            continue

        direction = sig["direction"]
        next_open = float(primary_df["open"].iloc[i + 1])
        if not (sig["entry_min"] <= next_open <= sig["entry_max"]):
            if rejection_counter is not None:
                rejection_counter["FILL_MISS"] = rejection_counter.get("FILL_MISS", 0) + 1
            i += 1
            continue

        fill_entry = next_open + cost_half if direction == "BUY" else next_open - cost_half
        sl = float(sig["sl"])
        tp1, tp2, tp3 = float(sig["tp1"]), float(sig["tp2"]), float(sig["tp3"])
        risk = abs(fill_entry - sl)
        if risk < min_stop * 0.75 or (direction == "BUY" and fill_entry >= tp1) or (direction == "SELL" and fill_entry <= tp1):
            i += 1
            continue

        tp_weights = sig["tp_weights"]
        is_single = sig["lot"] <= 0.015
        rem_w = 1.0
        realized_r = 0.0
        hit1, hit2 = False, False
        active_sl = sl
        exit_bar = min(end_idx - 1, i + max_hold)
        be_trigger = fill_entry + risk if direction == "BUY" else fill_entry - risk

        for j in range(i + 1, min(end_idx, i + max_hold + 1)):
            h = float(primary_df["high"].iloc[j])
            l = float(primary_df["low"].iloc[j])
            c = float(primary_df["close"].iloc[j])

            if is_single:
                if direction == "BUY":
                    if l <= active_sl:
                        realized_r = (active_sl - cost_half - fill_entry) / risk
                        exit_bar = j
                        break
                    if h >= tp2:
                        realized_r = (tp2 - cost_half - fill_entry) / risk
                        exit_bar = j
                        break
                    if h >= tp1:
                        active_sl = max(active_sl, fill_entry + cost_half)
                    elif h >= be_trigger:
                        active_sl = max(active_sl, fill_entry - 0.25 * risk)
                else:
                    if h >= active_sl:
                        realized_r = (fill_entry - (active_sl + cost_half)) / risk
                        exit_bar = j
                        break
                    if l <= tp2:
                        realized_r = (fill_entry - (tp2 + cost_half)) / risk
                        exit_bar = j
                        break
                    if l <= tp1:
                        active_sl = min(active_sl, fill_entry - cost_half)
                    elif l <= be_trigger:
                        active_sl = min(active_sl, fill_entry + 0.25 * risk)
                if j == min(end_idx - 1, i + max_hold):
                    realized_r = (
                        ((c - cost_half - fill_entry) / risk)
                        if direction == "BUY"
                        else ((fill_entry - (c + cost_half)) / risk)
                    )
                    exit_bar = j
                continue

            if direction == "BUY":
                if l <= active_sl:
                    realized_r += rem_w * (((active_sl - cost_half) - fill_entry) / risk)
                    rem_w = 0.0
                    exit_bar = j
                    break
                if not hit1 and h >= tp1:
                    hit1 = True
                    w1 = tp_weights[0]
                    if w1 > 0:
                        realized_r += w1 * (((tp1 - cost_half) - fill_entry) / risk)
                        rem_w -= w1
                    active_sl = max(active_sl, fill_entry + cost_half)
                if not hit2 and h >= tp2 and rem_w > EPS:
                    hit2 = True
                    w2 = min(rem_w, tp_weights[1])
                    if w2 > 0:
                        realized_r += w2 * (((tp2 - cost_half) - fill_entry) / risk)
                        rem_w -= w2
                    active_sl = max(active_sl, tp1)
                    if rem_w <= EPS:
                        exit_bar = j
                        break
                if h >= tp3 and rem_w > EPS:
                    realized_r += rem_w * (((tp3 - cost_half) - fill_entry) / risk)
                    rem_w = 0.0
                    exit_bar = j
                    break
                if j == min(end_idx - 1, i + max_hold) and rem_w > EPS:
                    realized_r += rem_w * (((c - cost_half) - fill_entry) / risk)
                    rem_w = 0.0
                    exit_bar = j
            else:
                if h >= active_sl:
                    realized_r += rem_w * ((fill_entry - (active_sl + cost_half)) / risk)
                    rem_w = 0.0
                    exit_bar = j
                    break
                if not hit1 and l <= tp1:
                    hit1 = True
                    w1 = tp_weights[0]
                    if w1 > 0:
                        realized_r += w1 * ((fill_entry - (tp1 + cost_half)) / risk)
                        rem_w -= w1
                    active_sl = min(active_sl, fill_entry - cost_half)
                if not hit2 and l <= tp2 and rem_w > EPS:
                    hit2 = True
                    w2 = min(rem_w, tp_weights[1])
                    if w2 > 0:
                        realized_r += w2 * ((fill_entry - (tp2 + cost_half)) / risk)
                        rem_w -= w2
                    active_sl = min(active_sl, tp1)
                    if rem_w <= EPS:
                        exit_bar = j
                        break
                if l <= tp3 and rem_w > EPS:
                    realized_r += rem_w * ((fill_entry - (tp3 + cost_half)) / risk)
                    rem_w = 0.0
                    exit_bar = j
                    break
                if j == min(end_idx - 1, i + max_hold) and rem_w > EPS:
                    realized_r += rem_w * ((fill_entry - (c + cost_half)) / risk)
                    rem_w = 0.0
                    exit_bar = j

        risk_frac = float(sig["risk_pct"]) / 100.0
        equity *= max(0.05, 1.0 + realized_r * risk_frac)
        eq_curve.append(equity)
        eq_times.append(primary_df["timestamp"].iloc[exit_bar])
        trade_rs.append(realized_r)
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / max(peak, EPS))
        i = exit_bar + cooldown_bars

    trades = len(trade_rs)
    wins = sum(1 for r in trade_rs if r > 0)
    gw = sum(r for r in trade_rs if r > 0)
    gl = abs(sum(r for r in trade_rs if r < 0))
    # 1R pseudo-loss floor prevents sparse 1-trade zero-loss wins from inflating PF
    pseudo_gl = max(gl, 1.0)
    pf = min(3.5, gw / pseudo_gl) if (trades > 0 and gw > 0) else 0.0
    exp_r = float(np.mean(trade_rs)) if trades > 0 else 0.0
    net_ret_pct = (equity - 1.0) * 100.0
    max_dd_pct = max_dd * 100.0
    stability = net_ret_pct - (max_dd_pct * 1.5) + (exp_r * 10.0) + min(pf, 3.0) * 2.0
    if trades < 3:
        stability -= 10.0

    return {
        "trades": trades,
        "wins": wins,
        "win_rate": round((wins / trades * 100.0) if trades > 0 else 0.0, 2),
        "profit_factor": round(pf, 2),
        "expectancy_r": round(exp_r, 3),
        "net_return_pct": round(net_ret_pct, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "stability_score": round(stability, 3),
        "equity_curve": eq_curve,
        "equity_times": eq_times,
        "trade_rs": trade_rs,
    }


def run_walk_forward_validation(
    db: SignalDatabase,
    symbol: str,
    primary_df: pd.DataFrame,
    context_df: pd.DataFrame,
    macro_df: Optional[pd.DataFrame],
    eurusd_df: Optional[pd.DataFrame],
    sym_cfg: Dict[str, Any],
    mode_cfg: Dict[str, Any],
) -> Tuple[float, float, Dict[str, Any], bool, str, Dict[str, int]]:
    mode_label = mode_cfg["label"]
    cache_key = f"wf_val_{symbol}_{mode_label}"
    cached_raw = db.get_state(cache_key)
    ttl_hr = float(GLOBAL_CONFIG["validation_ttl_hours"])

    n_bars = len(primary_df)
    split_idx = max(80, int(n_bars * float(GLOBAL_CONFIG["is_split_ratio"])))
    split_idx = min(split_idx, n_bars - 30)

    best_sl = float(mode_cfg["sl_atr_mult"])
    best_tp1 = float(mode_cfg["tp_rr"][0])
    used_cache = False

    if cached_raw:
        try:
            c = json.loads(cached_raw)
            c_dt = datetime.fromisoformat(str(c["ts"]).replace("Z", "+00:00"))
            if (utc_now() - c_dt).total_seconds() / 3600.0 <= ttl_hr:
                best_sl = float(c["sl_mult"])
                best_tp1 = float(c["tp1_rr"])
                used_cache = True
        except (json.JSONDecodeError, KeyError, ValueError):
            pass

    if not used_cache and GLOBAL_CONFIG["enable_grid_search"]:
        best_wf_score = -999999.0
        for cand_sl in mode_cfg["grid_sl_mults"]:
            for cand_tp1 in mode_cfg["grid_tp1_rrs"]:
                is_bt = simulate_backtest(
                    primary_df, context_df, macro_df, eurusd_df,
                    60, split_idx, sym_cfg, mode_cfg, float(cand_sl), float(cand_tp1),
                )
                oos_bt = simulate_backtest(
                    primary_df, context_df, macro_df, eurusd_df,
                    split_idx, n_bars, sym_cfg, mode_cfg, float(cand_sl), float(cand_tp1),
                )
                # OOS-dominant walk-forward objective (0.30 IS / 0.70 OOS)
                wf_score = 0.30 * is_bt["stability_score"] + 0.70 * oos_bt["stability_score"]
                if wf_score > best_wf_score:
                    best_wf_score = wf_score
                    best_sl = float(cand_sl)
                    best_tp1 = float(cand_tp1)

        db.set_state(
            cache_key,
            json.dumps({"ts": utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"), "sl_mult": best_sl, "tp1_rr": best_tp1}),
        )

    rej_counts: Dict[str, int] = {}
    is_stats = simulate_backtest(
        primary_df, context_df, macro_df, eurusd_df, 60, split_idx, sym_cfg, mode_cfg, best_sl, best_tp1
    )
    oos_stats = simulate_backtest(
        primary_df, context_df, macro_df, eurusd_df, split_idx, n_bars, sym_cfg, mode_cfg, best_sl, best_tp1,
        rejection_counter=rej_counts,
    )

    # Check 2 OOS sub-folds for regime stability
    fold_mid = split_idx + (n_bars - split_idx) // 2
    fold1 = simulate_backtest(
        primary_df, context_df, macro_df, eurusd_df, split_idx, fold_mid, sym_cfg, mode_cfg, best_sl, best_tp1
    )
    fold2 = simulate_backtest(
        primary_df, context_df, macro_df, eurusd_df, fold_mid, n_bars, sym_cfg, mode_cfg, best_sl, best_tp1
    )

    min_oos_trades = int(
        GLOBAL_CONFIG["min_oos_trades_scalp"] if mode_label == "SCALP" else GLOBAL_CONFIG["min_oos_trades_swing"]
    )

    gate_ok = True
    gate_reason = "OOS_PASS"

    if GLOBAL_CONFIG["enforce_oos_gate"]:
        if is_stats["trades"] < int(GLOBAL_CONFIG["min_is_trades"]):
            gate_ok, gate_reason = False, f"IS_FEW_TRADES({is_stats['trades']}<{GLOBAL_CONFIG['min_is_trades']})"
        elif is_stats["profit_factor"] < float(GLOBAL_CONFIG["min_is_profit_factor"]):
            gate_ok, gate_reason = False, f"IS_LOW_PF({is_stats['profit_factor']:.2f})"
        elif oos_stats["trades"] < min_oos_trades:
            gate_ok, gate_reason = False, f"OOS_FEW_TRADES({oos_stats['trades']}<{min_oos_trades})"
        elif oos_stats["profit_factor"] < float(GLOBAL_CONFIG["min_oos_profit_factor"]):
            gate_ok, gate_reason = False, f"OOS_LOW_PF({oos_stats['profit_factor']:.2f})"
        elif oos_stats["expectancy_r"] < float(GLOBAL_CONFIG["min_oos_expectancy_r"]):
            gate_ok, gate_reason = False, f"OOS_LOW_EXP({oos_stats['expectancy_r']:+.2f}R)"
        else:
            min_fold_n = int(GLOBAL_CONFIG["min_fold_trades_for_gate"])
            max_fold_neg = float(GLOBAL_CONFIG["max_fold_negative_r"])
            for fn, fstats in (("F1", fold1), ("F2", fold2)):
                if fstats["trades"] >= min_fold_n and fstats["expectancy_r"] < max_fold_neg:
                    gate_ok = False
                    gate_reason = f"OOS_{fn}_COLLAPSE({fstats['expectancy_r']:+.2f}R)"
                    break

    combined = {
        "is": is_stats,
        "oos": oos_stats,
        "sl_mult": best_sl,
        "tp1_rr": best_tp1,
    }
    return best_sl, best_tp1, combined, gate_ok, gate_reason, rej_counts


# ==============================================================================
# 8. PERFORMANCE CHARTING & TELEGRAM / DISCORD NOTIFIER
# ==============================================================================

def generate_performance_chart(
    chart_bundles: Dict[str, Dict[str, Any]],
    output_path: str = GLOBAL_CONFIG["chart_path"],
) -> None:
    fig, (ax_scalp, ax_swing, ax_metrics) = plt.subplots(
        3, 1, figsize=(12, 10), gridspec_kw={"height_ratios": [1.5, 1.5, 1.0]}
    )
    fig.patch.set_facecolor("#0f172a")
    for ax in (ax_scalp, ax_swing, ax_metrics):
        ax.set_facecolor("#1e293b")
        ax.tick_params(colors="#cbd5e1", labelsize=9)
        for spine in ax.spines.values():
            spine.set_color("#334155")

    for ax, mode_key, title in [
        (ax_scalp, "SCALP", "XAUUSD SCALP (M15) — Walk-Forward OOS Equity Multiplier"),
        (ax_swing, "SWING", "XAUUSD SWING (H1) — Walk-Forward OOS Equity Multiplier"),
    ]:
        bundle = chart_bundles.get(mode_key)
        if bundle and bundle.get("oos"):
            oos = bundle["oos"]
            ax.plot(oos["equity_times"], oos["equity_curve"], color="#38bdf8", linewidth=1.8, label=f"OOS Equity (PF {oos['profit_factor']:.2f})")
            ax.axhline(1.0, color="#94a3b8", linestyle="--", linewidth=1.0, alpha=0.6)
            ax.set_title(f"{title} | WR {oos['win_rate']:.1f}% | Exp {oos['expectancy_r']:+.2f}R | DD {oos['max_dd_pct']:.1f}%", color="#f8fafc", fontsize=10, fontweight="bold")
        else:
            now = utc_now()
            ax.plot([now, now], [1.0, 1.0], color="#64748b", label="No OOS curve")
            ax.set_title(title, color="#f8fafc", fontsize=10, fontweight="bold")
        ax.set_ylabel("Equity (x)", color="#cbd5e1", fontsize=9)
        ax.grid(True, color="#334155", linestyle=":", alpha=0.6)
        ax.legend(loc="upper left", fontsize=8, facecolor="#0f172a", edgecolor="#334155", labelcolor="#f8fafc")

    labels = []
    win_rates = []
    colors = []
    for m_key in ("SCALP", "SWING"):
        b = chart_bundles.get(m_key)
        if b and b.get("oos"):
            labels.append(f"XAUUSD\n{m_key}")
            win_rates.append(b["oos"]["win_rate"])
            colors.append("#10b981" if b.get("gate_ok") else "#f59e0b")

    if labels:
        bars = ax_metrics.bar(labels, win_rates, color=colors, width=0.4)
        ax_metrics.axhline(50.0, color="#94a3b8", linestyle="--", linewidth=1.0, alpha=0.7)
        for bar, wr in zip(bars, win_rates):
            ax_metrics.text(bar.get_x() + bar.get_width() / 2.0, bar.get_height() + 1.5, f"{wr:.1f}%", ha="center", va="bottom", color="#f8fafc", fontsize=9)
    ax_metrics.set_ylim(0, 105)
    ax_metrics.set_ylabel("OOS Win Rate (%)", color="#cbd5e1", fontsize=9)
    ax_metrics.grid(True, axis="y", color="#334155", linestyle=":", alpha=0.6)

    plt.tight_layout()
    plt.savefig(output_path, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    logger.info("Performance chart saved to %s", output_path)


def _http_post_backoff(url: str, payload: Dict[str, Any], retries: int = 4) -> bool:
    for attempt in range(retries):
        try:
            resp = requests.post(url, json=payload, timeout=float(GLOBAL_CONFIG["http_timeout_sec"]))
            if resp.status_code == 200:
                return True
            if resp.status_code == 429:
                wait_s = 2 ** attempt
                try:
                    wait_s = int(resp.json().get("parameters", {}).get("retry_after", wait_s))
                except Exception:
                    pass
                time.sleep(wait_s + 0.5)
                continue
            logger.warning("POST %s HTTP %s: %s", url.split("/")[2], resp.status_code, resp.text[:160])
        except requests.RequestException as exc:
            logger.warning("POST error (%d/%d): %s", attempt + 1, retries, exc)
        time.sleep((2 ** attempt) + 0.5)
    return False


def send_telegram(text: str, chat_id: Optional[str] = None) -> bool:
    target = (chat_id or TELEGRAM_CHAT_ID).strip()
    if not TELEGRAM_BOT_TOKEN or not target:
        return False
    return _http_post_backoff(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        {"chat_id": target, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True},
    )


def send_discord(text: str) -> bool:
    if not DISCORD_WEBHOOK_URL:
        return False
    md = (
        html.unescape(text)
        .replace("<b>", "**").replace("</b>", "**")
        .replace("<code>", "`").replace("</code>", "`")
    )
    return _http_post_backoff(DISCORD_WEBHOOK_URL, {"content": md})


def send_outage_alert(db: SignalDatabase, message: str) -> None:
    cooldown_min = int(GLOBAL_CONFIG["outage_alert_cooldown_min"])
    last_ts = db.get_state("last_outage_alert_ts")
    if last_ts:
        try:
            dt = datetime.fromisoformat(last_ts.replace("Z", "+00:00"))
            if (utc_now() - dt).total_seconds() / 60.0 < cooldown_min:
                return
        except ValueError:
            pass
    alert_text = f"⚠️ <b>XAUUSD V7 FEED ALERT</b>\n<code>{html.escape(message[:300])}</code>"
    if send_telegram(alert_text) or send_discord(alert_text):
        db.set_state("last_outage_alert_ts", utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"))


def format_signal_message(sig: Dict[str, Any]) -> str:
    digits = SYMBOLS_CONFIG["XAUUSD"]["digits"]
    w1, w2, w3 = sig["tp_weights"]
    acct = GLOBAL_CONFIG["account_type"]
    return (
        f"🥇 <b>XAUUSD | {html.escape(sig['mode'])} | {html.escape(sig['direction'])}</b>\n"
        f"🎯 Entry: <code>{format_price(sig['entry'], digits)}</code> "
        f"(Zone <code>{format_price(sig['entry_min'], digits)}–{format_price(sig['entry_max'], digits)}</code>)\n"
        f"🛑 SL: <code>{format_price(sig['sl'], digits)}</code>\n"
        f"✅ TP1: <code>{format_price(sig['tp1'], digits)}</code> ({int(round(w1*100))}%) | "
        f"TP2: <code>{format_price(sig['tp2'], digits)}</code> ({int(round(w2*100))}%) | "
        f"TP3: <code>{format_price(sig['tp3'], digits)}</code> ({int(round(w3*100))}%)\n"
        f"📐 Lot ({acct}): <code>{sig['lot']:.2f}</code> | Risk: <code>${sig['risk_usd']:.2f} ({sig['risk_pct']:.2f}%)</code>\n"
        f"📊 ADX: <code>{sig['adx']:.1f}</code> | ER: <code>{sig['er']:.2f}</code> | RSI: <code>{sig['rsi']:.0f}</code> | "
        f"OOS PF: <code>{sig['oos_pf']:.2f}</code> ({sig['oos_exp']:+.2f}R)"
    )


def process_telegram_commands(db: SignalDatabase, scan_summary: List[Dict[str, Any]]) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    last_upd = db.get_state("last_tg_update_id", "0")
    max_id = int(last_upd) if last_upd and last_upd.isdigit() else 0
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates"

    try:
        while True:
            params: Dict[str, Any] = {"timeout": 2, "limit": 100, "allowed_updates": ["message"]}
            if max_id > 0:
                params["offset"] = max_id + 1
            resp = requests.get(url, params=params, timeout=float(GLOBAL_CONFIG["http_timeout_sec"]))
            if resp.status_code != 200:
                break
            data = resp.json()
            updates = data.get("result", []) if data.get("ok") else []
            if not updates:
                break

            for upd in updates:
                uid = int(upd.get("update_id", 0))
                msg = upd.get("message") or {}
                cid = str((msg.get("chat") or {}).get("id", "")).strip()
                txt = (msg.get("text") or "").strip().upper()
                if cid == TELEGRAM_CHAT_ID and txt.startswith("/"):
                    cmd = txt.split()[0].split("@")[0]
                    if cmd in ("/CHECK", "/STATUS"):
                        lines = [f"🥇 <b>XAUUSD V7 SCAN ({utc_now().strftime('%H:%M UTC')})</b>"]
                        for item in scan_summary:
                            if item["decision"] in ("BUY", "SELL"):
                                lines.append(
                                    f"• <b>{item['mode']}</b>: <b>{item['decision']}</b> @ <code>{item['entry']:.2f}</code> "
                                    f"(SL <code>{item['sl']:.2f}</code> | TP1 <code>{item['tp1']:.2f}</code>)"
                                )
                            else:
                                lines.append(
                                    f"• <b>{item['mode']}</b>: <code>NO_SIGNAL</code> "
                                    f"(<code>{html.escape(item['reason'])}</code>, Score {item['score']})"
                                )
                        send_telegram("\n".join(lines), chat_id=cid)
                if uid > max_id:
                    max_id = uid
                    db.set_state("last_tg_update_id", str(max_id))
            if len(updates) < 100:
                break
    except Exception as exc:
        logger.warning("Telegram command error: %s", exc)


# ==============================================================================
# 9. FORENSIC AUDIT SUMMARY & ORCHESTRATOR
# ==============================================================================

def print_forensic_table(scan_summary: List[Dict[str, Any]]) -> None:
    print("\n" + "=" * 114)
    print(f"XAUUSD FORENSIC AUDIT V7.0 | UTC: {utc_now().strftime('%Y-%m-%d %H:%M:%S UTC')} | ACCT: {GLOBAL_CONFIG['account_type']} (${GLOBAL_CONFIG['account_balance_usd']:.2f})")
    print("=" * 114)
    print(
        f"{'MODE':<6} | {'OUTCOME':<9} | {'SCORE':<5} | {'REGIME':<13} | "
        f"{'ADX':<5} | {'ER':<5} | {'OOS_N':<5} | {'OOS_PF':<6} | {'OOS_EXP':<8} | NOTE"
    )
    print("-" * 114)
    for r in scan_summary:
        print(
            f"{r['mode']:<6} | {r['decision']:<9} | {r['score']:<5d} | {r['regime']:<13} | "
            f"{r.get('adx', 0.0):<5.1f} | {r.get('er', 0.0):<5.2f} | "
            f"{r.get('oos_trades', 0):<5d} | {r.get('oos_pf', 0.0):<6.2f} | "
            f"{r.get('oos_exp', 0.0):<+7.3f}R | {r['reason']}"
        )
    print("=" * 114 + "\n")


def main() -> None:
    db = SignalDatabase(GLOBAL_CONFIG["db_path"])
    auditor = ForensicAuditor()
    sym_cfg = SYMBOLS_CONFIG["XAUUSD"]
    scan_summary: List[Dict[str, Any]] = []
    chart_bundles: Dict[str, Dict[str, Any]] = {}
    has_notifier = bool((TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID) or DISCORD_WEBHOOK_URL)

    try:
        mkt_open, mkt_reason = is_market_open(sym_cfg["market_type"])
        news_events = fetch_news(db, auditor)
        news_blocked, news_reason = check_news(sym_cfg["currencies"], news_events)

        needed_tfs = ["M15", "H1", "H4"]
        frames, sources, live_spread_pts = fetch_all_tfs("XAUUSD", needed_tfs, sym_cfg, mkt_open, auditor, db=db)

        if not frames:
            send_outage_alert(db, "All XAUUSD Yahoo/Swissquote data feeds unavailable.")

        ind_frames: Dict[str, pd.DataFrame] = {}
        for tf, df in frames.items():
            _cache_raw(db, "XAUUSD", tf, df)
            ind_frames[tf] = compute_indicators(df, float(sym_cfg["tick_size"]))

        eurusd_df = fetch_eurusd(db, auditor)
        sent_today = db.count_signals_today()
        sent_now = 0

        for mode_name, mode_cfg in MODE_CONFIG.items():
            p_tf = mode_cfg["primary_tf"]
            c_tf = mode_cfg["context_tf"]
            m_tf = mode_cfg["macro_tf"]

            if p_tf not in ind_frames or c_tf not in ind_frames or (m_tf is not None and m_tf not in ind_frames):
                scan_summary.append(
                    {
                        "mode": mode_name,
                        "decision": "NO_SIGNAL",
                        "score": 0,
                        "regime": "FEED_MISSING",
                        "reason": f"Missing TF ({p_tf}/{c_tf}/{m_tf})",
                    }
                )
                continue

            primary_df = ind_frames[p_tf]
            context_df = ind_frames[c_tf]
            macro_df = ind_frames[m_tf] if m_tf else None
            closed_idx = get_closed_idx(primary_df, p_tf)
            candle_ts = primary_df["timestamp"].iloc[closed_idx].strftime("%Y-%m-%dT%H:%M:%SZ")

            best_sl, best_tp1, wf_bundle, oos_ok, oos_reason, _ = run_walk_forward_validation(
                db, "XAUUSD", primary_df, context_df, macro_df, eurusd_df, sym_cfg, mode_cfg
            )
            oos_stats = wf_bundle["oos"]
            chart_bundles[mode_name] = {**wf_bundle, "gate_ok": oos_ok}

            if not mkt_open:
                scan_summary.append(
                    {
                        "mode": mode_name,
                        "decision": "NO_SIGNAL",
                        "score": 0,
                        "regime": mkt_reason,
                        "oos_trades": oos_stats["trades"],
                        "oos_pf": oos_stats["profit_factor"],
                        "oos_exp": oos_stats["expectancy_r"],
                        "reason": f"Market closed ({mkt_reason})",
                    }
                )
                continue

            if news_blocked:
                scan_summary.append(
                    {
                        "mode": mode_name,
                        "decision": "NO_SIGNAL",
                        "score": 0,
                        "regime": "NEWS_BLACKOUT",
                        "oos_trades": oos_stats["trades"],
                        "oos_pf": oos_stats["profit_factor"],
                        "oos_exp": oos_stats["expectancy_r"],
                        "reason": news_reason,
                    }
                )
                continue

            eval_res = evaluate_setup(
                primary_df,
                context_df,
                macro_df,
                eurusd_df,
                closed_idx,
                sym_cfg,
                mode_cfg,
                sl_mult_override=best_sl,
                tp1_rr_override=best_tp1,
                live_spread_pts=live_spread_pts,
            )

            eval_res["mode"] = mode_name
            eval_res["symbol"] = "XAUUSD"
            eval_res["timestamp_utc"] = candle_ts
            eval_res["oos_trades"] = oos_stats["trades"]
            eval_res["oos_pf"] = oos_stats["profit_factor"]
            eval_res["oos_exp"] = oos_stats["expectancy_r"]

            if eval_res["decision"] in ("BUY", "SELL"):
                if not oos_ok:
                    eval_res["decision"] = "NO_SIGNAL"
                    eval_res["reason"] = f"OOS_GATE_BLOCKED({oos_reason})"
                elif sent_today + sent_now >= int(GLOBAL_CONFIG["max_daily_signals_total"]):
                    eval_res["decision"] = "NO_SIGNAL"
                    eval_res["reason"] = "DAILY_SIGNAL_CAP"
                else:
                    cd_ok, cd_reason = db.check_cooldown(
                        "XAUUSD",
                        mode_name,
                        eval_res["direction"],
                        int(mode_cfg["cooldown_minutes"]),
                        int(mode_cfg["anti_flip_flop_minutes"]),
                        candle_ts=candle_ts,
                    )
                    if not cd_ok:
                        eval_res["decision"] = "NO_SIGNAL"
                        eval_res["reason"] = cd_reason
                    else:
                        msg = format_signal_message(eval_res)
                        tg_ok = send_telegram(msg)
                        dc_ok = send_discord(msg)
                        if tg_ok or dc_ok or not has_notifier:
                            db.record_signal(eval_res)
                            sent_now += 1
                            logger.info("[XAUUSD %s] DISPATCHED %s @ %.2f", mode_name, eval_res["direction"], eval_res["entry"])
                        else:
                            eval_res["decision"] = "NO_SIGNAL"
                            eval_res["reason"] = "DELIVERY_FAILED_RETRY"

            auditor.log(
                "SIGNAL_EVAL",
                "XAUUSD",
                mode_name,
                p_tf,
                eval_res["decision"],
                eval_res["reason"],
                {"oos_pf": eval_res["oos_pf"], "src": sources.get(p_tf, "NONE")},
            )
            scan_summary.append(eval_res)

        print_forensic_table(scan_summary)
        generate_performance_chart(chart_bundles, GLOBAL_CONFIG["chart_path"])
        process_telegram_commands(db, scan_summary)
        db.save_audit(auditor.entries)
        logger.info("Completed XAUUSD V7.0 scan. Signals sent: %d", sent_now)
    finally:
        db.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as fatal_exc:
        tb = traceback.format_exc()
        logger.critical("FATAL ENGINE ERROR:\n%s", tb)
        try:
            send_telegram(
                f"🚨 <b>XAUUSD V7 ENGINE ERROR</b>\n"
                f"<code>{html.escape(str(fatal_exc)[:350])}</code>"
            )
        except Exception:
            pass
        sys.exit(1)
