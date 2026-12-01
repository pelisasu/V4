#!/usr/bin/env python3
"""
Quantitative Multi-Asset Signal Bot for MT5 Headway (V3.2 Battle-Hardened)
Assets  : BTCUSD & ETHUSD (24/7) | EURUSD & XAUUSD (Forex/Metals UTC Hours)
Engine  : Non-Leaking Multi-TF (M15/H1/H4 Scalp & H1/H4 Swing), Log-OLS t-Stat,
          Kaufman ER, Variance Ratio, RVWAP Pullback, Fresh BOS/ChoCh,
          Session Killzone Filter, Dual-Fold Walk-Forward + IS/OOS Gate
Risk    : Discrete MT5 Cent Lot Sizing ($28.24), Hard Risk Cap & Margin Guard
State   : SQLite WAL (trading_signals.db) | HTML-Escaped Telegram /check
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
from io import StringIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import requests


# ==============================================================================
# 1. KONFIGURASI TERPUSAT (MT5 HEADWAY CENT $28.24)
# ==============================================================================

EPS: float = 1e-10

GLOBAL_CONFIG: Dict[str, Any] = {
    "db_path": os.getenv("DB_PATH", "trading_signals.db"),
    "chart_path": os.getenv("CHART_PATH", "backtest_performance.png"),
    "data_dir": os.getenv("DATA_DIR", "data"),
    "account_type": os.getenv("ACCOUNT_TYPE", "CENT").strip().upper(),
    "account_balance_usd": float(os.getenv("ACCOUNT_BALANCE_USD", "28.24")),
    "risk_per_trade_pct": float(os.getenv("RISK_PER_TRADE_PCT", "1.5")),
    "max_actual_risk_pct": float(os.getenv("MAX_ACTUAL_RISK_PCT", "2.6")),
    "max_margin_usage_pct": float(os.getenv("MAX_MARGIN_USAGE_PCT", "40.0")),
    "max_daily_signals_total": int(os.getenv("MAX_DAILY_SIGNALS_TOTAL", "10")),
    "public_data_base_url": os.getenv("PUBLIC_DATA_BASE_URL", "").strip().rstrip("/"),
    "http_timeout_sec": float(os.getenv("HTTP_TIMEOUT_SEC", "12.0")),
    "outage_alert_cooldown_min": int(os.getenv("OUTAGE_ALERT_COOLDOWN_MIN", "45")),
    "is_split_ratio": 0.60,
    "min_is_trades": 8,
    "min_is_profit_factor": float(os.getenv("MIN_IS_PF", "0.90")),
    "min_oos_trades_scalp": int(os.getenv("MIN_OOS_TRADES_SCALP", "6")),
    "min_oos_profit_factor": float(os.getenv("MIN_OOS_PF", "1.08")),
    "min_oos_expectancy_r": float(os.getenv("MIN_OOS_EXP_R", "0.03")),
    "min_fold_trades_for_gate": int(os.getenv("MIN_FOLD_TRADES_FOR_GATE", "4")),
    "max_fold_negative_r": float(os.getenv("MAX_FOLD_NEG_R", "-0.30")),
    "validation_ttl_hours": int(os.getenv("VALIDATION_TTL_HOURS", "12")),
    "is_oos_divergence_pf_low": float(os.getenv("IS_OOS_DIV_PF_LOW", "0.80")),
    "is_oos_divergence_pf_high": float(os.getenv("IS_OOS_DIV_PF_HIGH", "2.50")),
    "enforce_oos_gate": os.getenv("ENFORCE_OOS_GATE", "true").lower() == "true",
    "enable_grid_search": os.getenv("ENABLE_GRID_SEARCH", "true").lower() == "true",
    "enable_news_blackout": os.getenv("ENABLE_NEWS_BLACKOUT", "true").lower() == "true",
    "news_before_min": 30,
    "news_after_min": 45,
    "send_chart_on_signal": os.getenv("SEND_CHART_ON_SIGNAL", "false").lower() == "true",
    "max_bt_bars": 2200,
}

_IS_CENT = GLOBAL_CONFIG["account_type"] == "CENT"
_CENT_SCALE = 0.01 if _IS_CENT else 1.0

SYMBOLS_CONFIG: Dict[str, Dict[str, Any]] = {
    "BTCUSD": {
        "market_type": "CRYPTO_24_7",
        "currencies": ("USD",),
        "digits": 2,
        "tick_size": 0.01,
        "tick_value_usd": float(os.getenv("TICK_VAL_BTCUSD", str(0.01 * _CENT_SCALE))),
        "contract_size_usd_units": float(os.getenv("CONTRACT_UNITS_BTCUSD", str(1.0 * _CENT_SCALE))),
        "leverage": float(os.getenv("LEV_CRYPTO", "100.0")),
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": int(os.getenv("SPREAD_PTS_BTCUSD", "3500")),
        "slippage_points": int(os.getenv("SLIPPAGE_PTS_BTCUSD", "800")),
        "min_stop_ticks": 12000,
        "max_spread_to_sl_ratio": 0.22,
        "max_single_bar_jump_pct": 0.10,
        "kraken_pair": "XBTUSD",
        "binance_symbol": "BTCUSDT",
        "okx_inst": "BTC-USDT",
        "bybit_symbol": "BTCUSDT",
    },
    "ETHUSD": {
        "market_type": "CRYPTO_24_7",
        "currencies": ("USD",),
        "digits": 2,
        "tick_size": 0.01,
        "tick_value_usd": float(os.getenv("TICK_VAL_ETHUSD", str(0.01 * _CENT_SCALE))),
        "contract_size_usd_units": float(os.getenv("CONTRACT_UNITS_ETHUSD", str(1.0 * _CENT_SCALE))),
        "leverage": float(os.getenv("LEV_CRYPTO", "100.0")),
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": int(os.getenv("SPREAD_PTS_ETHUSD", "250")),
        "slippage_points": int(os.getenv("SLIPPAGE_PTS_ETHUSD", "60")),
        "min_stop_ticks": 800,
        "max_spread_to_sl_ratio": 0.22,
        "max_single_bar_jump_pct": 0.12,
        "kraken_pair": "ETHUSD",
        "binance_symbol": "ETHUSDT",
        "okx_inst": "ETH-USDT",
        "bybit_symbol": "ETHUSDT",
    },
    "EURUSD": {
        "market_type": "FOREX_5D",
        "currencies": ("USD", "EUR"),
        "digits": 5,
        "tick_size": 0.00001,
        "tick_value_usd": float(os.getenv("TICK_VAL_EURUSD", str(1.0 * _CENT_SCALE))),
        "contract_size_usd_units": float(os.getenv("CONTRACT_UNITS_EURUSD", str(100000.0 * _CENT_SCALE))),
        "leverage": float(os.getenv("LEV_FOREX", "500.0")),
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": int(os.getenv("SPREAD_PTS_EURUSD", "12")),
        "slippage_points": int(os.getenv("SLIPPAGE_PTS_EURUSD", "3")),
        "min_stop_ticks": 80,
        "max_spread_to_sl_ratio": 0.18,
        "max_single_bar_jump_pct": 0.03,
        "kraken_pair": "EURUSD",
        "yahoo_symbol": "EURUSD=X",
        "swissquote_pair": ("EUR", "USD"),
    },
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

MODE_CONFIG: Dict[str, Dict[str, Any]] = {
    "SCALP": {
        "label": "SCALP",
        "primary_tf": "M15",
        "context_tf": "H1",
        "macro_tf": "H4",
        "min_score": 72,
        "cooldown_minutes": 45,
        "anti_flip_flop_minutes": 90,
        "sl_atr_mult": 1.60,
        "max_sl_atr_mult": 2.35,
        "tp_rr": (1.25, 2.10, 3.10),
        "min_live_tp1_rr": 1.05,
        "min_adx": 18.5,
        "min_er": 0.23,
        "zscore_entry_cap": 2.20,
        "vwap_atr_cap": 2.35,
        "entry_zone_atr_mult": 0.30,
        "entry_zone_max_pct": 0.0045,
        "tp_weights": (0.40, 0.35, 0.25),
        "grid_sl_mults": [1.45, 1.65, 1.90],
        "grid_tp1_rrs": [1.15, 1.30, 1.50],
        "grid_min_scores": [70, 74],
        "max_hold_bars": 28,
        "cooldown_bars": 2,
    },
    "SWING": {
        "label": "SWING",
        "primary_tf": "H1",
        "context_tf": "H4",
        "macro_tf": None,
        "min_score": 72,
        "cooldown_minutes": 180,
        "anti_flip_flop_minutes": 360,
        "sl_atr_mult": 2.00,
        "max_sl_atr_mult": 2.80,
        "tp_rr": (1.50, 2.60, 4.00),
        "min_live_tp1_rr": 1.25,
        "min_adx": 19.5,
        "min_er": 0.22,
        "zscore_entry_cap": 2.35,
        "vwap_atr_cap": 2.55,
        "entry_zone_atr_mult": 0.35,
        "entry_zone_max_pct": 0.0080,
        "tp_weights": (0.35, 0.35, 0.30),
        "grid_sl_mults": [1.80, 2.05, 2.35],
        "grid_tp1_rrs": [1.35, 1.55, 1.80],
        "grid_min_scores": [70, 74],
        "max_hold_bars": 48,
        "cooldown_bars": 2,
    },
}

TIMEFRAME_SECONDS: Dict[str, int] = {
    "M5": 300,
    "M15": 900,
    "H1": 3600,
    "H4": 14400,
}

MIN_BARS_REQUIRED: Dict[str, int] = {
    "M5": 400,
    "M15": 320,
    "H1": 220,
    "H4": 120,
}

MAX_STALE_MULTIPLIER: float = 4.0
MAX_WEEKEND_STALE_SEC: float = 64.0 * 3600.0
MAX_IDENTICAL_BARS: int = 8


# ==============================================================================
# 2. LOGGING & AUDIT FORENSIK TERSTRUKTUR
# ==============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S UTC",
)
logging.Formatter.converter = time.gmtime
logger = logging.getLogger("quant_signal_bot")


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
        entry = AuditEntry(
            timestamp_utc=utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            category=category,
            symbol=symbol,
            mode=mode,
            timeframe=timeframe,
            status=status,
            reason=reason,
            details=details or {},
        )
        self.entries.append(entry)
        forensic_audit_log(entry)


def forensic_audit_log(entry: AuditEntry) -> None:
    payload = {
        "ts": entry.timestamp_utc,
        "cat": entry.category,
        "sym": entry.symbol,
        "mode": entry.mode,
        "tf": entry.timeframe,
        "status": entry.status,
        "reason": entry.reason,
        "details": entry.details,
    }
    logger.info("FORENSIC_AUDIT | %s", json.dumps(payload, ensure_ascii=False, default=str))


# ==============================================================================
# 3. UTILITAS WAKTU MARKET, SESI KILLZONE, PRESISI HARGA & LOT DISKRIT
# ==============================================================================

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def is_market_open(market_type: str, now_dt: Optional[datetime] = None) -> Tuple[bool, str]:
    if market_type == "CRYPTO_24_7":
        return True, "OPEN_24_7"
    dt = now_dt or utc_now()
    wd = dt.weekday()
    hm = (dt.hour, dt.minute)
    if wd == 5:
        return False, "WEEKEND_CLOSED_SAT"
    if wd == 4 and hm >= (21, 55):
        return False, "WEEKEND_CLOSED_FRI"
    if wd == 6 and hm < (22, 5):
        return False, "WEEKEND_CLOSED_SUN"
    if market_type == "METALS_5D" and wd in (0, 1, 2, 3) and ((21, 55) <= hm <= (23, 5)):
        return False, "CME_DAILY_MAINTENANCE"
    return True, "MARKET_OPEN"


def is_scalp_session_liquid(market_type: str, mode_label: str, dt_utc: datetime) -> bool:
    if market_type == "CRYPTO_24_7" or mode_label != "SCALP":
        return True
    hm = (dt_utc.hour, dt_utc.minute)
    return (6, 30) <= hm <= (17, 30)


def round_to_tick(price: float, tick_size: float, digits: int) -> float:
    if not math.isfinite(price) or tick_size <= 0:
        raise ValueError(f"Invalid price/tick_size: price={price}, tick_size={tick_size}")
    d_price = Decimal(f"{price:.10f}")
    d_tick = Decimal(f"{tick_size:.10f}".rstrip("0").rstrip(".") or "1")
    ticks = (d_price / d_tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    snapped = ticks * d_tick
    fmt = Decimal("1." + ("0" * digits)) if digits > 0 else Decimal("1")
    return float(snapped.quantize(fmt, rounding=ROUND_HALF_UP))


def format_price(price: float, digits: int) -> str:
    if digits <= 0:
        return f"{int(round(price))}"
    return f"{price:.{digits}f}"


def quantize_lot(raw_lot: float, lot_min: float, lot_step: float, lot_max: float) -> float:
    if not math.isfinite(raw_lot) or raw_lot <= 0:
        return lot_min
    d_lot = Decimal(str(raw_lot))
    d_step = Decimal(str(lot_step))
    steps = (d_lot / d_step).to_integral_value(rounding=ROUND_DOWN)
    floored = float(steps * d_step)
    clamped = max(lot_min, min(lot_max, floored))
    return float(Decimal(str(clamped)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def compute_discrete_tp_weights(lot: float, ideal_weights: Tuple[float, float, float]) -> Tuple[float, float, float]:
    if lot <= 0.015:
        return (0.0, 1.0, 0.0)
    if lot <= 0.025:
        return (0.50, 0.50, 0.0)
    steps = max(3, int(round(Decimal(str(lot)) / Decimal("0.01"))))
    s1 = max(1, int(math.floor(steps * ideal_weights[0])))
    s2 = max(1, int(math.floor(steps * ideal_weights[1])))
    if s1 + s2 >= steps:
        s2 = max(1, steps - s1 - 1)
    s3 = max(1, steps - s1 - s2)
    total = float(s1 + s2 + s3)
    return (s1 / total, s2 / total, s3 / total)


def calculate_lot_and_risk(
    entry_price: float,
    sl_price: float,
    sym_cfg: Dict[str, Any],
    balance_usd: float,
    risk_pct: float,
) -> Tuple[float, float, float, float, bool, str]:
    tick_size = float(sym_cfg["tick_size"])
    tick_val_usd = float(sym_cfg["tick_value_usd"])
    contract_units = float(sym_cfg["contract_size_usd_units"])
    leverage = max(float(sym_cfg.get("leverage", 100.0)), 1.0)

    stop_dist = abs(entry_price - sl_price)
    if stop_dist <= EPS or tick_size <= EPS or tick_val_usd <= EPS:
        return float(sym_cfg["lot_min"]), 0.0, 0.0, 0.0, False, "INVALID_STOP_OR_TICK_VAL"

    stop_ticks = stop_dist / tick_size
    risk_per_lot_usd = stop_ticks * tick_val_usd

    target_risk_usd = max(0.0, balance_usd * (risk_pct / 100.0))
    raw_lot = target_risk_usd / max(risk_per_lot_usd, EPS)
    lot = quantize_lot(
        raw_lot,
        float(sym_cfg["lot_min"]),
        float(sym_cfg["lot_step"]),
        float(sym_cfg["lot_max"]),
    )
    actual_risk_usd = lot * risk_per_lot_usd
    actual_risk_pct = (actual_risk_usd / max(balance_usd, EPS)) * 100.0

    notional_usd = lot * contract_units * entry_price
    est_margin_usd = notional_usd / leverage
    margin_pct = (est_margin_usd / max(balance_usd, EPS)) * 100.0

    if actual_risk_pct > float(GLOBAL_CONFIG["max_actual_risk_pct"]):
        return lot, round(actual_risk_usd, 3), round(actual_risk_pct, 2), round(est_margin_usd, 3), False, (
            f"LOT_MIN_RISK_EXCEEDS_CAP ({actual_risk_pct:.2f}% > {GLOBAL_CONFIG['max_actual_risk_pct']:.2f}%)"
        )
    if margin_pct > float(GLOBAL_CONFIG["max_margin_usage_pct"]):
        return lot, round(actual_risk_usd, 3), round(actual_risk_pct, 2), round(est_margin_usd, 3), False, (
            f"MARGIN_USAGE_TOO_HIGH ({margin_pct:.1f}% > {GLOBAL_CONFIG['max_margin_usage_pct']:.1f}%)"
        )

    return lot, round(actual_risk_usd, 3), round(actual_risk_pct, 2), round(est_margin_usd, 3), True, "OK"


def validate_price_order(
    direction: str,
    entry: float,
    sl: float,
    tp1: float,
    tp2: float,
    tp3: float,
    min_stop_dist: float,
) -> Tuple[bool, str]:
    values = [entry, sl, tp1, tp2, tp3]
    if any(not math.isfinite(v) or v <= 0 for v in values):
        return False, "NON_FINITE_OR_NON_POSITIVE_PRICE"

    tol = min_stop_dist * 1e-6
    if direction == "BUY":
        if not (sl < entry < tp1 < tp2 < tp3):
            return False, f"ORDER_BROKEN_BUY: SL={sl}, E={entry}, TP1={tp1}, TP2={tp2}, TP3={tp3}"
        if (entry - sl) < min_stop_dist - tol:
            return False, f"SL_TOO_TIGHT_BUY: dist={entry - sl:.6f} < min={min_stop_dist:.6f}"
        if (tp1 - entry) < min_stop_dist - tol:
            return False, f"TP1_TOO_TIGHT_BUY: dist={tp1 - entry:.6f} < min={min_stop_dist:.6f}"
    elif direction == "SELL":
        if not (sl > entry > tp1 > tp2 > tp3):
            return False, f"ORDER_BROKEN_SELL: SL={sl}, E={entry}, TP1={tp1}, TP2={tp2}, TP3={tp3}"
        if (sl - entry) < min_stop_dist - tol:
            return False, f"SL_TOO_TIGHT_SELL: dist={sl - entry:.6f} < min={min_stop_dist:.6f}"
        if (entry - tp1) < min_stop_dist - tol:
            return False, f"TP1_TOO_TIGHT_SELL: dist={entry - tp1:.6f} < min={min_stop_dist:.6f}"
    else:
        return False, f"UNKNOWN_DIRECTION:{direction}"

    return True, "VALID_PRICE_ORDER"


# ==============================================================================
# 4. PERSISTENSI SQLITE (trading_signals.db)
# ==============================================================================

class SignalDatabase:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        db_parent = Path(db_path).parent
        if str(db_parent) not in ("", "."):
            db_parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp_utc TEXT NOT NULL,
                symbol TEXT NOT NULL,
                mode TEXT NOT NULL,
                direction TEXT NOT NULL,
                entry REAL NOT NULL,
                entry_min REAL NOT NULL,
                entry_max REAL NOT NULL,
                sl REAL NOT NULL,
                tp1 REAL NOT NULL,
                tp2 REAL NOT NULL,
                tp3 REAL NOT NULL,
                lot REAL NOT NULL,
                score INTEGER NOT NULL,
                regime TEXT NOT NULL,
                zscore REAL NOT NULL,
                oos_pf REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'SENT',
                created_at TEXT NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS cooldowns (
                symbol TEXT NOT NULL,
                mode TEXT NOT NULL,
                last_signal_utc TEXT NOT NULL,
                last_direction TEXT NOT NULL,
                consecutive_signals INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (symbol, mode)
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp_utc TEXT NOT NULL,
                category TEXT NOT NULL,
                symbol TEXT NOT NULL,
                mode TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                status TEXT NOT NULL,
                reason TEXT NOT NULL,
                details_json TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def get_state(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_state(self, key: str, value: str) -> None:
        now_str = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        self.conn.execute(
            """
            INSERT INTO bot_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at;
            """,
            (key, value, now_str),
        )
        self.conn.commit()

    def count_signals_today_utc(self) -> int:
        today_prefix = utc_now().strftime("%Y-%m-%d")
        row = self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM signals WHERE created_at LIKE ?",
            (f"{today_prefix}%",),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def has_recent_same_symbol_signal(self, symbol: str, window_min: int = 120) -> bool:
        cutoff = utc_now().timestamp() - window_min * 60
        rows = self.conn.execute(
            "SELECT created_at FROM signals WHERE symbol = ? ORDER BY id DESC LIMIT 4",
            (symbol,),
        ).fetchall()
        for r in rows:
            try:
                dt = datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00"))
                if dt.timestamp() >= cutoff:
                    return True
            except ValueError:
                continue
        return False

    def has_recent_correlated_signal(self, peer_symbol: str, direction: str, window_min: int = 90) -> bool:
        cutoff = utc_now().timestamp() - window_min * 60
        rows = self.conn.execute(
            "SELECT direction, created_at FROM signals WHERE symbol = ? ORDER BY id DESC LIMIT 6",
            (peer_symbol,),
        ).fetchall()
        for r in rows:
            try:
                dt = datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00"))
                if dt.timestamp() >= cutoff and str(r["direction"]) == direction:
                    return True
            except ValueError:
                continue
        return False

    def get_cooldown_info(self, symbol: str, mode: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM cooldowns WHERE symbol = ? AND mode = ?",
            (symbol, mode),
        ).fetchone()

    def check_cooldown_and_flipflop(
        self,
        symbol: str,
        mode: str,
        candidate_direction: str,
        cooldown_minutes: int,
        anti_flip_flop_minutes: int,
    ) -> Tuple[bool, str]:
        row = self.get_cooldown_info(symbol, mode)
        if not row:
            return True, "OK"

        try:
            last_dt = datetime.fromisoformat(str(row["last_signal_utc"]).replace("Z", "+00:00"))
        except ValueError:
            return True, "OK"

        elapsed_min = (utc_now() - last_dt).total_seconds() / 60.0
        last_dir = str(row["last_direction"])

        if elapsed_min < cooldown_minutes:
            rem = max(1, int(math.ceil(cooldown_minutes - elapsed_min)))
            return False, f"COOLDOWN_ACTIVE ({rem}m tersisa)"

        if last_dir != candidate_direction and elapsed_min < anti_flip_flop_minutes:
            rem = max(1, int(math.ceil(anti_flip_flop_minutes - elapsed_min)))
            return False, f"ANTI_FLIP_FLOP ({last_dir}->{candidate_direction}, {rem}m tersisa)"

        return True, "OK"

    def record_signal(self, sig: Dict[str, Any]) -> None:
        now_str = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        self.conn.execute(
            """
            INSERT INTO signals (
                timestamp_utc, symbol, mode, direction,
                entry, entry_min, entry_max, sl, tp1, tp2, tp3,
                lot, score, regime, zscore, oos_pf, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sig["timestamp_utc"],
                sig["symbol"],
                sig["mode"],
                sig["direction"],
                sig["entry"],
                sig["entry_min"],
                sig["entry_max"],
                sig["sl"],
                sig["tp1"],
                sig["tp2"],
                sig["tp3"],
                sig["lot"],
                sig["score"],
                sig["regime"],
                sig["zscore"],
                sig["oos_pf"],
                "SENT",
                now_str,
            ),
        )
        prev = self.get_cooldown_info(sig["symbol"], sig["mode"])
        consec = int(prev["consecutive_signals"]) + 1 if (prev and prev["last_direction"] == sig["direction"]) else 1
        self.conn.execute(
            """
            INSERT INTO cooldowns (symbol, mode, last_signal_utc, last_direction, consecutive_signals)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(symbol, mode) DO UPDATE SET
                last_signal_utc = excluded.last_signal_utc,
                last_direction = excluded.last_direction,
                consecutive_signals = excluded.consecutive_signals;
            """,
            (sig["symbol"], sig["mode"], now_str, sig["direction"], consec),
        )
        self.conn.commit()

    def get_last_signal(self, symbol: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM signals WHERE symbol = ? ORDER BY id DESC LIMIT 1",
            (symbol,),
        ).fetchone()

    def save_audit_entries(self, entries: List[AuditEntry]) -> None:
        if not entries:
            return
        rows = [
            (
                e.timestamp_utc,
                e.category,
                e.symbol,
                e.mode,
                e.timeframe,
                e.status,
                e.reason,
                json.dumps(e.details, ensure_ascii=False, default=str),
            )
            for e in entries
        ]
        self.conn.executemany(
            """
            INSERT INTO audit_logs (
                timestamp_utc, category, symbol, mode, timeframe, status, reason, details_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self.conn.execute(
            "DELETE FROM audit_logs WHERE id NOT IN (SELECT id FROM audit_logs ORDER BY id DESC LIMIT 2500)"
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()
# ==============================================================================
# 5. KALENDER MAKRO & SUMBER DATA PUBLIK MULTI-FAILOVER TERPAGINASI
# ==============================================================================

def _http_get_json(url: str, params: Optional[Dict[str, Any]] = None, timeout: float = 12.0) -> Optional[Any]:
    backoff = 1.0
    for _ in range(3):
        try:
            resp = requests.get(
                url,
                params=params,
                timeout=timeout,
                headers={"User-Agent": "Mozilla/5.0 (compatible; QuantHeadwayBot/3.2)"},
            )
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (429, 500, 502, 503, 504):
                time.sleep(backoff)
                backoff *= 2.0
                continue
            return None
        except (requests.RequestException, ValueError):
            time.sleep(backoff)
            backoff *= 2.0
    return None


def fetch_high_impact_events(db: SignalDatabase, auditor: ForensicAuditor) -> List[Dict[str, Any]]:
    if not GLOBAL_CONFIG["enable_news_blackout"]:
        return []

    cached_at = db.get_state("ff_calendar_cached_at")
    cached_json = db.get_state("ff_calendar_cache_json")
    now = utc_now()

    if cached_at and cached_json:
        try:
            prev_dt = datetime.fromisoformat(cached_at.replace("Z", "+00:00"))
            if (now - prev_dt).total_seconds() < 4 * 3600:
                return json.loads(cached_json)
        except (ValueError, json.JSONDecodeError):
            pass

    raw = _http_get_json("https://nfs.faireconomy.media/ff_calendar_thisweek.json", timeout=8.0)
    if isinstance(raw, list):
        filtered: List[Dict[str, Any]] = []
        for ev in raw:
            if str(ev.get("impact", "")).strip() == "High" and str(ev.get("country", "")).strip() in ("USD", "EUR"):
                dt_str = str(ev.get("date", "")).strip()
                try:
                    ev_utc = datetime.fromisoformat(dt_str).astimezone(timezone.utc)
                    filtered.append(
                        {
                            "title": str(ev.get("title", "Macro Event")),
                            "country": str(ev.get("country", "")),
                            "utc": ev_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        }
                    )
                except ValueError:
                    continue
        db.set_state("ff_calendar_cache_json", json.dumps(filtered))
        db.set_state("ff_calendar_cached_at", now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        return filtered

    auditor.log("MACRO_CALENDAR", "ALL", "ALL", "ALL", "WARN", "Economic calendar unavailable; using cached or empty")
    return json.loads(cached_json) if cached_json else []


def check_news_blackout(currencies: Tuple[str, ...], events: List[Dict[str, Any]]) -> Tuple[bool, str]:
    if not events:
        return False, "OK"
    now = utc_now()
    before_sec = GLOBAL_CONFIG["news_before_min"] * 60.0
    after_sec = GLOBAL_CONFIG["news_after_min"] * 60.0

    for ev in events:
        if ev.get("country") not in currencies:
            continue
        try:
            ev_dt = datetime.fromisoformat(str(ev["utc"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        delta = (now - ev_dt).total_seconds()
        if -before_sec <= delta <= after_sec:
            return True, f"NEWS_BLACKOUT ({ev['country']} {ev['title']})"
    return False, "OK"


def _fetch_kraken_ohlc(pair: str, tf: str, timeout: float) -> Optional[pd.DataFrame]:
    interval_map = {"M5": 5, "M15": 15, "H1": 60, "H4": 240}
    data = _http_get_json(
        "https://api.kraken.com/0/public/OHLC",
        params={"pair": pair, "interval": interval_map[tf]},
        timeout=timeout,
    )
    if not data or data.get("error"):
        return None
    res = data.get("result") or {}
    rows = None
    for k, v in res.items():
        if k != "last" and isinstance(v, list):
            rows = v
            break
    if not rows:
        return None
    df = pd.DataFrame(rows, columns=["epoch", "open", "high", "low", "close", "vwap", "volume", "count"])
    df["timestamp"] = pd.to_datetime(pd.to_numeric(df["epoch"], errors="coerce"), unit="s", utc=True)
    return df[["timestamp", "open", "high", "low", "close", "volume"]]


def _fetch_binance_vision_klines(symbol: str, tf: str, timeout: float, target_bars: int = 1800) -> Optional[pd.DataFrame]:
    iv_map = {"M5": "5m", "M15": "15m", "H1": "1h", "H4": "4h"}
    all_rows: List[List[Any]] = []
    end_ms: Optional[int] = None
    pages = max(1, min(3, math.ceil(target_bars / 1000)))

    for _ in range(pages):
        params: Dict[str, Any] = {"symbol": symbol, "interval": iv_map[tf], "limit": 1000}
        if end_ms is not None:
            params["endTime"] = end_ms
        rows = _http_get_json("https://data-api.binance.vision/api/v3/klines", params=params, timeout=timeout)
        if not isinstance(rows, list) or not rows:
            break
        all_rows = rows + all_rows
        end_ms = int(rows[0][0]) - 1
        if len(rows) < 1000:
            break

    if not all_rows:
        return None
    df = pd.DataFrame(all_rows).iloc[:, :6]
    df.columns = ["open_ms", "open", "high", "low", "close", "volume"]
    df["timestamp"] = pd.to_datetime(pd.to_numeric(df["open_ms"], errors="coerce"), unit="ms", utc=True)
    return df[["timestamp", "open", "high", "low", "close", "volume"]]


def _fetch_okx_candles(inst_id: str, tf: str, timeout: float, target_bars: int = 1200) -> Optional[pd.DataFrame]:
    iv_map = {"M5": "5m", "M15": "15m", "H1": "1H", "H4": "4H"}
    all_rows: List[List[Any]] = []
    after_ms: Optional[str] = None
    pages = max(1, min(5, math.ceil(target_bars / 300)))

    for _ in range(pages):
        params: Dict[str, Any] = {"instId": inst_id, "bar": iv_map[tf], "limit": 300}
        if after_ms is not None:
            params["after"] = after_ms
        data = _http_get_json("https://www.okx.com/api/v5/market/candles", params=params, timeout=timeout)
        if not data or str(data.get("code")) != "0":
            break
        rows = data.get("data")
        if not isinstance(rows, list) or not rows:
            break
        all_rows.extend(rows)
        after_ms = str(rows[-1][0])
        if len(rows) < 300:
            break

    if not all_rows:
        return None
    df = pd.DataFrame(all_rows).iloc[:, :6]
    df.columns = ["ts_ms", "open", "high", "low", "close", "volume"]
    df["timestamp"] = pd.to_datetime(pd.to_numeric(df["ts_ms"], errors="coerce"), unit="ms", utc=True)
    return df[["timestamp", "open", "high", "low", "close", "volume"]]


def _fetch_bybit_klines(symbol: str, tf: str, timeout: float, target_bars: int = 1800) -> Optional[pd.DataFrame]:
    iv_map = {"M5": "5", "M15": "15", "H1": "60", "H4": "240"}
    all_rows: List[List[Any]] = []
    end_ms: Optional[int] = None
    pages = max(1, min(3, math.ceil(target_bars / 1000)))

    for _ in range(pages):
        params: Dict[str, Any] = {"category": "spot", "symbol": symbol, "interval": iv_map[tf], "limit": 1000}
        if end_ms is not None:
            params["end"] = end_ms
        data = _http_get_json("https://api.bybit.com/v5/market/kline", params=params, timeout=timeout)
        if not data or data.get("retCode") != 0:
            break
        rows = (data.get("result") or {}).get("list")
        if not isinstance(rows, list) or not rows:
            break
        all_rows.extend(rows)
        end_ms = int(rows[-1][0]) - 1
        if len(rows) < 1000:
            break

    if not all_rows:
        return None
    df = pd.DataFrame(all_rows).iloc[:, :6]
    df.columns = ["ts_ms", "open", "high", "low", "close", "volume"]
    df["timestamp"] = pd.to_datetime(pd.to_numeric(df["ts_ms"], errors="coerce"), unit="ms", utc=True)
    return df[["timestamp", "open", "high", "low", "close", "volume"]]


def _fetch_yahoo_chart_ohlcv(yahoo_sym: str, tf: str, timeout: float) -> Optional[pd.DataFrame]:
    cfg_map = {
        "M5": ("5m", "1mo"),
        "M15": ("15m", "1mo"),
        "H1": ("1h", "3mo"),
        "H4": ("1h", "6mo"),
    }
    iv, rng = cfg_map[tf]
    data = None
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        data = _http_get_json(
            f"https://{host}/v8/finance/chart/{yahoo_sym}",
            params={"interval": iv, "range": rng},
            timeout=timeout,
        )
        if data:
            break
    if not data:
        return None
    try:
        res = data["chart"]["result"][0]
        ts_list = res["timestamp"]
        q = res["indicators"]["quote"][0]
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

        if tf == "H4":
            df = (
                df.set_index("timestamp")
                .resample("4h", label="left", closed="left")
                .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
                .dropna(subset=["open", "high", "low", "close"])
                .reset_index()
            )
        return df
    except (KeyError, IndexError, TypeError):
        return None


def _fetch_swissquote_bbo(base: str, quote: str, timeout: float) -> Optional[Tuple[float, float]]:
    data = _http_get_json(
        f"https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/{base}/{quote}",
        timeout=timeout,
    )
    if not isinstance(data, list) or not data:
        return None
    candidates: List[Tuple[str, float, float]] = []
    for item in data:
        for p in item.get("spreadProfilePrices") or []:
            prof = str(p.get("spreadProfile", "")).lower()
            bid = p.get("bid")
            ask = p.get("ask")
            if isinstance(bid, (int, float)) and isinstance(ask, (int, float)) and bid > 0 and ask >= bid:
                candidates.append((prof, float(bid), float(ask)))
    if not candidates:
        return None
    for prof, bid, ask in candidates:
        if "standard" in prof:
            return bid, ask
    candidates.sort(key=lambda x: x[2] - x[1])
    mid_idx = len(candidates) // 2
    return candidates[mid_idx][1], candidates[mid_idx][2]


def _fetch_custom_http_feed(url: str, timeout: float) -> Optional[pd.DataFrame]:
    if not url.lower().startswith(("http://", "https://")):
        return None
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "QuantHeadwayBot/3.2"})
        if resp.status_code != 200:
            return None
        txt = resp.text.strip()
        if txt.startswith("{") or txt.startswith("["):
            parsed = json.loads(txt)
            if isinstance(parsed, dict):
                for key in ("data", "candles", "ohlcv", "bars"):
                    if key in parsed and isinstance(parsed[key], list):
                        parsed = parsed[key]
                        break
            return pd.DataFrame(parsed) if isinstance(parsed, list) else None
        return pd.read_csv(StringIO(txt))
    except Exception:
        return None


def sanitize_and_validate_ohlcv(
    raw_df: pd.DataFrame,
    symbol: str,
    tf: str,
    sym_cfg: Dict[str, Any],
    market_open: bool,
    auditor: ForensicAuditor,
    basis_offset: float = 0.0,
    allow_exchange_delay_sec: float = 0.0,
    reject_excessive_flat_bars: bool = False,
) -> Tuple[Optional[pd.DataFrame], str]:
    if raw_df is None or raw_df.empty:
        return None, "EMPTY_DATAFRAME"

    df = raw_df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]

    if "timestamp" not in df.columns:
        for cand in ("time", "datetime", "date", "epoch"):
            if cand in df.columns:
                if cand == "epoch" or pd.api.types.is_numeric_dtype(df[cand]):
                    num_ts = pd.to_numeric(df[cand], errors="coerce")
                    med_v = num_ts.dropna().median() if not num_ts.dropna().empty else 0.0
                    unit = "ms" if med_v > 1e11 else "s"
                    df["timestamp"] = pd.to_datetime(num_ts, unit=unit, utc=True, errors="coerce")
                else:
                    df["timestamp"] = pd.to_datetime(df[cand], utc=True, errors="coerce")
                break
    else:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")

    if "timestamp" not in df.columns:
        return None, "MISSING_TIMESTAMP_COLUMN"

    for col in ("open", "high", "low", "close"):
        if col not in df.columns:
            return None, f"MISSING_COLUMN_{col.upper()}"
        df[col] = pd.to_numeric(df[col], errors="coerce")

    if "volume" in df.columns:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
    elif "tick_volume" in df.columns:
        df["volume"] = pd.to_numeric(df["tick_volume"], errors="coerce")
    else:
        df["volume"] = np.nan

    df.replace([np.inf, -np.inf], np.nan, inplace=True)
    before_clean = len(df)
    df.dropna(subset=["timestamp", "open", "high", "low", "close"], inplace=True)
    df = df[(df["open"] > 0) & (df["high"] > 0) & (df["low"] > 0) & (df["close"] > 0)]
    df.drop_duplicates(subset=["timestamp"], keep="last", inplace=True)
    df.sort_values("timestamp", inplace=True)
    df.reset_index(drop=True, inplace=True)
    dropped_rows = before_clean - len(df)

    if len(df) < MIN_BARS_REQUIRED[tf]:
        return None, f"INSUFFICIENT_BARS ({len(df)} < {MIN_BARS_REQUIRED[tf]})"

    if abs(basis_offset) > EPS:
        for col in ("open", "high", "low", "close"):
            df[col] = df[col] + basis_offset

    df["high"] = np.maximum(df["high"], np.maximum(df["open"], df["close"]))
    df["low"] = np.minimum(df["low"], np.minimum(df["open"], df["close"]))

    if reject_excessive_flat_bars:
        flat_ratio = float(((df["high"] - df["low"]).tail(100) <= EPS).mean())
        if flat_ratio > 0.15:
            return None, f"EXCESSIVE_FLAT_BARS ({flat_ratio:.0%})"

    tick_size = float(sym_cfg["tick_size"])
    if df["volume"].isna().all() or (df["volume"].fillna(0) <= 0).all():
        bar_range = (df["high"] - df["low"]).abs()
        med_range = max(float(bar_range.median()), tick_size)
        df["volume"] = ((bar_range / med_range) * 150.0 + 50.0).round(2)
    else:
        med_vol = float(df["volume"].dropna().median()) if not df["volume"].dropna().empty else 100.0
        df["volume"] = df["volume"].fillna(max(med_vol, 1.0)).clip(lower=1.0)

    max_jump = float(sym_cfg["max_single_bar_jump_pct"])
    returns = df["close"].pct_change().abs().fillna(0.0)
    bar_ranges = (df["high"] - df["low"]).abs()
    local_med_atr = bar_ranges.rolling(20, min_periods=5).median().shift(1).bfill().clip(lower=tick_size)

    latest_jump = float(returns.iloc[-1])
    latest_range = float(bar_ranges.iloc[-1])
    latest_med = float(local_med_atr.iloc[-1])
    if latest_jump > max_jump and latest_range > 8.5 * latest_med:
        return None, f"ANOMALY_SPIKE_LATEST (jump={latest_jump:.4f}, range={latest_range:.6f})"

    spike_mask = (returns > max_jump) & (bar_ranges > 9.0 * local_med_atr)
    spike_count = int(spike_mask.iloc[:-1].sum())
    if spike_count > 0:
        for idx in np.where(spike_mask.iloc[:-1].values)[0]:
            if idx > 0:
                prev_c = float(df.at[idx - 1, "close"])
                loc_atr = float(local_med_atr.iloc[idx])
                cap = prev_c * (1.0 + max_jump) if df.at[idx, "close"] > prev_c else prev_c * (1.0 - max_jump)
                df.at[idx, "close"] = cap
                df.at[idx, "high"] = min(float(df.at[idx, "high"]), max(float(df.at[idx, "open"]), cap) + 3.0 * loc_atr)
                df.at[idx, "low"] = max(float(df.at[idx, "low"]), min(float(df.at[idx, "open"]), cap) - 3.0 * loc_atr)

    tf_sec = TIMEFRAME_SECONDS[tf]
    last_ts = df["timestamp"].iloc[-1].to_pydatetime()
    age_sec = (utc_now() - last_ts).total_seconds()
    max_stale_sec = (tf_sec * MAX_STALE_MULTIPLIER + 180.0 + allow_exchange_delay_sec) if market_open else MAX_WEEKEND_STALE_SEC
    if age_sec > max_stale_sec:
        return None, f"STALE_TIMESTAMP (age={int(age_sec)}s > max={int(max_stale_sec)}s)"

    tail_closes = df["close"].tail(MAX_IDENTICAL_BARS)
    tail_ranges = (df["high"] - df["low"]).tail(MAX_IDENTICAL_BARS)
    if tail_closes.nunique() == 1 and (tail_ranges <= EPS).all():
        return None, f"STALE_FLATLINE ({MAX_IDENTICAL_BARS}_IDENTICAL_ZERO_RANGE_BARS)"

    if dropped_rows > 0 or spike_count > 0:
        auditor.log(
            "DATA_HYGIENE",
            symbol,
            "ALL",
            tf,
            "SANITIZED",
            "Cleaned bad rows or historical spikes",
            {"dropped_rows": dropped_rows, "sanitized_spikes": spike_count, "bars": len(df)},
        )

    return df, "OK"


def fetch_symbol_timeframes_with_failover(
    symbol: str,
    needed_tfs: List[str],
    sym_cfg: Dict[str, Any],
    market_open: bool,
    auditor: ForensicAuditor,
) -> Tuple[Dict[str, pd.DataFrame], Dict[str, str], Optional[Tuple[float, float]], Dict[str, str]]:
    timeout = float(GLOBAL_CONFIG["http_timeout_sec"])
    frames: Dict[str, pd.DataFrame] = {}
    sources: Dict[str, str] = {}
    tf_errors: Dict[str, str] = {}

    live_bbo: Optional[Tuple[float, float]] = None
    if "swissquote_pair" in sym_cfg:
        base_c, quote_c = sym_cfg["swissquote_pair"]
        live_bbo = _fetch_swissquote_bbo(base_c, quote_c, timeout=8.0)

    for tf in needed_tfs:
        failure_reasons: List[str] = []
        loaded_df: Optional[pd.DataFrame] = None
        loaded_src = "NONE"

        env_url = os.getenv(f"DATA_URL_{symbol}_{tf}", "").strip()
        if not env_url and GLOBAL_CONFIG["public_data_base_url"]:
            env_url = f"{GLOBAL_CONFIG['public_data_base_url']}/{symbol}_{tf}.csv"
        if env_url:
            raw_df = _fetch_custom_http_feed(env_url, timeout)
            if raw_df is not None:
                clean_df, reason = sanitize_and_validate_ohlcv(raw_df, symbol, tf, sym_cfg, market_open, auditor)
                if clean_df is not None:
                    loaded_df, loaded_src = clean_df, "HTTP_CUSTOM"
                else:
                    failure_reasons.append(f"HTTP_CUSTOM:{reason}")

        if loaded_df is None:
            providers: List[Tuple[str, Callable[[], Optional[pd.DataFrame]]]] = []
            if sym_cfg["market_type"] == "CRYPTO_24_7":
                if tf in ("M5", "M15"):
                    providers = [
                        ("BINANCE_VISION", lambda: _fetch_binance_vision_klines(sym_cfg["binance_symbol"], tf, timeout, target_bars=1800)),
                        ("BYBIT", lambda: _fetch_bybit_klines(sym_cfg["bybit_symbol"], tf, timeout, target_bars=1800)),
                        ("OKX", lambda: _fetch_okx_candles(sym_cfg["okx_inst"], tf, timeout, target_bars=1200)),
                        ("KRAKEN", lambda: _fetch_kraken_ohlc(sym_cfg["kraken_pair"], tf, timeout)),
                    ]
                else:
                    providers = [
                        ("KRAKEN", lambda: _fetch_kraken_ohlc(sym_cfg["kraken_pair"], tf, timeout)),
                        ("BINANCE_VISION", lambda: _fetch_binance_vision_klines(sym_cfg["binance_symbol"], tf, timeout, target_bars=1000)),
                        ("BYBIT", lambda: _fetch_bybit_klines(sym_cfg["bybit_symbol"], tf, timeout, target_bars=1000)),
                        ("OKX", lambda: _fetch_okx_candles(sym_cfg["okx_inst"], tf, timeout, target_bars=600)),
                    ]
            elif symbol == "EURUSD":
                providers = [
                    ("YAHOO_FX", lambda: _fetch_yahoo_chart_ohlcv(sym_cfg["yahoo_symbol"], tf, timeout)),
                    ("KRAKEN_FX", lambda: _fetch_kraken_ohlc(sym_cfg["kraken_pair"], tf, timeout)),
                ]
            elif symbol == "XAUUSD":
                providers = [
                    ("YAHOO_GC_SPOT_ADJ", lambda: _fetch_yahoo_chart_ohlcv(sym_cfg["yahoo_symbol"], tf, timeout)),
                ]

            for prov_name, fetcher in providers:
                raw_df = fetcher()
                if raw_df is None:
                    failure_reasons.append(f"{prov_name}:FETCH_FAILED")
                    continue

                basis_adj = 0.0
                exchange_delay = 0.0
                reject_flat = prov_name == "KRAKEN_FX"

                if prov_name == "YAHOO_GC_SPOT_ADJ":
                    if live_bbo is None and market_open:
                        failure_reasons.append(f"{prov_name}:NO_SWISSQUOTE_SPOT_BBO_TO_ANCHOR")
                        continue
                    exchange_delay = 720.0
                    if live_bbo is not None and not raw_df.empty:
                        spot_mid = (live_bbo[0] + live_bbo[1]) * 0.5
                        clean_close = pd.to_numeric(raw_df["close"], errors="coerce").dropna()
                        if not clean_close.empty:
                            last_gc = float(clean_close.iloc[-1])
                            diff = spot_mid - last_gc
                            if abs(diff) > 150.0:
                                failure_reasons.append(f"{prov_name}:BASIS_OUT_OF_RANGE({diff:+.2f})")
                                continue
                            basis_adj = diff

                clean_df, reason = sanitize_and_validate_ohlcv(
                    raw_df,
                    symbol,
                    tf,
                    sym_cfg,
                    market_open,
                    auditor,
                    basis_offset=basis_adj,
                    allow_exchange_delay_sec=exchange_delay,
                    reject_excessive_flat_bars=reject_flat,
                )
                if clean_df is not None:
                    loaded_df, loaded_src = clean_df, prov_name
                    break
                failure_reasons.append(f"{prov_name}:{reason}")

        if loaded_df is None:
            csv_path = Path(GLOBAL_CONFIG["data_dir"]) / f"{symbol}_{tf}.csv"
            if csv_path.exists():
                try:
                    raw_local = pd.read_csv(csv_path)
                    clean_df, reason = sanitize_and_validate_ohlcv(raw_local, symbol, tf, sym_cfg, market_open, auditor)
                    if clean_df is not None:
                        loaded_df, loaded_src = clean_df, "LOCAL_CSV"
                    else:
                        failure_reasons.append(f"LOCAL_CSV:{reason}")
                except Exception as exc:
                    failure_reasons.append(f"LOCAL_CSV:ERR({exc})")

        if loaded_df is None:
            reason_str = "; ".join(failure_reasons) if failure_reasons else "NO_SOURCE_AVAILABLE"
            tf_errors[tf] = reason_str
            auditor.log("DATA_FEED", symbol, "ALL", tf, "DATA_OUTAGE", reason_str)
            continue

        frames[tf] = loaded_df
        sources[tf] = loaded_src

    return frames, sources, live_bbo, tf_errors


# ==============================================================================
# 6. FITUR KUANTITATIF ORTHOGONAL & ALIGNMENT BEBAS LOOK-AHEAD
# ==============================================================================

def _rolling_ols_tstat_log(series: pd.Series, window: int = 20) -> pd.Series:
    vals = np.log(np.maximum(series.to_numpy(dtype=np.float64), EPS))
    n = len(vals)
    tstats = np.zeros(n, dtype=np.float64)
    if n < window:
        return pd.Series(tstats, index=series.index)

    x = np.arange(window, dtype=np.float64)
    xm = x - x.mean()
    sxx = float(np.sum(xm * xm))

    windows = np.lib.stride_tricks.sliding_window_view(vals, window_shape=window)
    y_mean = windows.mean(axis=1, keepdims=True)
    ym = windows - y_mean
    slope = np.sum(ym * xm[None, :], axis=1) / sxx
    intercept = y_mean[:, 0] - slope * x.mean()
    resid = windows - (slope[:, None] * x[None, :] + intercept[:, None])
    rss = np.sum(resid * resid, axis=1)
    se_slope = np.sqrt(np.maximum(rss / max(window - 2, 1), 0.0) / sxx)
    t_arr = slope / (se_slope + EPS)
    tstats[window - 1 :] = t_arr
    return pd.Series(tstats, index=series.index).replace([np.inf, -np.inf], 0.0).fillna(0.0)


def compute_indicators(df: pd.DataFrame, tick_size: float) -> pd.DataFrame:
    out = df.copy()
    close = out["close"]
    high = out["high"]
    low = out["low"]
    open_p = out["open"]
    vol = out["volume"]
    min_atr = max(tick_size * 0.5, EPS)

    out["ema9"] = close.ewm(span=9, adjust=False).mean()
    out["ema21"] = close.ewm(span=21, adjust=False).mean()
    out["ema50"] = close.ewm(span=50, adjust=False).mean()
    out["ema200"] = close.ewm(span=200, adjust=False).mean()

    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    out["atr14"] = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean().clip(lower=min_atr)
    out["atr_rank"] = out["atr14"].rolling(100, min_periods=20).rank(pct=True).fillna(0.5)

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=out.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=out.index)

    tr_smooth = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean().clip(lower=min_atr)
    out["plus_di"] = 100.0 * (plus_dm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / tr_smooth)
    out["minus_di"] = 100.0 * (minus_dm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / tr_smooth)
    dx = 100.0 * ((out["plus_di"] - out["minus_di"]).abs() / (out["plus_di"] + out["minus_di"] + EPS))
    out["adx14"] = dx.ewm(alpha=1.0 / 14.0, adjust=False).mean().fillna(15.0)

    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs = gain / (loss + EPS)
    out["rsi14"] = 100.0 - (100.0 / (1.0 + rs))

    roll_mean = close.rolling(20, min_periods=10).mean()
    roll_std = close.rolling(20, min_periods=10).std(ddof=0)
    out["zscore20"] = ((close - roll_mean) / (roll_std + EPS)).fillna(0.0)

    vol_mean = vol.rolling(20, min_periods=10).mean()
    vol_std = vol.rolling(20, min_periods=10).std(ddof=0)
    out["vol_z20"] = ((vol - vol_mean) / (vol_std + EPS)).fillna(0.0)

    tp = (high + low + close) / 3.0
    out["rvwap24"] = ((tp * vol).rolling(24, min_periods=5).sum() / (vol.rolling(24, min_periods=5).sum() + EPS)).fillna(close)
    out["vwap_dist_atr"] = (close - out["rvwap24"]) / (out["atr14"] + EPS)

    net_move = (close - close.shift(20)).abs()
    path_len = close.diff().abs().rolling(20, min_periods=10).sum()
    out["er20"] = (net_move / (path_len + EPS)).clip(0.0, 1.0).fillna(0.3)

    lr1 = np.log((close / close.shift(1).clip(lower=EPS)).clip(lower=EPS))
    lr4 = np.log((close / close.shift(4).clip(lower=EPS)).clip(lower=EPS))
    v1 = lr1.rolling(40, min_periods=20).var(ddof=1)
    v4 = lr4.rolling(40, min_periods=20).var(ddof=1)
    out["vr4"] = (v4 / (4.0 * v1 + EPS)).clip(0.1, 3.5).fillna(1.0)

    out["slope_tstat20"] = _rolling_ols_tstat_log(close, window=20)

    out["candle_range"] = (high - low).clip(lower=min_atr)
    out["candle_body"] = (close - open_p).abs()
    out["upper_wick"] = (high - np.maximum(open_p, close)).clip(lower=0.0)
    out["lower_wick"] = (np.minimum(open_p, close) - low).clip(lower=0.0)
    out["body_ratio"] = out["candle_body"] / out["candle_range"]

    return out


def analyze_structure_at_index(
    df: pd.DataFrame,
    end_idx: int,
    left: int = 3,
    right: int = 3,
    lookback: int = 75,
) -> Dict[str, Any]:
    start_idx = max(0, end_idx - lookback)
    highs = df["high"].values
    lows = df["low"].values
    closes = df["close"].values

    swing_highs: List[Tuple[int, float]] = []
    swing_lows: List[Tuple[int, float]] = []

    max_center = end_idx - right
    for i in range(start_idx + left, max_center + 1):
        win_h = highs[i - left : i + right + 1]
        win_l = lows[i - left : i + right + 1]
        if highs[i] == np.max(win_h) and np.sum(win_h == highs[i]) == 1:
            swing_highs.append((i, float(highs[i])))
        if lows[i] == np.min(win_l) and np.sum(win_l == lows[i]) == 1:
            swing_lows.append((i, float(lows[i])))

    last_sh = swing_highs[-1][1] if swing_highs else float(np.max(highs[start_idx:end_idx]))
    prev_sh = swing_highs[-2][1] if len(swing_highs) >= 2 else last_sh
    last_sl = swing_lows[-1][1] if swing_lows else float(np.min(lows[start_idx:end_idx]))
    prev_sl = swing_lows[-2][1] if len(swing_lows) >= 2 else last_sl

    cur_close = float(closes[end_idx])
    prev_close = float(closes[max(0, end_idx - 1)])

    prior_bias = "RANGE"
    if len(swing_highs) >= 2 and len(swing_lows) >= 2:
        if last_sh > prev_sh and last_sl >= prev_sl:
            prior_bias = "BULL"
        elif last_sl < prev_sl and last_sh <= prev_sh:
            prior_bias = "BEAR"

    bos = "NONE"
    choch = "NONE"
    fresh_break = False

    if cur_close > last_sh:
        fresh_break = prev_close <= last_sh
        if prior_bias in ("BULL", "RANGE"):
            bos = "BULL_BOS"
        else:
            choch = "BULL_CHOCH"
    elif cur_close < last_sl:
        fresh_break = prev_close >= last_sl
        if prior_bias in ("BEAR", "RANGE"):
            bos = "BEAR_BOS"
        else:
            choch = "BEAR_CHOCH"

    effective_bias = prior_bias
    if bos == "BULL_BOS" or choch == "BULL_CHOCH":
        effective_bias = "BULL"
    elif bos == "BEAR_BOS" or choch == "BEAR_CHOCH":
        effective_bias = "BEAR"

    return {
        "bias": effective_bias,
        "prior_bias": prior_bias,
        "bos": bos,
        "choch": choch,
        "fresh_break": fresh_break,
        "last_swing_high": last_sh,
        "last_swing_low": last_sl,
    }


def evaluate_wick_fakeout(
    df: pd.DataFrame,
    end_idx: int,
    structure: Dict[str, Any],
    candidate_dir: str,
) -> Tuple[int, str]:
    sh = float(structure["last_swing_high"])
    sl = float(structure["last_swing_low"])

    bull_sweep = False
    bear_sweep = False
    for idx in range(max(0, end_idx - 1), end_idx + 1):
        row = df.iloc[idx]
        body = max(float(row["candle_body"]), EPS)
        if float(row["low"]) < sl and float(row["close"]) > sl and float(row["lower_wick"]) > 1.30 * body:
            bull_sweep = True
        if float(row["high"]) > sh and float(row["close"]) < sh and float(row["upper_wick"]) > 1.30 * body:
            bear_sweep = True

    if candidate_dir == "BUY":
        if bull_sweep and not bear_sweep:
            return 6, "BULL_SWEEP_CONFIRMED"
        if bear_sweep:
            return -12, "BEAR_TRAP_WICK_WARNING"
    elif candidate_dir == "SELL":
        if bear_sweep and not bull_sweep:
            return 6, "BEAR_SWEEP_CONFIRMED"
        if bull_sweep:
            return -12, "BULL_TRAP_WICK_WARNING"
    return 0, "NEUTRAL_WICK"


def classify_regime(row: pd.Series) -> str:
    adx = float(row["adx14"])
    atr = float(row["atr14"])
    atr_rank = float(row["atr_rank"])
    c_range = float(row["candle_range"])
    er20 = float(row["er20"])
    vr4 = float(row["vr4"])
    tstat = abs(float(row["slope_tstat20"]))

    if atr_rank > 0.95 or c_range > 3.3 * atr:
        return "HIGH_VOL_SPIKE"
    if (er20 < 0.20 and vr4 < 0.85) or (adx < 16.0 and tstat < 1.3):
        return "CHOPPY"
    if atr_rank > 0.62 and er20 >= 0.30 and vr4 >= 1.05 and tstat >= 2.0:
        return "BREAKOUT"
    if adx >= 18.0 and er20 >= 0.25 and tstat >= 1.8:
        return "TREND"
    return "RANGE"


def get_closed_bar_index(df: pd.DataFrame, tf: str) -> int:
    if len(df) < 3:
        return len(df) - 1
    tf_sec = TIMEFRAME_SECONDS[tf]
    last_ts = df["timestamp"].iloc[-1].to_pydatetime()
    if (utc_now() - last_ts).total_seconds() < tf_sec - 5:
        return len(df) - 2
    return len(df) - 1


def classify_row_bias(row: pd.Series) -> str:
    ema21 = float(row["ema21"])
    ema50 = float(row["ema50"])
    close_p = float(row["close"])
    atr = float(row["atr14"])
    tstat = float(row["slope_tstat20"])
    sep = (ema21 - ema50) / max(atr, EPS)
    if (sep > 0.18 and close_p > ema50) or (tstat >= 2.2 and close_p > ema21):
        return "BULL"
    if (sep < -0.18 and close_p < ema50) or (tstat <= -2.2 and close_p < ema21):
        return "BEAR"
    return "RANGE"


def get_closed_context_pos(
    ctx_ts_ns: np.ndarray,
    primary_open_ts: pd.Timestamp,
    primary_tf: str,
    context_tf: str,
) -> int:
    cutoff_open_ns = (
        primary_open_ts.value
        + (TIMEFRAME_SECONDS[primary_tf] - TIMEFRAME_SECONDS[context_tf]) * 1_000_000_000
    )
    return int(np.searchsorted(ctx_ts_ns, cutoff_open_ns, side="right")) - 1


def get_tf_bias_non_leaking(
    df: pd.DataFrame,
    primary_open_ts: pd.Timestamp,
    primary_tf: str,
    context_tf: str,
) -> str:
    ts_ns = df["timestamp"].astype("int64").to_numpy()
    idx = get_closed_context_pos(ts_ns, primary_open_ts, primary_tf, context_tf)
    if idx < 30:
        return "RANGE"
    row = df.iloc[idx]
    row_bias = classify_row_bias(row)
    struct = analyze_structure_at_index(df, idx)
    if row_bias == "BULL" and struct["bias"] in ("BULL", "RANGE"):
        return "BULL"
    if row_bias == "BEAR" and struct["bias"] in ("BEAR", "RANGE"):
        return "BEAR"
    if row_bias == "RANGE" and struct["bias"] in ("BULL", "BEAR"):
        return struct["bias"]
    return "RANGE"
# ==============================================================================
# 7. MESIN EVALUASI SINYAL KUANTITATIF ORTHOGONAL
# ==============================================================================

def evaluate_setup_at_index(
    primary_df: pd.DataFrame,
    end_idx: int,
    context_bias: str,
    macro_bias: Optional[str],
    sym_cfg: Dict[str, Any],
    mode_cfg: Dict[str, Any],
    sl_mult_override: Optional[float] = None,
    tp1_rr_override: Optional[float] = None,
    min_score_override: Optional[int] = None,
    live_spread_override: Optional[float] = None,
) -> Dict[str, Any]:
    row = primary_df.iloc[end_idx]
    regime = classify_regime(row)
    adx = float(row["adx14"])
    plus_di = float(row["plus_di"])
    minus_di = float(row["minus_di"])
    rsi = float(row["rsi14"])
    zscore = float(row["zscore20"])
    vol_z = float(row["vol_z20"])
    vwap_dist_atr = float(row["vwap_dist_atr"])
    er20 = float(row["er20"])
    vr4 = float(row["vr4"])
    tstat = float(row["slope_tstat20"])
    atr = float(row["atr14"])
    ema9 = float(row["ema9"])
    ema21 = float(row["ema21"])
    ema50 = float(row["ema50"])
    close_p = float(row["close"])
    open_p = float(row["open"])
    body_ratio = float(row["body_ratio"])

    min_score = int(min_score_override if min_score_override is not None else mode_cfg["min_score"])
    sl_mult = float(sl_mult_override if sl_mult_override is not None else mode_cfg["sl_atr_mult"])
    max_sl_mult = float(mode_cfg["max_sl_atr_mult"])
    tp_rr = mode_cfg["tp_rr"]
    if tp1_rr_override is not None:
        tp_rr = (float(tp1_rr_override), float(tp1_rr_override) + 0.85, float(tp1_rr_override) + 1.85)

    if regime in ("CHOPPY", "HIGH_VOL_SPIKE"):
        return {"decision": "NO_SIGNAL", "reason": f"REGIME_FILTER ({regime}, ER={er20:.2f})", "regime": regime, "score": 0, "zscore": zscore, "er": er20}

    if adx < float(mode_cfg["min_adx"]) and abs(tstat) < 2.2:
        return {"decision": "NO_SIGNAL", "reason": f"WEAK_TREND (ADX={adx:.1f}, t={tstat:+.1f})", "regime": regime, "score": 0, "zscore": zscore, "er": er20}

    if er20 < float(mode_cfg["min_er"]) and vr4 < 0.90:
        return {"decision": "NO_SIGNAL", "reason": f"LOW_EFFICIENCY (ER={er20:.2f}, VR4={vr4:.2f})", "regime": regime, "score": 0, "zscore": zscore, "er": er20}

    struct = analyze_structure_at_index(primary_df, end_idx)
    best_eval: Optional[Dict[str, Any]] = None

    for direction in ("BUY", "SELL"):
        score = 0
        reasons: List[str] = []

        if direction == "BUY":
            if tstat >= 2.2 and ema9 > ema21 > ema50 and close_p > ema21:
                score += 22
            elif tstat >= 1.5 and ema9 > ema21 and close_p > ema21:
                score += 15
            elif close_p > ema50 and tstat > 0.5:
                score += 8
            else:
                reasons.append(f"DRIFT_NOT_BULL(t={tstat:+.1f})")
        else:
            if tstat <= -2.2 and ema9 < ema21 < ema50 and close_p < ema21:
                score += 22
            elif tstat <= -1.5 and ema9 < ema21 and close_p < ema21:
                score += 15
            elif close_p < ema50 and tstat < -0.5:
                score += 8
            else:
                reasons.append(f"DRIFT_NOT_BEAR(t={tstat:+.1f})")

        if direction == "BUY":
            if (struct["bos"] == "BULL_BOS" or struct["choch"] == "BULL_CHOCH") and struct["fresh_break"]:
                score += 20
            elif struct["bos"] == "BULL_BOS" or struct["choch"] == "BULL_CHOCH":
                score += 16
            elif struct["bias"] == "BULL":
                score += 14
            elif struct["bias"] == "RANGE":
                score += 7
            else:
                reasons.append("STRUCT_BEAR")
        else:
            if (struct["bos"] == "BEAR_BOS" or struct["choch"] == "BEAR_CHOCH") and struct["fresh_break"]:
                score += 20
            elif struct["bos"] == "BEAR_BOS" or struct["choch"] == "BEAR_CHOCH":
                score += 16
            elif struct["bias"] == "BEAR":
                score += 14
            elif struct["bias"] == "RANGE":
                score += 7
            else:
                reasons.append("STRUCT_BULL")

        mtf_conflict = False
        if direction == "BUY":
            if context_bias == "BEAR" or macro_bias == "BEAR":
                mtf_conflict = True
                reasons.append(f"MTF_CONFLICT(ctx={context_bias},mac={macro_bias})")
            else:
                if macro_bias is None:
                    score += 18 if context_bias == "BULL" else 10
                else:
                    score += 10 if context_bias == "BULL" else 6
                    score += 8 if macro_bias == "BULL" else 4
        else:
            if context_bias == "BULL" or macro_bias == "BULL":
                mtf_conflict = True
                reasons.append(f"MTF_CONFLICT(ctx={context_bias},mac={macro_bias})")
            else:
                if macro_bias is None:
                    score += 18 if context_bias == "BEAR" else 10
                else:
                    score += 10 if context_bias == "BEAR" else 6
                    score += 8 if macro_bias == "BEAR" else 4

        if er20 >= 0.35:
            score += 8
        elif er20 >= 0.24:
            score += 5
        if vr4 >= 1.05:
            score += 6
        elif vr4 >= 0.90:
            score += 3

        vwap_stretched = False
        vwap_cap = float(mode_cfg["vwap_atr_cap"])
        if direction == "BUY":
            if vwap_dist_atr > vwap_cap:
                vwap_stretched = True
                reasons.append(f"STRETCHED_ABOVE_VWAP({vwap_dist_atr:+.2f}ATR)")
            elif -0.40 <= vwap_dist_atr <= 1.35:
                score += 5
            if plus_di > minus_di and 44.0 <= rsi <= 72.0:
                score += 5
            elif plus_di > minus_di and 38.0 <= rsi <= 78.0:
                score += 3
            else:
                reasons.append(f"MOM_WEAK(RSI={rsi:.1f})")
            if close_p > open_p and body_ratio >= 0.34:
                score += 4
        else:
            if vwap_dist_atr < -vwap_cap:
                vwap_stretched = True
                reasons.append(f"STRETCHED_BELOW_VWAP({vwap_dist_atr:+.2f}ATR)")
            elif -1.35 <= vwap_dist_atr <= 0.40:
                score += 5
            if minus_di > plus_di and 28.0 <= rsi <= 56.0:
                score += 5
            elif minus_di > plus_di and 20.0 <= rsi <= 62.0:
                score += 3
            else:
                reasons.append(f"MOM_WEAK(RSI={rsi:.1f})")
            if close_p < open_p and body_ratio >= 0.34:
                score += 4

        z_cap = float(mode_cfg["zscore_entry_cap"])
        z_overextended = False
        if direction == "BUY":
            if -0.55 <= zscore <= 1.75:
                score += 7
            elif zscore > z_cap:
                z_overextended = True
                reasons.append(f"ZSCORE_OVEREXTENDED({zscore:+.2f})")
        else:
            if -1.75 <= zscore <= 0.55:
                score += 7
            elif zscore < -z_cap:
                z_overextended = True
                reasons.append(f"ZSCORE_OVEREXTENDED({zscore:+.2f})")

        if vol_z >= 0.25:
            score += 5
        elif vol_z >= -0.35:
            score += 3

        wick_pts, wick_tag = evaluate_wick_fakeout(primary_df, end_idx, struct, direction)
        score = max(0, min(100, score + wick_pts))

        eval_obj = {
            "direction": direction,
            "score": int(score),
            "mtf_conflict": mtf_conflict,
            "z_overextended": z_overextended,
            "vwap_stretched": vwap_stretched,
            "wick_tag": wick_tag,
            "reasons": reasons,
        }
        if best_eval is None or eval_obj["score"] > best_eval["score"]:
            best_eval = eval_obj

    assert best_eval is not None
    direction = best_eval["direction"]
    score = best_eval["score"]

    if best_eval["mtf_conflict"] or best_eval["z_overextended"] or best_eval["vwap_stretched"]:
        return {"decision": "NO_SIGNAL", "reason": "; ".join(best_eval["reasons"]), "regime": regime, "score": score, "zscore": zscore, "er": er20}

    if score < min_score:
        return {
            "decision": "NO_SIGNAL",
            "reason": f"SCORE_BELOW_THRESHOLD ({score} < {min_score}; {', '.join(best_eval['reasons']) or 'CONFLUENCE_LOW'})",
            "regime": regime,
            "score": score,
            "zscore": zscore,
            "er": er20,
        }

    digits = int(sym_cfg["digits"])
    tick_size = float(sym_cfg["tick_size"])
    default_spread = float(sym_cfg["spread_points"]) * tick_size
    spread_price = max(default_spread, live_spread_override) if live_spread_override else default_spread
    slippage_price = float(sym_cfg["slippage_points"]) * tick_size
    min_stop_dist = max(float(sym_cfg["min_stop_ticks"]) * tick_size, spread_price * 2.5)

    base_sl_dist = max(atr * sl_mult, min_stop_dist)
    max_sl_dist = max(atr * max_sl_mult, min_stop_dist * 1.4)
    entry = round_to_tick(close_p, tick_size, digits)

    if direction == "BUY":
        struct_dist = (entry - float(struct["last_swing_low"])) + (0.25 * atr)
    else:
        struct_dist = (float(struct["last_swing_high"]) - entry) + (0.25 * atr)

    if struct_dist > max_sl_dist * 1.15:
        return {
            "decision": "NO_SIGNAL",
            "reason": f"STRUCTURAL_SL_TOO_WIDE ({format_price(struct_dist, digits)} > {format_price(max_sl_dist, digits)})",
            "regime": regime,
            "score": score,
            "zscore": zscore,
            "er": er20,
        }

    if 0.90 * base_sl_dist <= struct_dist <= max_sl_dist:
        raw_sl_dist = max(base_sl_dist, struct_dist)
    else:
        raw_sl_dist = min(max_sl_dist, max(base_sl_dist, struct_dist)) if struct_dist > max_sl_dist else base_sl_dist

    if spread_price / max(raw_sl_dist, EPS) > float(sym_cfg["max_spread_to_sl_ratio"]):
        return {
            "decision": "NO_SIGNAL",
            "reason": f"SPREAD_TO_SL_TOO_HIGH ({format_price(spread_price, digits)}/{format_price(raw_sl_dist, digits)})",
            "regime": regime,
            "score": score,
            "zscore": zscore,
            "er": er20,
        }

    zone_half = min(
        atr * float(mode_cfg["entry_zone_atr_mult"]),
        entry * float(mode_cfg["entry_zone_max_pct"]),
    )
    zone_half = max(zone_half, tick_size * 10.0)
    entry_min = round_to_tick(entry - zone_half, tick_size, digits)
    entry_max = round_to_tick(entry + zone_half, tick_size, digits)

    if direction == "BUY":
        sl = round_to_tick(entry - raw_sl_dist, tick_size, digits)
        risk_dist = entry - sl
        tp1 = round_to_tick(entry + risk_dist * tp_rr[0], tick_size, digits)
        tp2 = round_to_tick(entry + risk_dist * tp_rr[1], tick_size, digits)
        tp3 = round_to_tick(entry + risk_dist * tp_rr[2], tick_size, digits)
    else:
        sl = round_to_tick(entry + raw_sl_dist, tick_size, digits)
        risk_dist = sl - entry
        tp1 = round_to_tick(entry - risk_dist * tp_rr[0], tick_size, digits)
        tp2 = round_to_tick(entry - risk_dist * tp_rr[1], tick_size, digits)
        tp3 = round_to_tick(entry - risk_dist * tp_rr[2], tick_size, digits)

    ok_order, order_reason = validate_price_order(direction, entry, sl, tp1, tp2, tp3, min_stop_dist)
    if not ok_order:
        return {"decision": "NO_SIGNAL", "reason": f"INVALID_PRICE_ORDER ({order_reason})", "regime": regime, "score": score, "zscore": zscore, "er": er20}

    lot, risk_usd, risk_pct_actual, margin_usd, ok_risk, risk_reason = calculate_lot_and_risk(
        entry,
        sl,
        sym_cfg,
        GLOBAL_CONFIG["account_balance_usd"],
        GLOBAL_CONFIG["risk_per_trade_pct"],
    )
    if not ok_risk:
        return {"decision": "NO_SIGNAL", "reason": risk_reason, "regime": regime, "score": score, "zscore": zscore, "er": er20}

    tp_weights = compute_discrete_tp_weights(lot, mode_cfg["tp_weights"])

    return {
        "decision": direction,
        "reason": f"VALID_SETUP ({best_eval['wick_tag']})",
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
        "risk_pct": risk_pct_actual,
        "margin_usd": margin_usd,
        "score": score,
        "regime": regime,
        "zscore": round(zscore, 2),
        "er": round(er20, 2),
        "vr4": round(vr4, 2),
        "tstat": round(tstat, 2),
        "spread_price": round(spread_price, digits),
        "slippage_price": round(slippage_price, digits),
        "wick_tag": best_eval["wick_tag"],
    }


# ==============================================================================
# 8. BACKTEST BEBAS LOOK-AHEAD, FILTER SESI, LOT DISKRIT & DUAL-FOLD OOS GATE
# ==============================================================================

def simulate_backtest(
    primary_df: pd.DataFrame,
    context_df: pd.DataFrame,
    macro_df: Optional[pd.DataFrame],
    start_idx: int,
    end_idx: int,
    sym_cfg: Dict[str, Any],
    mode_cfg: Dict[str, Any],
    sl_mult: float,
    tp1_rr: float,
    min_score: int,
) -> Dict[str, Any]:
    tick_size = float(sym_cfg["tick_size"])
    spread_price = float(sym_cfg["spread_points"]) * tick_size
    slippage_price = float(sym_cfg["slippage_points"]) * tick_size
    cost_half = (spread_price * 0.5) + slippage_price

    p_tf = mode_cfg["primary_tf"]
    c_tf = mode_cfg["context_tf"]
    m_tf = mode_cfg["macro_tf"]
    market_type = sym_cfg["market_type"]
    mode_label = mode_cfg["label"]

    ctx_ts_ns = context_df["timestamp"].astype("int64").to_numpy()
    mac_ts_ns = macro_df["timestamp"].astype("int64").to_numpy() if (macro_df is not None and m_tf is not None) else None

    equity = 1.0
    equity_curve: List[float] = [1.0]
    trade_r_list: List[float] = []
    peak = 1.0
    max_dd = 0.0

    i = max(start_idx, 60)
    cooldown_bars = int(mode_cfg["cooldown_bars"])
    max_hold_bars = int(mode_cfg["max_hold_bars"])

    while i < end_idx - 2:
        bar_ts = primary_df["timestamp"].iloc[i]
        if not is_scalp_session_liquid(market_type, mode_label, bar_ts.to_pydatetime()):
            i += 1
            continue

        ctx_pos = get_closed_context_pos(ctx_ts_ns, bar_ts, p_tf, c_tf)
        if ctx_pos < 30:
            i += 1
            continue

        ctx_bias = classify_row_bias(context_df.iloc[ctx_pos])
        mac_bias: Optional[str] = None
        if mac_ts_ns is not None and macro_df is not None and m_tf is not None:
            mac_pos = get_closed_context_pos(mac_ts_ns, bar_ts, p_tf, m_tf)
            if mac_pos < 30:
                i += 1
                continue
            mac_bias = classify_row_bias(macro_df.iloc[mac_pos])

        sig = evaluate_setup_at_index(
            primary_df,
            i,
            ctx_bias,
            mac_bias,
            sym_cfg,
            mode_cfg,
            sl_mult_override=sl_mult,
            tp1_rr_override=tp1_rr,
            min_score_override=min_score,
        )
        if sig["decision"] == "NO_SIGNAL":
            i += 1
            continue

        direction = sig["direction"]
        next_open = float(primary_df["open"].iloc[i + 1])
        if not (sig["entry_min"] <= next_open <= sig["entry_max"]):
            i += 1
            continue

        fill_entry = next_open + cost_half if direction == "BUY" else next_open - cost_half
        sl = float(sig["sl"])
        tp1 = float(sig["tp1"])
        tp2 = float(sig["tp2"])
        tp3 = float(sig["tp3"])
        risk_dist = abs(fill_entry - sl)
        if risk_dist <= EPS:
            i += 1
            continue

        tp_weights = sig["tp_weights"]
        is_single_lot = sig["lot"] <= 0.015
        rem_weight = 1.0
        realized_r = 0.0
        hit_tp1 = False
        hit_tp2 = False
        active_sl = sl
        exit_bar = min(end_idx - 1, i + max_hold_bars)

        be_trigger_1r = (fill_entry + 1.00 * risk_dist) if direction == "BUY" else (fill_entry - 1.00 * risk_dist)

        for j in range(i + 1, min(end_idx, i + max_hold_bars + 1)):
            h = float(primary_df["high"].iloc[j])
            l = float(primary_df["low"].iloc[j])
            c = float(primary_df["close"].iloc[j])

            if is_single_lot:
                # 0.01 lot: tutup 100% di TP2 (persis sesuai sinyal Telegram), SL trail -0.25R @ 1R -> BE @ TP1
                if direction == "BUY":
                    if l <= active_sl:
                        exit_p = active_sl - cost_half
                        realized_r = (exit_p - fill_entry) / risk_dist
                        exit_bar = j
                        break
                    if h >= tp2:
                        realized_r = (tp2 - cost_half - fill_entry) / risk_dist
                        exit_bar = j
                        break
                    if h >= tp1:
                        active_sl = max(active_sl, fill_entry + cost_half)
                    elif h >= be_trigger_1r:
                        active_sl = max(active_sl, fill_entry - 0.25 * risk_dist)
                else:
                    if h >= active_sl:
                        exit_p = active_sl + cost_half
                        realized_r = (fill_entry - exit_p) / risk_dist
                        exit_bar = j
                        break
                    if l <= tp2:
                        realized_r = (fill_entry - (tp2 + cost_half)) / risk_dist
                        exit_bar = j
                        break
                    if l <= tp1:
                        active_sl = min(active_sl, fill_entry - cost_half)
                    elif l <= be_trigger_1r:
                        active_sl = min(active_sl, fill_entry + 0.25 * risk_dist)

                if j == min(end_idx - 1, i + max_hold_bars):
                    realized_r = ((c - cost_half - fill_entry) / risk_dist) if direction == "BUY" else ((fill_entry - (c + cost_half)) / risk_dist)
                    exit_bar = j
                continue

            if direction == "BUY":
                if l <= active_sl:
                    exit_p = active_sl - cost_half
                    realized_r += rem_weight * ((exit_p - fill_entry) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
                    break
                if not hit_tp1 and h >= tp1:
                    hit_tp1 = True
                    w1 = tp_weights[0]
                    if w1 > 0:
                        realized_r += w1 * ((tp1 - cost_half - fill_entry) / risk_dist)
                        rem_weight -= w1
                    active_sl = max(active_sl, fill_entry + cost_half)
                if not hit_tp2 and h >= tp2 and rem_weight > EPS:
                    hit_tp2 = True
                    w2 = min(rem_weight, tp_weights[1])
                    if w2 > 0:
                        realized_r += w2 * ((tp2 - cost_half - fill_entry) / risk_dist)
                        rem_weight -= w2
                    active_sl = max(active_sl, tp1)
                    if rem_weight <= EPS:
                        exit_bar = j
                        break
                if h >= tp3 and rem_weight > EPS:
                    realized_r += rem_weight * ((tp3 - cost_half - fill_entry) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
                    break
                if j == min(end_idx - 1, i + max_hold_bars) and rem_weight > EPS:
                    realized_r += rem_weight * ((c - cost_half - fill_entry) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
            else:
                if h >= active_sl:
                    exit_p = active_sl + cost_half
                    realized_r += rem_weight * ((fill_entry - exit_p) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
                    break
                if not hit_tp1 and l <= tp1:
                    hit_tp1 = True
                    w1 = tp_weights[0]
                    if w1 > 0:
                        realized_r += w1 * ((fill_entry - (tp1 + cost_half)) / risk_dist)
                        rem_weight -= w1
                    active_sl = min(active_sl, fill_entry - cost_half)
                if not hit_tp2 and l <= tp2 and rem_weight > EPS:
                    hit_tp2 = True
                    w2 = min(rem_weight, tp_weights[1])
                    if w2 > 0:
                        realized_r += w2 * ((fill_entry - (tp2 + cost_half)) / risk_dist)
                        rem_weight -= w2
                    active_sl = min(active_sl, tp1)
                    if rem_weight <= EPS:
                        exit_bar = j
                        break
                if l <= tp3 and rem_weight > EPS:
                    realized_r += rem_weight * ((fill_entry - (tp3 + cost_half)) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
                    break
                if j == min(end_idx - 1, i + max_hold_bars) and rem_weight > EPS:
                    realized_r += rem_weight * ((fill_entry - (c + cost_half)) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j

        risk_frac = float(sig["risk_pct"]) / 100.0
        equity *= max(0.05, 1.0 + realized_r * risk_frac)
        equity_curve.append(equity)
        trade_r_list.append(realized_r)
        peak = max(peak, equity)
        dd = (peak - equity) / max(peak, EPS)
        max_dd = max(max_dd, dd)

        i = exit_bar + cooldown_bars

    trades = len(trade_r_list)
    wins = sum(1 for r in trade_r_list if r > 0)
    gross_win = sum(r for r in trade_r_list if r > 0)
    gross_loss = abs(sum(r for r in trade_r_list if r < 0))
    pf = gross_win / gross_loss if gross_loss > EPS else (3.0 if gross_win > 0 else 0.0)
    expectancy_r = float(np.mean(trade_r_list)) if trades > 0 else 0.0
    std_r = float(np.std(trade_r_list, ddof=1)) if trades > 1 else 0.0
    t_stat_r = (expectancy_r / (std_r / math.sqrt(trades) + EPS)) if trades > 1 else 0.0
    win_rate = (wins / trades) * 100.0 if trades > 0 else 0.0
    net_ret_pct = (equity - 1.0) * 100.0

    return {
        "trades": trades,
        "wins": wins,
        "win_rate_pct": round(win_rate, 1),
        "profit_factor": round(pf, 2),
        "expectancy_r": round(expectancy_r, 3),
        "t_stat_r": round(t_stat_r, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "net_return_pct": round(net_ret_pct, 2),
        "equity_curve": equity_curve,
    }


def optimize_and_validate(
    symbol: str,
    mode: str,
    primary_df: pd.DataFrame,
    context_df: pd.DataFrame,
    macro_df: Optional[pd.DataFrame],
    sym_cfg: Dict[str, Any],
    mode_cfg: Dict[str, Any],
    auditor: ForensicAuditor,
) -> Dict[str, Any]:
    max_bars = int(GLOBAL_CONFIG["max_bt_bars"])
    bt_primary = primary_df.tail(max_bars).reset_index(drop=True) if len(primary_df) > max_bars else primary_df

    n = len(bt_primary)
    split_idx = max(100, int(n * GLOBAL_CONFIG["is_split_ratio"]))
    split_idx = min(split_idx, n - 40)
    oos_mid_idx = split_idx + max(20, (n - split_idx) // 2)

    default_params = {
        "sl_mult": float(mode_cfg["sl_atr_mult"]),
        "tp1_rr": float(mode_cfg["tp_rr"][0]),
        "min_score": int(mode_cfg["min_score"]),
    }

    best_params = dict(default_params)
    best_is_res = simulate_backtest(
        bt_primary, context_df, macro_df, 60, split_idx, sym_cfg, mode_cfg,
        best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"],
    )

    if GLOBAL_CONFIG["enable_grid_search"]:
        grid_records: List[Tuple[Tuple[int, int, int], Dict[str, float], Dict[str, Any], float]] = []
        sl_list = mode_cfg["grid_sl_mults"]
        tp_list = mode_cfg["grid_tp1_rrs"]
        sc_list = mode_cfg["grid_min_scores"]

        for i_sl, sl_m in enumerate(sl_list):
            for i_tp, tp1_r in enumerate(tp_list):
                for i_sc, sc_min in enumerate(sc_list):
                    res = simulate_backtest(
                        bt_primary, context_df, macro_df, 60, split_idx, sym_cfg, mode_cfg,
                        float(sl_m), float(tp1_r), int(sc_min),
                    )
                    min_tr = int(GLOBAL_CONFIG["min_is_trades"])
                    sample_penalty = 0.0 if res["trades"] >= min_tr else (min_tr - res["trades"]) * 4.5
                    dd_penalty = res["max_drawdown_pct"] * 1.65
                    pf_capped = min(res["profit_factor"], 3.2)
                    raw_obj = (
                        (res["expectancy_r"] * 22.0)
                        + (res["t_stat_r"] * 3.2)
                        + (pf_capped * 7.0)
                        + (res["net_return_pct"] * 0.28)
                        - dd_penalty
                        - sample_penalty
                    )
                    grid_records.append(
                        ((i_sl, i_tp, i_sc), {"sl_mult": float(sl_m), "tp1_rr": float(tp1_r), "min_score": int(sc_min)}, res, raw_obj)
                    )

        obj_map = {k: obj for k, _, _, obj in grid_records}
        best_plateau_obj = -1e9
        for (i_sl, i_tp, i_sc), params, res, raw_obj in grid_records:
            nbrs = [
                obj_map[(a, b, c)]
                for (a, b, c) in obj_map
                if abs(a - i_sl) + abs(b - i_tp) + abs(c - i_sc) == 1
            ]
            nbr_mean = float(np.mean(nbrs)) if nbrs else raw_obj
            plateau_obj = 0.70 * raw_obj + 0.30 * nbr_mean
            if plateau_obj > best_plateau_obj:
                best_plateau_obj = plateau_obj
                best_is_res = res
                best_params = params

    oos_res = simulate_backtest(
        bt_primary, context_df, macro_df, split_idx, n, sym_cfg, mode_cfg,
        best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"],
    )
    oos_f1 = simulate_backtest(
        bt_primary, context_df, macro_df, split_idx, oos_mid_idx, sym_cfg, mode_cfg,
        best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"],
    )
    oos_f2 = simulate_backtest(
        bt_primary, context_df, macro_df, oos_mid_idx, n, sym_cfg, mode_cfg,
        best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"],
    )

        min_oos_tr = int(
        GLOBAL_CONFIG["min_oos_trades_scalp"]
        if mode == "SCALP"
        else GLOBAL_CONFIG["min_oos_trades_swing"]
    )

    # Fold gate adaptif — trade count aware
    min_fold_tr = int(GLOBAL_CONFIG["min_fold_trades_for_gate"])
    max_neg_r = float(GLOBAL_CONFIG["max_fold_negative_r"])

    def _fold_ok(fold_res: Dict[str, Any]) -> Tuple[bool, str]:
        tr = int(fold_res.get("trades", 0))
        e_r = float(fold_res.get("expectancy_r", 0.0))
        if tr == 0:
            return True, "EMPTY"
        if tr < min_fold_tr:
            return True, f"SKIP(TR={tr}<{min_fold_tr})"
        if e_r <= max_neg_r:
            return False, f"COLLAPSE(E={e_r:+.2f}R<= {max_neg_r:+.2f}R,TR={tr})"
        return True, "OK"

    f1_ok, f1_tag = _fold_ok(oos_f1)
    f2_ok, f2_tag = _fold_ok(oos_f2)
    folds_non_collapsing = f1_ok and f2_ok

    # IS trade gate — HARD enforce
    min_is_tr = int(GLOBAL_CONFIG["min_is_trades"])
    is_tr_ok = best_is_res["trades"] >= min_is_tr
    is_pf_ok = best_is_res["profit_factor"] >= float(GLOBAL_CONFIG["min_is_profit_factor"])
    is_viable = is_tr_ok and is_pf_ok

    # OOS gates — explicit breakdown
    oos_tr_ok = oos_res["trades"] >= min_oos_tr
    oos_pf_ok = oos_res["profit_factor"] >= float(GLOBAL_CONFIG["min_oos_profit_factor"])
    oos_e_ok = oos_res["expectancy_r"] >= float(GLOBAL_CONFIG["min_oos_expectancy_r"])

    is_healthy = is_viable and oos_tr_ok and oos_pf_ok and oos_e_ok and folds_non_collapsing

    failures: List[str] = []
    if not is_tr_ok:
        failures.append(f"IS_TRADES_LOW({best_is_res['trades']}<{min_is_tr})")
    if not is_pf_ok:
        failures.append(f"IS_PF_LOW({best_is_res['profit_factor']:.2f}<{GLOBAL_CONFIG['min_is_profit_factor']:.2f})")
    if not oos_tr_ok:
        failures.append(f"OOS_TRADES_LOW({oos_res['trades']}<{min_oos_tr})")
    if not oos_pf_ok:
        failures.append(f"OOS_PF_LOW({oos_res['profit_factor']:.2f}<{GLOBAL_CONFIG['min_oos_profit_factor']:.2f})")
    if not oos_e_ok:
        failures.append(f"OOS_E_LOW({oos_res['expectancy_r']:+.3f}<{GLOBAL_CONFIG['min_oos_expectancy_r']:+.2f})")
    if not f1_ok:
        failures.append(f"FOLD1_FAIL({f1_tag})")
    if not f2_ok:
        failures.append(f"FOLD2_FAIL({f2_tag})")

    gate_reason = "PASS" if not failures else " | ".join(failures)
    audit_status = "VALIDATED_OOS" if is_healthy else "OOS_EDGE_UNPROVEN"

    auditor.log(
        "BACKTEST_VALIDATION",
        symbol,
        mode,
        mode_cfg["primary_tf"],
        audit_status,
        f"IS={best_is_res['trades']}t(PF:{best_is_res['profit_factor']:.2f}) | "
        f"OOS={oos_res['trades']}t(PF:{oos_res['profit_factor']:.2f}, E:{oos_res['expectancy_r']:+.3f}R) | "
        f"F1({oos_f1['trades']}t):{oos_f1['expectancy_r']:+.2f}R[{f1_tag}] "
        f"F2({oos_f2['trades']}t):{oos_f2['expectancy_r']:+.2f}R[{f2_tag}] | "
        f"gate={'PASS' if is_healthy else gate_reason}",
        {
            "best_params": best_params,
            "in_sample": {k: v for k, v in best_is_res.items() if k != "equity_curve"},
            "out_of_sample": {k: v for k, v in oos_res.items() if k != "equity_curve"},
            "oos_fold_1": {k: v for k, v in oos_f1.items() if k != "equity_curve"},
            "oos_fold_2": {k: v for k, v in oos_f2.items() if k != "equity_curve"},
            "gate_reason": gate_reason,
        },
    )

    # Flag IS/OOS divergence
    is_oos_divergent = (
        best_is_res["profit_factor"] < float(GLOBAL_CONFIG["is_oos_divergence_pf_low"])
        and oos_res["profit_factor"] > float(GLOBAL_CONFIG["is_oos_divergence_pf_high"])
        and oos_res["trades"] >= min_oos_tr
    ) or (
        best_is_res["profit_factor"] > float(GLOBAL_CONFIG["is_oos_divergence_pf_high"])
        and oos_res["profit_factor"] < float(GLOBAL_CONFIG["is_oos_divergence_pf_low"])
    )
    if is_oos_divergent:
        auditor.log(
            "REGIME_CHECK",
            symbol,
            mode,
            mode_cfg["primary_tf"],
            "WARN_DIVERGENCE",
            f"IS/OOS divergence: IS PF={best_is_res['profit_factor']:.2f} vs "
            f"OOS PF={oos_res['profit_factor']:.2f} — possible regime shift or data snooping",
            {
                "is_pf": best_is_res["profit_factor"],
                "oos_pf": oos_res["profit_factor"],
                "is_trades": best_is_res["trades"],
                "oos_trades": oos_res["trades"],
            },
        )

    return {
        "symbol": symbol,
        "mode": mode,
        "best_params": best_params,
        "is": best_is_res,
        "oos": oos_res,
        "oos_f1": oos_f1,
        "oos_f2": oos_f2,
        "oos_healthy": is_healthy,
        "gate_reason": gate_reason,
        "is_oos_divergent": is_oos_divergent,
    }


def render_backtest_chart(bt_results: List[Dict[str, Any]], chart_path: str) -> None:
    n_items = max(len(bt_results), 1)
    rows = max(2, math.ceil(n_items / 2))
    fig, axes = plt.subplots(rows, 2, figsize=(13, 3.6 * rows), dpi=130)
    fig.patch.set_facecolor("#0d1117")
    flat_axes = axes.flatten()

    for idx, ax in enumerate(flat_axes):
        ax.set_facecolor("#161b22")
        ax.tick_params(colors="#c9d1d9", labelsize=8)
        for spine in ax.spines.values():
            spine.set_color("#30363d")

        if idx >= len(bt_results):
            ax.set_visible(False)
            continue

        item = bt_results[idx]
        is_eq = item["is"]["equity_curve"]
        oos_eq = item["oos"]["equity_curve"]
        oos_scale = is_eq[-1] if is_eq else 1.0
        combined_eq = list(is_eq) + [oos_scale * x for x in oos_eq[1:]]
        x_vals = list(range(len(combined_eq)))
        split_x = max(0, len(is_eq) - 1)

        ax.plot(x_vals[: split_x + 1], combined_eq[: split_x + 1], color="#58a6ff", linewidth=1.8, label="In-Sample (60%)")
        if len(combined_eq) > split_x + 1:
            ax.plot(x_vals[split_x:], combined_eq[split_x:], color="#3fb950", linewidth=2.0, label="Out-of-Sample (40%)")
        ax.axvline(split_x, color="#f0883e", linestyle="--", linewidth=1.0, alpha=0.85)
        ax.axhline(1.0, color="#8b949e", linestyle=":", linewidth=0.9, alpha=0.6)

        oos = item["oos"]
        in_s = item["is"]
        gate_lbl = "PASS" if item["oos_healthy"] else "BLOCK"
        title = (
            f"{item['symbol']} | {item['mode']} [{gate_lbl}] — "
            f"IS PF:{in_s['profit_factor']:.2f} ({in_s['trades']}t) | "
            f"OOS PF:{oos['profit_factor']:.2f} E:{oos['expectancy_r']:+.2f}R ({oos['trades']}t)"
        )
        ax.set_title(title, color="#f0f6fc", fontsize=8.8, fontweight="bold", pad=8)
        ax.set_xlabel("Closed Trades", color="#8b949e", fontsize=8)
        ax.set_ylabel("Equity (Base 1.0)", color="#8b949e", fontsize=8)
        ax.grid(color="#21262d", linestyle="-", linewidth=0.6)
        ax.legend(loc="upper left", fontsize=7.5, facecolor="#0d1117", edgecolor="#30363d", labelcolor="#c9d1d9")

    fig.suptitle(
        f"Quant Walk-Forward Backtest (Non-Leaking MTF + Killzone + Discrete Cent Lot) | {utc_now().strftime('%Y-%m-%d %H:%M UTC')}",
        color="#f0f6fc",
        fontsize=11,
        fontweight="bold",
        y=0.99,
    )
    plt.tight_layout(rect=[0, 0, 1, 0.96])
    out_parent = Path(chart_path).parent
    if str(out_parent) not in ("", "."):
        out_parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(chart_path, facecolor=fig.get_facecolor())
    plt.close(fig)


# ==============================================================================
# 9. KOMUNIKASI TELEGRAM (HTML ESCAPED), BACKOFF & /check
# ==============================================================================

def _esc(val: Any) -> str:
    return html.escape(str(val), quote=False)


def _telegram_request(
    method: str,
    payload: Optional[Dict[str, Any]] = None,
    files: Optional[Dict[str, Any]] = None,
    timeout: float = 12.0,
) -> Optional[Dict[str, Any]]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        logger.warning("TELEGRAM_BOT_TOKEN tidak diset; pengiriman Telegram dilewati.")
        return None

    url = f"https://api.telegram.org/bot{token}/{method}"
    backoff = 1.0
    for attempt in range(4):
        try:
            if files:
                resp = requests.post(url, data=payload, files=files, timeout=timeout)
            else:
                resp = requests.post(url, json=payload or {}, timeout=timeout)

            if resp.status_code == 200:
                data = resp.json()
                if data.get("ok"):
                    return data
                return None

            if resp.status_code == 429:
                retry_after = 2.0
                try:
                    retry_after = float(resp.json().get("parameters", {}).get("retry_after", backoff))
                except Exception:
                    pass
                time.sleep(min(retry_after + 0.5, 15.0))
                backoff *= 2.0
                continue

            if resp.status_code >= 500:
                time.sleep(backoff)
                backoff *= 2.0
                continue

            logger.error("Telegram HTTP %s: %s", resp.status_code, resp.text[:250])
            return None
        except requests.RequestException as exc:
            logger.warning("Telegram request error (attempt %d): %s", attempt + 1, exc)
            time.sleep(backoff)
            backoff *= 2.0
    return None


def send_telegram_message(text: str, chat_id: Optional[str] = None) -> bool:
    target_chat = (chat_id or os.getenv("TELEGRAM_CHAT_ID", "")).strip()
    if not target_chat:
        logger.warning("TELEGRAM_CHAT_ID tidak diset; pesan tidak dikirim.")
        return False
    res = _telegram_request(
        "sendMessage",
        {
            "chat_id": target_chat,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )
    return res is not None


def send_telegram_photo(photo_path: str, caption: str) -> bool:
    target_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not target_chat or not Path(photo_path).exists():
        return False
    with open(photo_path, "rb") as fh:
        res = _telegram_request(
            "sendPhoto",
              payload={"chat_id": target_chat, "caption": caption[:1000], "parse_mode": "HTML"},
            files={"photo": fh},
            timeout=20.0,
        )
    return res is not None


def send_discord_message(text: str) -> None:
    webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return
    clean_text = (
        html.unescape(text)
        .replace("<b>", "**")
        .replace("</b>", "**")
        .replace("<code>", "`")
        .replace("</code>", "`")
    )
    backoff = 1.0
    for _ in range(3):
        try:
            resp = requests.post(webhook_url, json={"content": clean_text}, timeout=10.0)
            if resp.status_code in (200, 204):
                return
            if resp.status_code == 429 or resp.status_code >= 500:
                time.sleep(backoff)
                backoff *= 2.0
                continue
            return
        except requests.RequestException:
            time.sleep(backoff)
            backoff *= 2.0


# ==============================================================================
# 9. KOMUNIKASI TELEGRAM (HTML ESCAPED), BACKOFF & /check — FORMAT SINYAL
# ==============================================================================

def format_signal_notification(sig: Dict[str, Any], digits: int) -> str:
    """Render notifikasi Telegram/Discord sinyal — presisi desimal sesuai `digits` broker."""
    now_hhmm = utc_now().strftime("%H:%M UTC")
    e_str = format_price(sig["entry"], digits)
    emin_str = format_price(sig["entry_min"], digits)
    emax_str = format_price(sig["entry_max"], digits)
    sl_str = format_price(sig["sl"], digits)
    tp1_str = format_price(sig["tp1"], digits)
    tp2_str = format_price(sig["tp2"], digits)
    tp3_str = format_price(sig["tp3"], digits)

    risk_dist = abs(float(sig["entry"]) - float(sig["sl"]))
    one_r_price = (
        (float(sig["entry"]) + risk_dist) if sig["direction"] == "BUY"
        else (float(sig["entry"]) - risk_dist)
    )
    one_r_str = format_price(one_r_price, digits)

    acct_type = GLOBAL_CONFIG["account_type"]
    balance = float(GLOBAL_CONFIG["account_balance_usd"])
    lot_val = float(sig["lot"])
    score = int(sig["score"])
    confidence_icon = "🟢" if score >= 82 else ("🟡" if score >= 74 else "🟠")

    if lot_val <= 0.015:
        exec_plan = (
            "🎯 <b>EKSEKUSI 0.01 LOT (SINGLE-SHOT)</b>\n"
            f"  • CLOSE 100% di <b>TP2</b> ({tp2_str})\n"
            f"  • Trail: +1.00R @ {one_r_str} → SL ke -0.25R\n"
            f"  • Trail: TP1 @ {tp1_str} → SL ke BE ({e_str})\n"
            f"  • TP3 ({tp3_str}) = target continuation (info)"
        )
    else:
        w1, w2, w3 = sig["tp_weights"]
        exec_plan = (
            f"🎯 <b>EKSEKUSI {lot_val:.2f} LOT (SPLIT-TP)</b>\n"
            f"  • TP1: {tp1_str} → close {w1*100:.0f}% | SL → BE\n"
            f"  • TP2: {tp2_str} → close {w2*100:.0f}% | SL → TP1\n"
            f"  • TP3: {tp3_str} → close {w3*100:.0f}% (runner)"
        )

    return (
        f"🚨 <b>SIGNAL {_esc(sig['symbol'])}</b> | {_esc(sig['mode'])} | "
        f"<b>{sig['direction']}</b> {confidence_icon}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⏰ {now_hhmm}\n"
        f"💵 Akun: {acct_type} (${balance:.2f})\n"
        f"📊 Score: {score}/100 | Regime: {_esc(sig['regime'])}\n"
        f"📈 OOS PF: {float(sig['oos_pf']):.2f} | "
        f"Z:{float(sig['zscore']):+.2f} | ER:{float(sig['er']):.2f} | "
        f"t:{float(sig['tstat']):+.2f}\n"
        f"\n"
        f"💹 <b>ENTRY ZONE</b>: {emin_str} — {emax_str}\n"
        f"🎯 <b>ENTRY FILL</b>: {e_str}\n"
        f"🛡️ <b>SL</b>: {sl_str} (Risk: ${float(sig['risk_usd']):.2f} / "
        f"{float(sig['risk_pct']):.2f}%)\n"
        f"🎯 <b>TP1</b>: {tp1_str}\n"
        f"🎯 <b>TP2</b>: {tp2_str}\n"
        f"🎯 <b>TP3</b>: {tp3_str}\n"
        f"\n"
        f"{exec_plan}\n"
        f"\n"
        f"📦 Lot: <b>{lot_val:.2f}</b> | Margin est: ${float(sig['margin_usd']):.2f}\n"
        f"📉 Spread: {format_price(float(sig['spread_price']), digits)} | "
        f"Slip: {format_price(float(sig['slippage_price']), digits)}\n"
        f"🏷 <i>{_esc(sig.get('wick_tag', '—'))}</i>"
    )


# ==============================================================================
# 10. HELPER /check & RINGKASAN AUDIT
# ==============================================================================

def _fetch_recent_audit(db: SignalDatabase, limit: int = 12) -> List[sqlite3.Row]:
    return db.conn.execute(
        """
        SELECT timestamp_utc, category, symbol, mode, timeframe, status, reason
        FROM audit_logs
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


def _fetch_audit_stats_today(db: SignalDatabase) -> Dict[str, int]:
    today = utc_now().strftime("%Y-%m-%d")
    rows = db.conn.execute(
        """
        SELECT status, COUNT(*) AS cnt
        FROM audit_logs
        WHERE timestamp_utc LIKE ?
        GROUP BY status
        """,
        (f"{today}%",),
    ).fetchall()
    return {str(r["status"]): int(r["cnt"]) for r in rows}


def format_check_report(db: SignalDatabase) -> str:
    now = utc_now()
    lines: List[str] = []
    lines.append(f"📊 <b>BOT STATUS</b> | {now.strftime('%Y-%m-%d %H:%M UTC')}")
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")

    lines.append(
        f"💵 Balance: <b>${GLOBAL_CONFIG['account_balance_usd']:.2f}</b> "
        f"({GLOBAL_CONFIG['account_type']})"
    )
    lines.append(
        f"📊 Risk/trade: {GLOBAL_CONFIG['risk_per_trade_pct']:.2f}% | "
        f"Hard-cap: {GLOBAL_CONFIG['max_actual_risk_pct']:.2f}%"
    )
    signals_today = db.count_signals_today_utc()
    lines.append(
        f"📈 Sinyal hari ini: <b>{signals_today}/{GLOBAL_CONFIG['max_daily_signals_total']}</b>"
    )
    lines.append("")

    # PATCH F — Validasi dengan gate_reason & divergence flag
    lines.append("<b>🔬 Validasi OOS (cached)</b>")
    any_val = False
    for sym in SYMBOLS_CONFIG:
        for mode in MODE_CONFIG:
            val_json = db.get_state(f"validation_{sym}_{mode}")
            if not val_json:
                continue
            try:
                v = json.loads(val_json)
                gate = "✅" if v.get("oos_healthy") else "❌"
                div = " ⚠️" if v.get("is_oos_divergent") else ""
                oos = v.get("oos", {})
                is_m = v.get("is", {})
                lines.append(
                    f"  {gate}{div} <b>{_esc(sym)}</b> {_esc(mode)} — "
                    f"IS:{is_m.get('profit_factor', 0):.2f}({is_m.get('trades', 0)}t) → "
                    f"OOS:{oos.get('profit_factor', 0):.2f}({oos.get('trades', 0)}t, "
                    f"E:{oos.get('expectancy_r', 0):+.2f}R)"
                )
                if not v.get("oos_healthy") and v.get("gate_reason"):
                    gr = _esc(str(v["gate_reason"])[:80])
                    lines.append(f"     <i>🚫 {gr}</i>")
                any_val = True
            except (json.JSONDecodeError, KeyError, TypeError):
                continue
    if not any_val:
        lines.append("  <i>Belum ada validasi tersimpan.</i>")
    lines.append("")

    lines.append("<b>📍 Sinyal Terakhir</b>")
    for sym, cfg in SYMBOLS_CONFIG.items():
        last = db.get_last_signal(sym)
        if last:
            try:
                ts_short = str(last["created_at"])[:16].replace("T", " ")
                px = format_price(float(last["entry"]), int(cfg["digits"]))
                lines.append(
                    f"  • {_esc(sym)}: <b>{last['direction']}</b> @ {px} "
                    f"({_esc(last['mode'])}) · {ts_short}"
                )
            except (ValueError, TypeError):
                lines.append(f"  • {_esc(sym)}: [data korup]")
        else:
            lines.append(f"  • {_esc(sym)}: <i>belum ada</i>")
    lines.append("")

    stats = _fetch_audit_stats_today(db)
    if stats:
        lines.append("<b>📝 Audit hari ini</b>")
        for status, cnt in sorted(stats.items(), key=lambda x: -x[1])[:6]:
            lines.append(f"  • {_esc(status)}: {cnt}")
        lines.append("")

    recent = _fetch_recent_audit(db, limit=6)
    if recent:
        lines.append("<b>🔍 6 Event Terakhir</b>")
        for r in recent:
            ts = str(r["timestamp_utc"])[11:16]
            cat = _esc(str(r["category"]))
            sym = _esc(str(r["symbol"]))
            st = _esc(str(r["status"]))
            rs = _esc(str(r["reason"])[:60])
            lines.append(f"  <code>{ts}</code> {cat}/{sym} → {st}")
            if rs:
                lines.append(f"     <i>{rs}</i>")

    return "\n".join(lines)


def process_telegram_updates(db: SignalDatabase, auditor: ForensicAuditor) -> None:
    """Polling non-blocking — tangani /check & /status."""
    if not os.getenv("TELEGRAM_BOT_TOKEN", "").strip():
        return

    last_id_raw = db.get_state("telegram_last_update_id")
    payload: Dict[str, Any] = {"timeout": 0, "allowed_updates": ["message"]}
    if last_id_raw:
        try:
            payload["offset"] = int(last_id_raw) + 1
        except ValueError:
            pass

    data = _telegram_request("getUpdates", payload, timeout=8.0)
    if not data or not data.get("ok"):
        return

    for upd in data.get("result", []) or []:
        try:
            update_id = int(upd.get("update_id", 0))
        except (TypeError, ValueError):
            continue

        msg = upd.get("message") or {}
        text_raw = str(msg.get("text") or "").strip()
        text_lc = text_raw.lower()
        chat_id = str((msg.get("chat") or {}).get("id", "")).strip()

        if text_lc in ("/check", "/status"):
            try:
                report = format_check_report(db)
                if chat_id:
                    send_telegram_message(report, chat_id=chat_id)
                auditor.log("TELEGRAM_CMD", "ALL", "ALL", "ALL", "OK", f"{text_lc} dari chat {chat_id}")
            except Exception as exc:
                logger.exception("format_check_report gagal: %s", exc)
                auditor.log("TELEGRAM_CMD", "ALL", "ALL", "ALL", "ERROR", str(exc)[:150])
        elif text_lc == "/start":
            welcome = (
                "🤖 <b>Quant Signal Bot V3.2</b>\n"
                "Perintah: /check atau /status"
            )
            if chat_id:
                send_telegram_message(welcome, chat_id=chat_id)

        if update_id > 0:
            db.set_state("telegram_last_update_id", str(update_id))


# ==============================================================================
# 11. VALIDASI CACHED (HINDARI BACKTEST BERULANG)
# ==============================================================================

def load_or_run_validation(
    symbol: str,
    mode: str,
    primary_df: pd.DataFrame,
    context_df: pd.DataFrame,
    macro_df: Optional[pd.DataFrame],
    sym_cfg: Dict[str, Any],
    mode_cfg: Dict[str, Any],
    db: SignalDatabase,
    auditor: ForensicAuditor,
    ttl_hours: Optional[int] = None,
    force: bool = False,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """
    Return: (summary_dict, live_full_dict_or_None).
    `live_full_dict` hanya dikembalikan saat validasi FRESH (untuk render chart).
    """
    if ttl_hours is None:
        ttl_hours = int(GLOBAL_CONFIG["validation_ttl_hours"])

    cache_key = f"validation_{symbol}_{mode}"
    cache_ts_key = f"{cache_key}_ts"

    if not force:
        cached_ts = db.get_state(cache_ts_key)
        cached_json = db.get_state(cache_key)
        if cached_ts and cached_json:
            try:
                prev_dt = datetime.fromisoformat(cached_ts.replace("Z", "+00:00"))
                age_h = (utc_now() - prev_dt).total_seconds() / 3600.0
                if age_h < ttl_hours:
                    parsed = json.loads(cached_json)
                    return parsed, None
            except (ValueError, json.JSONDecodeError):
                pass

    try:
        live = optimize_and_validate(
            symbol, mode, primary_df, context_df, macro_df, sym_cfg, mode_cfg, auditor
        )
    except Exception as exc:
        logger.exception("optimize_and_validate gagal %s/%s: %s", symbol, mode, exc)
        auditor.log(
            "VALIDATION", symbol, mode, mode_cfg["primary_tf"], "ERROR",
            f"Optimize exception: {str(exc)[:180]}",
        )
        default_summary = {
            "symbol": symbol, "mode": mode,
            "best_params": {
                "sl_mult": float(mode_cfg["sl_atr_mult"]),
                "tp1_rr": float(mode_cfg["tp_rr"][0]),
                "min_score": int(mode_cfg["min_score"]),
            },
            "is": {"trades": 0, "profit_factor": 0.0, "expectancy_r": 0.0},
            "oos": {"trades": 0, "profit_factor": 0.0, "expectancy_r": 0.0},
            "oos_healthy": False,
            "gate_reason": f"EXCEPTION: {str(exc)[:120]}",
            "is_oos_divergent": False,
        }
        return default_summary, None

    # PATCH C — summary dengan gate_reason & divergence
    summary = {
        "symbol": live["symbol"],
        "mode": live["mode"],
        "best_params": live["best_params"],
        "is": {k: v for k, v in live["is"].items() if k != "equity_curve"},
        "oos": {k: v for k, v in live["oos"].items() if k != "equity_curve"},
        "oos_healthy": bool(live["oos_healthy"]),
        "gate_reason": live.get("gate_reason", "UNKNOWN"),
        "is_oos_divergent": bool(live.get("is_oos_divergent", False)),
    }
    try:
        db.set_state(cache_key, json.dumps(summary, default=str))
        db.set_state(cache_ts_key, utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"))
    except (sqlite3.Error, TypeError) as exc:
        logger.warning("Gagal cache validation %s/%s: %s", symbol, mode, exc)

    return summary, live


# ==============================================================================
# 12. PIPELINE PER-SYMBOL/MODE (LIVE)
# ==============================================================================

_PEER_SYMBOLS = {"BTCUSD": "ETHUSD", "ETHUSD": "BTCUSD"}


def _market_open_gate(symbol: str, sym_cfg: Dict[str, Any]) -> Tuple[bool, str]:
    is_open, reason = is_market_open(sym_cfg["market_type"])
    if not is_open:
        return False, reason
    return True, "OK"


def run_symbol_mode(
    symbol: str,
    mode: str,
    sym_cfg: Dict[str, Any],
    mode_cfg: Dict[str, Any],
    frames: Dict[str, pd.DataFrame],
    db: SignalDatabase,
    auditor: ForensicAuditor,
    events: List[Dict[str, Any]],
    fresh_validations: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    p_tf = mode_cfg["primary_tf"]
    c_tf = mode_cfg["context_tf"]
    m_tf = mode_cfg["macro_tf"]

    required = [p_tf, c_tf] + ([m_tf] if m_tf else [])
    for tf in required:
        if tf not in frames:
            auditor.log(
                "CYCLE", symbol, mode, tf, "SKIP",
                f"TF_MISSING ({tf} tidak tersedia dari failover feed)",
            )
            return None

    tick_size = float(sym_cfg["tick_size"])
    primary_df = compute_indicators(frames[p_tf], tick_size)
    context_df = compute_indicators(frames[c_tf], tick_size)
    macro_df = compute_indicators(frames[m_tf], tick_size) if m_tf else None

    val_summary, val_live = load_or_run_validation(
        symbol, mode, primary_df, context_df, macro_df, sym_cfg, mode_cfg, db, auditor,
    )
    if val_live is not None:
        fresh_validations.append(val_live)

    # PATCH D — Signal Gate Log (informatif & fix misleading)
    if not val_summary.get("oos_healthy", False):
        is_metrics = val_summary.get("is", {})
        oos_metrics = val_summary.get("oos", {})
        gate_reason = str(val_summary.get("gate_reason", "UNKNOWN"))
        divergence_flag = " ⚠️DIVERGENT" if val_summary.get("is_oos_divergent", False) else ""

        if GLOBAL_CONFIG["enforce_oos_gate"]:
            auditor.log(
                "SIGNAL_GATE", symbol, mode, p_tf, "BLOCK_OOS",
                f"GATE_FAIL{divergence_flag} [{gate_reason}] | "
                f"IS PF={is_metrics.get('profit_factor', 0):.2f}({is_metrics.get('trades', 0)}t) | "
                f"OOS PF={oos_metrics.get('profit_factor', 0):.2f}"
                f"({oos_metrics.get('trades', 0)}t,E={oos_metrics.get('expectancy_r', 0):+.3f}R)",
                {"gate_reason": gate_reason, "is_oos_divergent": val_summary.get("is_oos_divergent", False)},
            )
            return None
        else:
            auditor.log(
                "SIGNAL_GATE", symbol, mode, p_tf, "WARN_OOS_BYPASS",
                f"OOS unhealthy tapi ENFORCE_OOS_GATE=false — {gate_reason}",
            )

    try:
        idx = get_closed_bar_index(primary_df, p_tf)
    except Exception as exc:
        auditor.log("CYCLE", symbol, mode, p_tf, "ERROR", f"closed_bar_idx: {exc}")
        return None
    if idx < 60:
        return None

    bar_ts = primary_df["timestamp"].iloc[idx]
    try:
        bar_ts_py = bar_ts.to_pydatetime()
    except (AttributeError, ValueError):
        return None

    # PATCH E — Killzone message informatif
    if not is_scalp_session_liquid(sym_cfg["market_type"], mode, bar_ts_py):
        if mode == "SCALP" and sym_cfg["market_type"] != "CRYPTO_24_7":
            window = "06:30–17:30 UTC"
        else:
            window = "N/A"
        auditor.log(
            "SESSION", symbol, mode, p_tf, "SKIP",
            f"KILLZONE_FILTER (bar={bar_ts_py.strftime('%H:%M UTC')}, "
            f"window={window}, market_type={sym_cfg['market_type']})",
        )
        return None

    try:
        ctx_ts_ns = context_df["timestamp"].astype("int64").to_numpy()
        ctx_pos = get_closed_context_pos(ctx_ts_ns, bar_ts, p_tf, c_tf)
        if ctx_pos < 30:
            return None
        ctx_bias = classify_row_bias(context_df.iloc[ctx_pos])

        mac_bias: Optional[str] = None
        if macro_df is not None and m_tf is not None:
            mac_ts_ns = macro_df["timestamp"].astype("int64").to_numpy()
            mac_pos = get_closed_context_pos(mac_ts_ns, bar_ts, p_tf, m_tf)
            if mac_pos >= 30:
                mac_bias = classify_row_bias(macro_df.iloc[mac_pos])
    except (IndexError, KeyError, ValueError) as exc:
        auditor.log("CYCLE", symbol, mode, p_tf, "ERROR", f"bias_calc: {exc}")
        return None

    best_params = val_summary.get("best_params", {})
    sig = evaluate_setup_at_index(
        primary_df, idx, ctx_bias, mac_bias, sym_cfg, mode_cfg,
        sl_mult_override=best_params.get("sl_mult"),
        tp1_rr_override=best_params.get("tp1_rr"),
        min_score_override=best_params.get("min_score"),
    )

    if sig["decision"] not in ("BUY", "SELL"):
        auditor.log(
            "SIGNAL_EVAL", symbol, mode, p_tf, "NO_SIGNAL",
            str(sig.get("reason", "—")),
            {"score": sig.get("score", 0), "regime": sig.get("regime", "—")},
        )
        return None

    direction = sig["direction"]

    # Gate 1 — News blackout
    is_blackout, blackout_reason = check_news_blackout(sym_cfg["currencies"], events)
    if is_blackout:
        auditor.log("NEWS", symbol, mode, p_tf, "BLOCK", blackout_reason)
        return None

    # Gate 2 — Daily limit
    if db.count_signals_today_utc() >= GLOBAL_CONFIG["max_daily_signals_total"]:
        auditor.log(
            "DAILY_LIMIT", symbol, mode, p_tf, "BLOCK",
            f"MAX_DAILY_REACHED ({GLOBAL_CONFIG['max_daily_signals_total']})",
        )
        return None

    # Gate 3 — Cooldown & anti flip-flop
    ok, cd_reason = db.check_cooldown_and_flipflop(
        symbol, mode, direction,
        int(mode_cfg["cooldown_minutes"]),
        int(mode_cfg["anti_flip_flop_minutes"]),
    )
    if not ok:
        auditor.log("COOLDOWN", symbol, mode, p_tf, "BLOCK", cd_reason)
        return None

    # Gate 4 — Correlation guard (BTC ↔ ETH)
    peer = _PEER_SYMBOLS.get(symbol)
    if peer and db.has_recent_correlated_signal(peer, direction, window_min=90):
        auditor.log(
            "CORRELATION", symbol, mode, p_tf, "BLOCK",
            f"PEER_{peer}_SAME_DIRECTION_{direction} (<=90m)",
        )
        return None

    sig["symbol"] = symbol
    sig["mode"] = mode
    sig["direction"] = direction
    sig["timestamp_utc"] = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
    sig["oos_pf"] = float(val_summary.get("oos", {}).get("profit_factor", 0.0))

    try:
        db.record_signal(sig)
    except sqlite3.Error as exc:
        logger.exception("record_signal gagal: %s", exc)
        auditor.log("DB_WRITE", symbol, mode, p_tf, "ERROR", str(exc)[:150])
        return None

    auditor.log(
        "SIGNAL_EMITTED", symbol, mode, p_tf, "SENT",
        f"{direction} score={sig['score']} @ {sig['entry']}",
        {
            "entry": sig["entry"], "sl": sig["sl"], "tp1": sig["tp1"],
            "lot": sig["lot"], "risk_pct": sig["risk_pct"],
            "score": sig["score"], "regime": sig["regime"],
            "ctx_bias": ctx_bias, "mac_bias": mac_bias,
        },
    )

    try:
        text = format_signal_notification(sig, int(sym_cfg["digits"]))
        send_telegram_message(text)
        send_discord_message(text)
    except Exception as exc:
        logger.exception("Notifikasi gagal %s/%s: %s", symbol, mode, exc)
        auditor.log("NOTIFY", symbol, mode, p_tf, "ERROR", str(exc)[:150])

    return sig


# ==============================================================================
# 13. ORKESTRASI CYCLE & MAIN LOOP
# ==============================================================================

def _send_outage_alert_once(symbol: str, tf_errors: Dict[str, str], db: SignalDatabase) -> None:
    if not tf_errors:
        return
    now = utc_now()
    cooldown_min = int(GLOBAL_CONFIG["outage_alert_cooldown_min"])
    key = f"outage_alert_{symbol}_ts"

    last_raw = db.get_state(key)
    if last_raw:
        try:
            last_dt = datetime.fromisoformat(last_raw.replace("Z", "+00:00"))
            if (now - last_dt).total_seconds() < cooldown_min * 60:
                return
        except ValueError:
            pass

    summary = "; ".join(f"{tf}→{err[:70]}" for tf, err in list(tf_errors.items())[:4])
    msg = f"⚠️ <b>DATA OUTAGE</b> {_esc(symbol)}\n<code>{_esc(summary)}</code>"
    try:
        send_telegram_message(msg)
        send_discord_message(msg)
        db.set_state(key, now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    except Exception:
        logger.exception("Kirim outage alert gagal")


def _needed_timeframes_for_symbol() -> List[str]:
    needed = set()
    for mcfg in MODE_CONFIG.values():
        needed.add(mcfg["primary_tf"])
        needed.add(mcfg["context_tf"])
        if mcfg["macro_tf"]:
            needed.add(mcfg["macro_tf"])
    return sorted(needed)


def run_cycle(db: SignalDatabase, auditor: ForensicAuditor) -> None:
    cycle_start = time.time()
    logger.info("=== CYCLE START ===")

    events = fetch_high_impact_events(db, auditor)

    try:
        process_telegram_updates(db, auditor)
    except Exception as exc:
        logger.exception("Telegram polling error: %s", exc)

    fresh_validations: List[Dict[str, Any]] = []
    needed_tfs = _needed_timeframes_for_symbol()

    for symbol, sym_cfg in SYMBOLS_CONFIG.items():
        market_open, mo_reason = _market_open_gate(symbol, sym_cfg)
        if not market_open:
            auditor.log("MARKET", symbol, "ALL", "ALL", "CLOSED", mo_reason)
            continue

        try:
            frames, sources, _live_bbo, tf_errors = fetch_symbol_timeframes_with_failover(
                symbol, needed_tfs, sym_cfg, market_open, auditor,
            )
        except Exception as exc:
            logger.exception("fetch_symbol_timeframes_with_failover gagal %s: %s", symbol, exc)
            auditor.log("DATA_FEED", symbol, "ALL", "ALL", "ERROR", str(exc)[:150])
            continue

        if not frames:
            _send_outage_alert_once(symbol, tf_errors, db)
            continue

        auditor.log(
            "DATA_FEED", symbol, "ALL", "ALL", "OK",
            f"sources={sources}",
            {"frames": {tf: len(df) for tf, df in frames.items()}},
        )

        for mode, mode_cfg in MODE_CONFIG.items():
            try:
                run_symbol_mode(
                    symbol, mode, sym_cfg, mode_cfg,
                    frames, db, auditor, events, fresh_validations,
                )
            except Exception as exc:
                logger.exception("run_symbol_mode gagal %s/%s: %s", symbol, mode, exc)
                auditor.log(
                    "CYCLE", symbol, mode, mode_cfg["primary_tf"], "ERROR",
                    str(exc)[:150],
                )

    if fresh_validations:
        try:
            render_backtest_chart(fresh_validations, GLOBAL_CONFIG["chart_path"])
            logger.info("Chart dirender: %s (%d subplot)", GLOBAL_CONFIG["chart_path"], len(fresh_validations))
        except Exception as exc:
            logger.warning("Chart render gagal: %s", exc)

    try:
        if auditor.entries:
            db.save_audit_entries(auditor.entries)
            auditor.entries.clear()
    except sqlite3.Error as exc:
        logger.warning("save_audit_entries gagal: %s", exc)

    elapsed = time.time() - cycle_start
    logger.info("=== CYCLE END (%.1fs) ===", elapsed)


def main() -> None:
    logger.info("╔══════════════════════════════════════════════════════╗")
    logger.info("║  Quant Multi-Asset Signal Bot V3.2 (Battle-Hardened) ║")
    logger.info("║  Account: %s | Balance: $%.2f", GLOBAL_CONFIG["account_type"], GLOBAL_CONFIG["account_balance_usd"])
    logger.info("║  Symbols: %s", ", ".join(SYMBOLS_CONFIG.keys()))
    logger.info("║  Modes  : %s", ", ".join(MODE_CONFIG.keys()))
    logger.info("╚══════════════════════════════════════════════════════╝")

    db = SignalDatabase(GLOBAL_CONFIG["db_path"])
    auditor = ForensicAuditor()

    cycle_sec = int(os.getenv("CYCLE_INTERVAL_SEC", "180"))
    cycle_sec = max(60, cycle_sec)
    logger.info("Cycle interval: %ds", cycle_sec)

    try:
        while True:
            try:
                run_cycle(db, auditor)
            except Exception as exc:
                logger.exception("Unhandled cycle error: %s", exc)
                try:
                    auditor.log("CYCLE", "ALL", "ALL", "ALL", "FATAL", str(exc)[:200])
                    db.save_audit_entries(auditor.entries)
                    auditor.entries.clear()
                except Exception:
                    logger.exception("Gagal flush audit setelah fatal")

            time.sleep(cycle_sec)

    except KeyboardInterrupt:
        logger.info("Shutdown signal diterima — graceful exit.")
    finally:
        try:
            if auditor.entries:
                db.save_audit_entries(auditor.entries)
        except Exception:
            pass
        try:
            db.close()
        except Exception:
            pass
        logger.info("Bot stopped.")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        logger.exception("Fatal error pada entrypoint")
        traceback.print_exc()
        sys.exit(1)
