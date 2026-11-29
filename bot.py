#!/usr/bin/env python3
"""
Quantitative Multi-Asset Signal Bot for MT5 Headway (Mobile Execution)
Assets  : BTCUSD & ETHUSD (24/7) | EURUSD & XAUUSD (Forex/Metals UTC Hours)
Engine  : Orthogonal Multi-Factor (OLS t-Stat, Kaufman ER, Variance Ratio, RVWAP,
          Market Structure BOS/ChoCh, Liquidity Sweep, Macro News Blackout,
          Penalized Walk-Forward OOS Gate)
State   : SQLite (trading_signals.db) | Telegram /check + Exponential Backoff
"""

from __future__ import annotations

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
from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN
from io import StringIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
    "account_type": os.getenv("ACCOUNT_TYPE", "CENT").strip().upper(),   # CENT / STANDARD
    "account_balance_usd": float(os.getenv("ACCOUNT_BALANCE_USD", "28.24")),
    "risk_per_trade_pct": float(os.getenv("RISK_PER_TRADE_PCT", "1.5")),
    "max_daily_signals_total": int(os.getenv("MAX_DAILY_SIGNALS_TOTAL", "12")),
    "public_data_base_url": os.getenv("PUBLIC_DATA_BASE_URL", "").strip().rstrip("/"),
    "http_timeout_sec": float(os.getenv("HTTP_TIMEOUT_SEC", "12.0")),
    "outage_alert_cooldown_min": int(os.getenv("OUTAGE_ALERT_COOLDOWN_MIN", "30")),
    "is_split_ratio": 0.65,
    "min_is_trades": 8,
    "min_oos_trades": 3,
    "min_oos_profit_factor": float(os.getenv("MIN_OOS_PF", "1.05")),
    "min_oos_expectancy_r": float(os.getenv("MIN_OOS_EXP_R", "0.02")),
    "enforce_oos_gate": os.getenv("ENFORCE_OOS_GATE", "true").lower() == "true",
    "enable_grid_search": os.getenv("ENABLE_GRID_SEARCH", "true").lower() == "true",
    "enable_news_blackout": os.getenv("ENABLE_NEWS_BLACKOUT", "true").lower() == "true",
    "news_before_min": 30,
    "news_after_min": 45,
    "send_chart_on_signal": os.getenv("SEND_CHART_ON_SIGNAL", "false").lower() == "true",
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
        "contract_size": 1.0,
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": int(os.getenv("SPREAD_PTS_BTCUSD", "3500")),
        "slippage_points": int(os.getenv("SLIPPAGE_PTS_BTCUSD", "800")),
        "min_stop_ticks": 12000,
        "max_spread_to_sl_ratio": 0.24,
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
        "contract_size": 1.0,
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": int(os.getenv("SPREAD_PTS_ETHUSD", "250")),
        "slippage_points": int(os.getenv("SLIPPAGE_PTS_ETHUSD", "60")),
        "min_stop_ticks": 800,
        "max_spread_to_sl_ratio": 0.24,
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
        "contract_size": 1.0,
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": int(os.getenv("SPREAD_PTS_EURUSD", "10")),
        "slippage_points": int(os.getenv("SLIPPAGE_PTS_EURUSD", "3")),
        "min_stop_ticks": 80,
        "max_spread_to_sl_ratio": 0.20,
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
        "contract_size": 1.0,
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": int(os.getenv("SPREAD_PTS_XAUUSD", "40")),
        "slippage_points": int(os.getenv("SLIPPAGE_PTS_XAUUSD", "15")),
        "min_stop_ticks": 250,
        "max_spread_to_sl_ratio": 0.20,
        "max_single_bar_jump_pct": 0.05,
        "yahoo_symbol": "GC=F",
        "swissquote_pair": ("XAU", "USD"),
    },
}

MODE_CONFIG: Dict[str, Dict[str, Any]] = {
    "SCALP": {
        "label": "SCALP",
        "primary_tf": "M5",
        "context_tf": "M15",
        "macro_tf": "H1",
        "min_score": 73,
        "cooldown_minutes": 30,
        "anti_flip_flop_minutes": 65,
        "sl_atr_mult": 1.45,
        "max_sl_atr_mult": 2.05,
        "tp_rr": (1.20, 2.00, 3.00),
        "min_adx": 18.5,
        "min_er": 0.24,
        "zscore_entry_cap": 2.15,
        "vwap_atr_cap": 2.30,
        "entry_zone_atr_mult": 0.30,
        "entry_zone_max_pct": 0.0040,
        "tp_weights": (0.40, 0.35, 0.25),
        "grid_sl_mults": [1.30, 1.50, 1.75],
        "grid_tp1_rrs": [1.10, 1.25, 1.45],
        "grid_min_scores": [71, 75],
    },
    "SWING": {
        "label": "SWING",
        "primary_tf": "H1",
        "context_tf": "H4",
        "macro_tf": "H4",
        "min_score": 74,
        "cooldown_minutes": 180,
        "anti_flip_flop_minutes": 360,
        "sl_atr_mult": 2.05,
        "max_sl_atr_mult": 2.75,
        "tp_rr": (1.50, 2.60, 4.00),
        "min_adx": 19.5,
        "min_er": 0.22,
        "zscore_entry_cap": 2.40,
        "vwap_atr_cap": 2.60,
        "entry_zone_atr_mult": 0.40,
        "entry_zone_max_pct": 0.0090,
        "tp_weights": (0.35, 0.35, 0.30),
        "grid_sl_mults": [1.80, 2.05, 2.35],
        "grid_tp1_rrs": [1.35, 1.55, 1.80],
        "grid_min_scores": [72, 76],
    },
}

TIMEFRAME_SECONDS: Dict[str, int] = {
    "M5": 300,
    "M15": 900,
    "H1": 3600,
    "H4": 14400,
}

MIN_BARS_REQUIRED: Dict[str, int] = {
    "M5": 220,
    "M15": 160,
    "H1": 150,
    "H4": 90,
}

MAX_STALE_MULTIPLIER: float = 4.0
MAX_WEEKEND_STALE_SEC: float = 60.0 * 3600.0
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
# 3. UTILITAS WAKTU MARKET, SESI LIKUIDITAS, PRESISI HARGA & LOT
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
    return True, "MARKET_OPEN"


def is_rollover_illiquid_window(market_type: str, mode: str, now_dt: Optional[datetime] = None) -> bool:
    if market_type == "CRYPTO_24_7" or mode != "SCALP":
        return False
    dt = now_dt or utc_now()
    # Jendela rollover bank 21:00 - 00:30 UTC: spread melebar dan whipsaw tinggi untuk scalping FX/Gold
    return dt.hour >= 21 or (dt.hour == 0 and dt.minute < 30)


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


def calculate_lot_and_risk(
    entry_price: float,
    sl_price: float,
    sym_cfg: Dict[str, Any],
    balance_usd: float,
    risk_pct: float,
) -> Tuple[float, float, float]:
    tick_size = float(sym_cfg["tick_size"])
    tick_val_usd = float(sym_cfg["tick_value_usd"])
    contract_size = float(sym_cfg["contract_size"])

    stop_dist = abs(entry_price - sl_price)
    if stop_dist <= EPS or tick_size <= EPS or tick_val_usd <= EPS:
        return float(sym_cfg["lot_min"]), 0.0, 0.0

    stop_ticks = stop_dist / tick_size
    risk_per_lot_usd = stop_ticks * tick_val_usd * contract_size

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
    return lot, round(actual_risk_usd, 3), round(actual_risk_pct, 2)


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

    def has_recent_correlated_signal(self, group_symbols: Tuple[str, ...], direction: str, window_min: int = 90) -> bool:
        cutoff = (utc_now().timestamp() - window_min * 60)
        placeholders = ",".join("?" for _ in group_symbols)
        rows = self.conn.execute(
            f"SELECT symbol, direction, created_at FROM signals WHERE symbol IN ({placeholders}) ORDER BY id DESC LIMIT 12",
            group_symbols,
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
# 5. KALENDER BERITA MAKRO & SUMBER DATA PUBLIK MULTI-FAILOVER (NO API KEY)
# ==============================================================================

def _http_get_json(url: str, params: Optional[Dict[str, Any]] = None, timeout: float = 12.0) -> Optional[Any]:
    backoff = 1.0
    for _ in range(3):
        try:
            resp = requests.get(
                url,
                params=params,
                timeout=timeout,
                headers={"User-Agent": "Mozilla/5.0 (compatible; QuantHeadwayBot/2.0)"},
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
    """Mengambil kalender berita High-Impact mingguan (di-cache 4 jam di SQLite)."""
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

    auditor.log("MACRO_CALENDAR", "ALL", "ALL", "ALL", "WARN", "Economic calendar unavailable; continuing without blackout")
    return json.loads(cached_json) if cached_json else []


def check_news_blackout(
    currencies: Tuple[str, ...],
    events: List[Dict[str, Any]],
) -> Tuple[bool, str]:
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
        delta = (now - ev_dt).total_seconds()  # negatif = sebelum rilis, positif = sesudah rilis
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


def _fetch_binance_vision_klines(symbol: str, tf: str, timeout: float) -> Optional[pd.DataFrame]:
    iv_map = {"M5": "5m", "M15": "15m", "H1": "1h", "H4": "4h"}
    rows = _http_get_json(
        "https://data-api.binance.vision/api/v3/klines",
        params={"symbol": symbol, "interval": iv_map[tf], "limit": 1000},
        timeout=timeout,
    )
    if not isinstance(rows, list) or not rows:
        return None
    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["open_ms", "open", "high", "low", "close", "volume"]
    df["timestamp"] = pd.to_datetime(pd.to_numeric(df["open_ms"], errors="coerce"), unit="ms", utc=True)
    return df[["timestamp", "open", "high", "low", "close", "volume"]]


def _fetch_okx_candles(inst_id: str, tf: str, timeout: float) -> Optional[pd.DataFrame]:
    iv_map = {"M5": "5m", "M15": "15m", "H1": "1H", "H4": "4H"}
    data = _http_get_json(
        "https://www.okx.com/api/v5/market/candles",
        params={"instId": inst_id, "bar": iv_map[tf], "limit": 300},
        timeout=timeout,
    )
    if not data or str(data.get("code")) != "0":
        return None
    rows = data.get("data")
    if not isinstance(rows, list) or not rows:
        return None
    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["ts_ms", "open", "high", "low", "close", "volume"]
    df["timestamp"] = pd.to_datetime(pd.to_numeric(df["ts_ms"], errors="coerce"), unit="ms", utc=True)
    return df[["timestamp", "open", "high", "low", "close", "volume"]]


def _fetch_bybit_klines(symbol: str, tf: str, timeout: float) -> Optional[pd.DataFrame]:
    iv_map = {"M5": "5", "M15": "15", "H1": "60", "H4": "240"}
    data = _http_get_json(
        "https://api.bybit.com/v5/market/kline",
        params={"category": "spot", "symbol": symbol, "interval": iv_map[tf], "limit": 1000},
        timeout=timeout,
    )
    if not data or data.get("retCode") != 0:
        return None
    rows = (data.get("result") or {}).get("list")
    if not isinstance(rows, list) or not rows:
        return None
    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["ts_ms", "open", "high", "low", "close", "volume"]
    df["timestamp"] = pd.to_datetime(pd.to_numeric(df["ts_ms"], errors="coerce"), unit="ms", utc=True)
    return df[["timestamp", "open", "high", "low", "close", "volume"]]


def _fetch_yahoo_chart_ohlcv(yahoo_sym: str, tf: str, timeout: float) -> Optional[pd.DataFrame]:
    cfg_map = {
        "M5": ("5m", "5d"),
        "M15": ("15m", "1mo"),
        "H1": ("1h", "1mo"),
        "H4": ("1h", "3mo"),
    }
    iv, rng = cfg_map[tf]
    data = _http_get_json(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_sym}",
        params={"interval": iv, "range": rng},
        timeout=timeout,
    )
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
    for item in data:
        for p in item.get("spreadProfilePrices") or []:
            bid = p.get("bid")
            ask = p.get("ask")
            if isinstance(bid, (int, float)) and isinstance(ask, (int, float)) and bid > 0 and ask >= bid:
                return float(bid), float(ask)
    return None


def _fetch_custom_http_feed(url: str, timeout: float) -> Optional[pd.DataFrame]:
    if not url.lower().startswith(("http://", "https://")):
        return None
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "QuantHeadwayBot/2.0"})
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
                    unit = "ms" if num_ts.dropna().median() > 1e11 else "s"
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
    med_atr = max(float(bar_ranges.rolling(20, min_periods=5).median().iloc[-1]), tick_size)

    latest_jump = float(returns.iloc[-1])
    latest_range = float(bar_ranges.iloc[-1])
    if latest_jump > max_jump and latest_range > 8.5 * med_atr:
        return None, f"ANOMALY_SPIKE_LATEST (jump={latest_jump:.4f}, range={latest_range:.6f})"

    spike_mask = (returns > max_jump) & (bar_ranges > 9.0 * med_atr)
    spike_count = int(spike_mask.iloc[:-1].sum())
    if spike_count > 0:
        for idx in np.where(spike_mask.iloc[:-1].values)[0]:
            if idx > 0:
                prev_c = float(df.at[idx - 1, "close"])
                cap = prev_c * (1.0 + max_jump) if df.at[idx, "close"] > prev_c else prev_c * (1.0 - max_jump)
                df.at[idx, "close"] = cap
                df.at[idx, "high"] = min(float(df.at[idx, "high"]), max(float(df.at[idx, "open"]), cap) + 3.0 * med_atr)
                df.at[idx, "low"] = max(float(df.at[idx, "low"]), min(float(df.at[idx, "open"]), cap) - 3.0 * med_atr)

    tf_sec = TIMEFRAME_SECONDS[tf]
    last_ts = df["timestamp"].iloc[-1].to_pydatetime()
    age_sec = (utc_now() - last_ts).total_seconds()
    max_stale_sec = (tf_sec * MAX_STALE_MULTIPLIER + 180.0) if market_open else MAX_WEEKEND_STALE_SEC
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
) -> Tuple[Optional[Dict[str, pd.DataFrame]], Dict[str, str], Optional[Tuple[float, float]], List[str]]:
    timeout = float(GLOBAL_CONFIG["http_timeout_sec"])
    frames: Dict[str, pd.DataFrame] = {}
    sources: Dict[str, str] = {}
    outages: List[str] = []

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
            providers: List[Tuple[str, Any]] = []
            if sym_cfg["market_type"] == "CRYPTO_24_7":
                providers = [
                    ("KRAKEN", lambda: _fetch_kraken_ohlc(sym_cfg["kraken_pair"], tf, timeout)),
                    ("BINANCE_VISION", lambda: _fetch_binance_vision_klines(sym_cfg["binance_symbol"], tf, timeout)),
                    ("OKX", lambda: _fetch_okx_candles(sym_cfg["okx_inst"], tf, timeout)),
                    ("BYBIT", lambda: _fetch_bybit_klines(sym_cfg["bybit_symbol"], tf, timeout)),
                ]
            elif symbol == "EURUSD":
                providers = [
                    ("KRAKEN_FX", lambda: _fetch_kraken_ohlc(sym_cfg["kraken_pair"], tf, timeout)),
                    ("YAHOO_FX", lambda: _fetch_yahoo_chart_ohlcv(sym_cfg["yahoo_symbol"], tf, timeout)),
                ]
            elif symbol == "XAUUSD":
                providers = [
                    ("YAHOO_GOLD_SPOT_ADJ", lambda: _fetch_yahoo_chart_ohlcv(sym_cfg["yahoo_symbol"], tf, timeout)),
                ]

            for prov_name, fetcher in providers:
                raw_df = fetcher()
                if raw_df is None:
                    failure_reasons.append(f"{prov_name}:FETCH_FAILED")
                    continue

                basis_adj = 0.0
                if prov_name == "YAHOO_GOLD_SPOT_ADJ" and live_bbo is not None and not raw_df.empty:
                    spot_mid = (live_bbo[0] + live_bbo[1]) * 0.5
                    last_gc = float(pd.to_numeric(raw_df["close"], errors="coerce").dropna().iloc[-1])
                    diff = spot_mid - last_gc
                    if abs(diff) <= 120.0:
                        basis_adj = diff

                clean_df, reason = sanitize_and_validate_ohlcv(
                    raw_df, symbol, tf, sym_cfg, market_open, auditor, basis_offset=basis_adj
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
            outages.append(f"{symbol}_{tf}: {reason_str}")
            auditor.log("DATA_FEED", symbol, "ALL", tf, "DATA_OUTAGE", reason_str)
            return None, sources, live_bbo, outages

        frames[tf] = loaded_df
        sources[tf] = loaded_src

    return frames, sources, live_bbo, outages


# ==============================================================================
# 6. FITUR KUANTITATIF ORTHOGONAL, STRUKTUR PASAR, WICK & REGIME
# ==============================================================================

def _rolling_ols_tstat(series: pd.Series, window: int = 20) -> pd.Series:
    vals = series.to_numpy(dtype=np.float64)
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
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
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

    # Rolling Z-Score dengan proteksi + 1e-10
    roll_mean = close.rolling(20, min_periods=10).mean()
    roll_std = close.rolling(20, min_periods=10).std(ddof=0)
    out["zscore20"] = ((close - roll_mean) / (roll_std + EPS)).fillna(0.0)

    # Volume Z-Score
    vol_mean = vol.rolling(20, min_periods=10).mean()
    vol_std = vol.rolling(20, min_periods=10).std(ddof=0)
    out["vol_z20"] = ((vol - vol_mean) / (vol_std + EPS)).fillna(0.0)

    # Rolling VWAP 24-bar (Fair Value Anchor)
    tp = (high + low + close) / 3.0
    out["rvwap24"] = ((tp * vol).rolling(24, min_periods=5).sum() / (vol.rolling(24, min_periods=5).sum() + EPS)).fillna(close)
    out["vwap_dist_atr"] = (close - out["rvwap24"]) / (out["atr14"] + EPS)

    # Kaufman Efficiency Ratio 20-bar (0=random chop, 1=perfect directional flow)
    net_move = (close - close.shift(20)).abs()
    path_len = close.diff().abs().rolling(20, min_periods=10).sum()
    out["er20"] = (net_move / (path_len + EPS)).clip(0.0, 1.0).fillna(0.3)

    # Lo-MacKinlay Variance Ratio VR(4) pada log-return
    lr1 = np.log((close / close.shift(1).clip(lower=EPS)).clip(lower=EPS))
    lr4 = np.log((close / close.shift(4).clip(lower=EPS)).clip(lower=EPS))
    v1 = lr1.rolling(40, min_periods=20).var(ddof=1)
    v4 = lr4.rolling(40, min_periods=20).var(ddof=1)
    out["vr4"] = (v4 / (4.0 * v1 + EPS)).clip(0.1, 3.5).fillna(1.0)

    # OLS Regression Slope t-Statistic (signifikansi arah drift)
    out["slope_tstat20"] = _rolling_ols_tstat(close, window=20)

    # Anatomi candle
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
    prior_bias = "RANGE"
    if len(swing_highs) >= 2 and len(swing_lows) >= 2:
        if last_sh > prev_sh and last_sl >= prev_sl:
            prior_bias = "BULL"
        elif last_sl < prev_sl and last_sh <= prev_sh:
            prior_bias = "BEAR"

    bos = "NONE"
    choch = "NONE"
    if cur_close > last_sh:
        if prior_bias in ("BULL", "RANGE"):
            bos = "BULL_BOS"
        else:
            choch = "BULL_CHOCH"
    elif cur_close < last_sl:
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


def get_tf_bias(df: pd.DataFrame, target_ts: pd.Timestamp) -> str:
    eligible = df[df["timestamp"] <= target_ts]
    if len(eligible) < 30:
        return "RANGE"
    idx = len(eligible) - 1
    row = eligible.iloc[idx]
    row_bias = classify_row_bias(row)
    struct = analyze_structure_at_index(eligible, idx)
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
    macro_bias: str,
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

        # C1. Statistical Drift (OLS t-stat + EMA alignment, maks 22)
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

        # C2. Market Structure BOS / ChoCh (maks 20)
        if direction == "BUY":
            if struct["bos"] == "BULL_BOS" or struct["choch"] == "BULL_CHOCH":
                score += 20
            elif struct["bias"] == "BULL":
                score += 15
            elif struct["bias"] == "RANGE":
                score += 7
            else:
                reasons.append("STRUCT_BEAR")
        else:
            if struct["bos"] == "BEAR_BOS" or struct["choch"] == "BEAR_CHOCH":
                score += 20
            elif struct["bias"] == "BEAR":
                score += 15
            elif struct["bias"] == "RANGE":
                score += 7
            else:
                reasons.append("STRUCT_BULL")

        # C3. Keselarasan Multi-Timeframe (maks 18)
        mtf_conflict = False
        if direction == "BUY":
            if context_bias == "BEAR" or macro_bias == "BEAR":
                mtf_conflict = True
                reasons.append(f"MTF_CONFLICT(ctx={context_bias},mac={macro_bias})")
            else:
                score += 10 if context_bias == "BULL" else 6
                score += 8 if macro_bias == "BULL" else 4
        else:
            if context_bias == "BULL" or macro_bias == "BULL":
                mtf_conflict = True
                reasons.append(f"MTF_CONFLICT(ctx={context_bias},mac={macro_bias})")
            else:
                score += 10 if context_bias == "BEAR" else 6
                score += 8 if macro_bias == "BEAR" else 4

        # C4. Efficiency & Variance Persistence (maks 14)
        if er20 >= 0.35:
            score += 8
        elif er20 >= 0.24:
            score += 5
        if vr4 >= 1.05:
            score += 6
        elif vr4 >= 0.90:
            score += 3

        # C5. Momentum, RVWAP Fair-Value & Anatomi Candle (maks 14)
        vwap_stretched = False
        vwap_cap = float(mode_cfg["vwap_atr_cap"])
        if direction == "BUY":
            if vwap_dist_atr > vwap_cap:
                vwap_stretched = True
                reasons.append(f"STRETCHED_ABOVE_VWAP({vwap_dist_atr:+.2f}ATR)")
            elif 0.0 <= vwap_dist_atr <= 1.35:
                score += 5
            if plus_di > minus_di and 46.0 <= rsi <= 68.0:
                score += 5
            elif plus_di > minus_di and 40.0 <= rsi <= 72.0:
                score += 3
            else:
                reasons.append(f"MOM_WEAK(RSI={rsi:.1f})")
            if close_p > open_p and body_ratio >= 0.38:
                score += 4
        else:
            if vwap_dist_atr < -vwap_cap:
                vwap_stretched = True
                reasons.append(f"STRETCHED_BELOW_VWAP({vwap_dist_atr:+.2f}ATR)")
            elif -1.35 <= vwap_dist_atr <= 0.0:
                score += 5
            if minus_di > plus_di and 32.0 <= rsi <= 54.0:
                score += 5
            elif minus_di > plus_di and 28.0 <= rsi <= 60.0:
                score += 3
            else:
                reasons.append(f"MOM_WEAK(RSI={rsi:.1f})")
            if close_p < open_p and body_ratio >= 0.38:
                score += 4

        # C6. Volume Participation & Z-Score Discipline (maks 12)
        z_cap = float(mode_cfg["zscore_entry_cap"])
        z_overextended = False
        if direction == "BUY":
            if -0.45 <= zscore <= 1.75:
                score += 7
            elif zscore > z_cap:
                z_overextended = True
                reasons.append(f"ZSCORE_OVEREXTENDED({zscore:+.2f})")
        else:
            if -1.75 <= zscore <= 0.45:
                score += 7
            elif zscore < -z_cap:
                z_overextended = True
                reasons.append(f"ZSCORE_OVEREXTENDED({zscore:+.2f})")

        if vol_z >= 0.25:
            score += 5
        elif vol_z >= -0.35:
            score += 3

        # Wick/Fakeout Filter (Non-menghambat)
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
        return {
            "decision": "NO_SIGNAL",
            "reason": "; ".join(best_eval["reasons"]),
            "regime": regime,
            "score": score,
            "zscore": zscore,
            "er": er20,
        }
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

    # Structural Stop Loss Anchoring (dibatasi antara [sl_mult * ATR, max_sl_mult * ATR])
    base_sl_dist = max(atr * sl_mult, min_stop_dist)
    max_sl_dist = max(atr * max_sl_mult, min_stop_dist * 1.4)
    entry = round_to_tick(close_p, tick_size, digits)

    if direction == "BUY":
        struct_dist = (entry - float(struct["last_swing_low"])) + (0.25 * atr)
        raw_sl_dist = min(max_sl_dist, max(base_sl_dist, struct_dist)) if 0.90 * base_sl_dist <= struct_dist <= max_sl_dist else base_sl_dist
    else:
        struct_dist = (float(struct["last_swing_high"]) - entry) + (0.25 * atr)
        raw_sl_dist = min(max_sl_dist, max(base_sl_dist, struct_dist)) if 0.90 * base_sl_dist <= struct_dist <= max_sl_dist else base_sl_dist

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
        return {
            "decision": "NO_SIGNAL",
            "reason": f"INVALID_PRICE_ORDER ({order_reason})",
            "regime": regime,
            "score": score,
            "zscore": zscore,
            "er": er20,
        }

    lot, risk_usd, risk_pct_actual = calculate_lot_and_risk(
        entry,
        sl,
        sym_cfg,
        GLOBAL_CONFIG["account_balance_usd"],
        GLOBAL_CONFIG["risk_per_trade_pct"],
    )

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
        "risk_usd": risk_usd,
        "risk_pct": risk_pct_actual,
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
# 8. BACKTEST REALISTIS, PENALIZED GRID SEARCH, & STRICT OOS EDGE GATE
# ==============================================================================

def simulate_backtest(
    primary_df: pd.DataFrame,
    context_df: pd.DataFrame,
    macro_df: pd.DataFrame,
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
    tp_weights = mode_cfg["tp_weights"]

    ctx_ts = context_df["timestamp"].values
    mac_ts = macro_df["timestamp"].values

    equity = 1.0
    equity_curve: List[float] = [1.0]
    trade_r_list: List[float] = []
    peak = 1.0
    max_dd = 0.0

    i = max(start_idx, 60)
    cooldown_bars = 3 if mode_cfg["label"] == "SCALP" else 2
    max_hold_bars = 36 if mode_cfg["label"] == "SCALP" else 48

    while i < end_idx - 2:
        bar_ts = primary_df["timestamp"].iloc[i]
        ctx_pos = int(np.searchsorted(ctx_ts, bar_ts.to_datetime64(), side="right")) - 1
        mac_pos = int(np.searchsorted(mac_ts, bar_ts.to_datetime64(), side="right")) - 1
        if ctx_pos < 30 or mac_pos < 30:
            i += 1
            continue

        ctx_bias = classify_row_bias(context_df.iloc[ctx_pos])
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

        rem_weight = 1.0
        realized_r = 0.0
        hit_tp1 = False
        hit_tp2 = False
        active_sl = sl
        exit_bar = min(end_idx - 1, i + max_hold_bars)

        for j in range(i + 1, min(end_idx, i + max_hold_bars + 1)):
            h = float(primary_df["high"].iloc[j])
            l = float(primary_df["low"].iloc[j])
            c = float(primary_df["close"].iloc[j])

            if direction == "BUY":
                if l <= active_sl:
                    exit_p = active_sl - cost_half
                    realized_r += rem_weight * ((exit_p - fill_entry) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
                    break
                if not hit_tp1 and h >= tp1:
                    hit_tp1 = True
                    w = tp_weights[0]
                    realized_r += w * ((tp1 - cost_half - fill_entry) / risk_dist)
                    rem_weight -= w
                    active_sl = max(active_sl, fill_entry)
                if not hit_tp2 and h >= tp2:
                    hit_tp2 = True
                    w = tp_weights[1]
                    realized_r += w * ((tp2 - cost_half - fill_entry) / risk_dist)
                    rem_weight -= w
                    active_sl = max(active_sl, tp1)
                if h >= tp3:
                    realized_r += rem_weight * ((tp3 - cost_half - fill_entry) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
                    break
                if j == min(end_idx - 1, i + max_hold_bars):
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
                    w = tp_weights[0]
                    realized_r += w * ((fill_entry - (tp1 + cost_half)) / risk_dist)
                    rem_weight -= w
                    active_sl = min(active_sl, fill_entry)
                if not hit_tp2 and l <= tp2:
                    hit_tp2 = True
                    w = tp_weights[1]
                    realized_r += w * ((fill_entry - (tp2 + cost_half)) / risk_dist)
                    rem_weight -= w
                    active_sl = min(active_sl, tp1)
                if l <= tp3:
                    realized_r += rem_weight * ((fill_entry - (tp3 + cost_half)) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
                    break
                if j == min(end_idx - 1, i + max_hold_bars):
                    realized_r += rem_weight * ((fill_entry - (c + cost_half)) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j

        risk_frac = GLOBAL_CONFIG["risk_per_trade_pct"] / 100.0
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
    macro_df: pd.DataFrame,
    sym_cfg: Dict[str, Any],
    mode_cfg: Dict[str, Any],
    auditor: ForensicAuditor,
) -> Dict[str, Any]:
    n = len(primary_df)
    split_idx = max(80, int(n * GLOBAL_CONFIG["is_split_ratio"]))
    split_idx = min(split_idx, n - 25)

    best_params = {
        "sl_mult": float(mode_cfg["sl_atr_mult"]),
        "tp1_rr": float(mode_cfg["tp_rr"][0]),
        "min_score": int(mode_cfg["min_score"]),
    }
    best_is_res = simulate_backtest(
        primary_df, context_df, macro_df, 60, split_idx, sym_cfg, mode_cfg,
        best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"],
    )
    best_obj = -1e9

    if GLOBAL_CONFIG["enable_grid_search"]:
        for sl_m in mode_cfg["grid_sl_mults"]:
            for tp1_r in mode_cfg["grid_tp1_rrs"]:
                for sc_min in mode_cfg["grid_min_scores"]:
                    res = simulate_backtest(
                        primary_df, context_df, macro_df, 60, split_idx, sym_cfg, mode_cfg,
                        float(sl_m), float(tp1_r), int(sc_min),
                    )
                    min_tr = int(GLOBAL_CONFIG["min_is_trades"])
                    sample_penalty = 0.0 if res["trades"] >= min_tr else (min_tr - res["trades"]) * 4.5
                    dd_penalty = res["max_drawdown_pct"] * 1.55
                    pf_capped = min(res["profit_factor"], 3.5)
                    obj = (
                        (res["expectancy_r"] * 22.0)
                        + (res["t_stat_r"] * 3.5)
                        + (pf_capped * 7.5)
                        + (res["net_return_pct"] * 0.30)
                        - dd_penalty
                        - sample_penalty
                    )
                    if obj > best_obj:
                        best_obj = obj
                        best_is_res = res
                        best_params = {"sl_mult": float(sl_m), "tp1_rr": float(tp1_r), "min_score": int(sc_min)}

    oos_res = simulate_backtest(
        primary_df, context_df, macro_df, split_idx, n, sym_cfg, mode_cfg,
        best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"],
    )

    is_healthy = (
        oos_res["trades"] >= GLOBAL_CONFIG["min_oos_trades"]
        and oos_res["profit_factor"] >= GLOBAL_CONFIG["min_oos_profit_factor"]
        and oos_res["expectancy_r"] >= GLOBAL_CONFIG["min_oos_expectancy_r"]
    )
    audit_status = "VALIDATED_OOS" if is_healthy else "OOS_EDGE_UNPROVEN"
    auditor.log(
        "BACKTEST_VALIDATION",
        symbol,
        mode,
        mode_cfg["primary_tf"],
        audit_status,
        f"IS={best_is_res['trades']}t(PF:{best_is_res['profit_factor']}), OOS={oos_res['trades']}t(PF:{oos_res['profit_factor']}, E:{oos_res['expectancy_r']:+.3f}R)",
        {
            "best_params": best_params,
            "in_sample": {k: v for k, v in best_is_res.items() if k != "equity_curve"},
            "out_of_sample": {k: v for k, v in oos_res.items() if k != "equity_curve"},
        },
    )

    return {
        "symbol": symbol,
        "mode": mode,
        "best_params": best_params,
        "is": best_is_res,
        "oos": oos_res,
        "oos_healthy": is_healthy,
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

        ax.plot(x_vals[: split_x + 1], combined_eq[: split_x + 1], color="#58a6ff", linewidth=1.8, label="In-Sample (65%)")
        if len(combined_eq) > split_x + 1:
            ax.plot(x_vals[split_x:], combined_eq[split_x:], color="#3fb950", linewidth=2.0, label="Out-of-Sample (35%)")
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
        f"Quant Walk-Forward Backtest (IS vs OOS + Spread/Slippage) | {utc_now().strftime('%Y-%m-%d %H:%M UTC')}",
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
# 9. KOMUNIKASI TELEGRAM, EXPONENTIAL BACKOFF, & PERINTAH /check
# ==============================================================================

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
        text.replace("<b>", "**")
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


def format_signal_notification(sig: Dict[str, Any], digits: int) -> str:
    now_hhmm = utc_now().strftime("%H:%M UTC")
    e_str = format_price(sig["entry"], digits)
    emin_str = format_price(sig["entry_min"], digits)
    emax_str = format_price(sig["entry_max"], digits)
    sl_str = format_price(sig["sl"], digits)
    tp1_str = format_price(sig["tp1"], digits)
    tp2_str = format_price(sig["tp2"], digits)
    tp3_str = format_price(sig["tp3"], digits)

    return (
        f"⚡ <b>{sig['symbol']} | {sig['mode']} | {sig['direction']}</b>\n"
        f"🎯 Entry: <code>{e_str}</code> | 🛑 SL: <code>{sl_str}</code>\n"
        f"✅ TP1: <code>{tp1_str}</code> | TP2: <code>{tp2_str}</code> | TP3: <code>{tp3_str}</code>\n"
        f"📐 Lot: <code>{sig['lot']:.2f}</code> ({GLOBAL_CONFIG['account_type']}) | Skor: <code>{sig['score']}/100</code> | Regime: <code>{sig['regime']}</code>\n"
        f"🔄 Trail: Aktif @ TP1 (BE) | 🕒 <code>{now_hhmm}</code>\n"
        f"📊 Zona: <code>{emin_str}-{emax_str}</code> | ER: <code>{sig['er']:.2f}</code> | OOS PF: <code>{sig['oos_pf']:.2f}</code> (<code>{sig['oos_exp']:+.2f}R</code>)"
    )


def process_telegram_check_command(
    db: SignalDatabase,
    snapshots: Dict[str, Dict[str, Any]],
) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    auth_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not auth_chat_id:
        return

    last_uid_str = db.get_state("last_telegram_update_id", "0")
    last_uid = int(last_uid_str) if last_uid_str and last_uid_str.isdigit() else 0

    data = _telegram_request(
        "getUpdates",
        {"offset": last_uid + 1, "limit": 25, "timeout": 1, "allowed_updates": ["message"]},
        timeout=8.0,
    )
    if not data:
        return

    updates = data.get("result", [])
    if not updates:
        return

    max_uid = last_uid
    check_requested = False

    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid > max_uid:
            max_uid = uid
        msg = upd.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", "")).strip()
        text = str(msg.get("text", "")).strip()
        if chat_id != auth_chat_id:
            continue
        cmd = text.split()[0].lower() if text else ""
        if cmd.startswith("/check") or cmd.startswith("/status"):
            check_requested = True

    if max_uid > last_uid:
        db.set_state("last_telegram_update_id", str(max_uid))

    if check_requested:
        lines = [f"📡 <b>QUANT STATUS MT5 HEADWAY</b> | 🕒 <code>{utc_now().strftime('%H:%M UTC')}</code>"]
        for symbol in SYMBOLS_CONFIG:
            snap = snapshots.get(symbol, {})
            if snap.get("outage"):
                lines.append(f"• <b>{symbol}</b>: <code>DATA_OUTAGE</code> ({snap.get('reason', 'N/A')})")
                continue
            digits = int(SYMBOLS_CONFIG[symbol]["digits"])
            price_str = format_price(float(snap.get("price", 0.0)), digits)
            src_tag = snap.get("primary_source", "UNKNOWN")
            mkt_status = snap.get("market_status", "OPEN")
            scalp = snap.get("SCALP", {})
            swing = snap.get("SWING", {})
            last_sig = db.get_last_signal(symbol)
            last_txt = (
                f"{last_sig['mode']} {last_sig['direction']} @ {format_price(float(last_sig['entry']), digits)}"
                if last_sig
                else "Belum ada"
            )
            lines.append(
                f"• <b>{symbol}</b> (<code>{price_str}</code> | {src_tag} | {mkt_status})\n"
                f"  SCALP: <code>{scalp.get('decision', 'NO_SIGNAL')}</code> ({scalp.get('score', 0)}/100) — {scalp.get('reason', '-')}\n"
                f"  SWING: <code>{swing.get('decision', 'NO_SIGNAL')}</code> ({swing.get('score', 0)}/100) — {swing.get('reason', '-')}\n"
                f"  Last: <code>{last_txt}</code>"
            )
        send_telegram_message("\n".join(lines), chat_id=auth_chat_id)


def notify_data_outage(db: SignalDatabase, details: str) -> None:
    last_alert = db.get_state("last_outage_alert_utc")
    now = utc_now()
    cooldown = int(GLOBAL_CONFIG["outage_alert_cooldown_min"])
    if last_alert:
        try:
            prev_dt = datetime.fromisoformat(last_alert.replace("Z", "+00:00"))
            if (now - prev_dt).total_seconds() < cooldown * 60:
                return
        except ValueError:
            pass

    msg = (
        f"⚠️ <b>DATA_OUTAGE | NO_SIGNAL</b>\n"
        f"Feed data publik gagal, kosong, atau stale.\n"
        f"Detail: <code>{details[:240]}</code>\n"
        f"🕒 <code>{now.strftime('%H:%M UTC')}</code> | Keluar aman (exit 0)."
    )
    if send_telegram_message(msg):
        db.set_state("last_outage_alert_utc", now.strftime("%Y-%m-%dT%H:%M:%SZ"))


# ==============================================================================
# 10. ORKESTRASI UTAMA SERVERLESS
# ==============================================================================

def run_pipeline() -> int:
    auditor = ForensicAuditor()
    db = SignalDatabase(GLOBAL_CONFIG["db_path"])
    snapshots: Dict[str, Dict[str, Any]] = {}
    bt_results: List[Dict[str, Any]] = []
    outage_reasons: List[str] = []
    signals_sent_this_run = 0
    btc_high_vol_stress = False

    try:
        daily_count = db.count_signals_today_utc()
        macro_events = fetch_high_impact_events(db, auditor)

        needed_tfs = sorted(
            {
                MODE_CONFIG["SCALP"]["primary_tf"],
                MODE_CONFIG["SCALP"]["context_tf"],
                MODE_CONFIG["SCALP"]["macro_tf"],
                MODE_CONFIG["SWING"]["primary_tf"],
                MODE_CONFIG["SWING"]["context_tf"],
                MODE_CONFIG["SWING"]["macro_tf"],
            }
        )

        for symbol, sym_cfg in SYMBOLS_CONFIG.items():
            market_open, mkt_reason = is_market_open(sym_cfg["market_type"])
            raw_frames, tf_sources, live_bbo, sym_outages = fetch_symbol_timeframes_with_failover(
                symbol, needed_tfs, sym_cfg, market_open, auditor
            )
            if raw_frames is None:
                outage_reasons.extend(sym_outages)
                snapshots[symbol] = {"outage": True, "reason": sym_outages[-1] if sym_outages else "OUTAGE"}
                continue

            tick_size = float(sym_cfg["tick_size"])
            tf_frames = {tf: compute_indicators(df_tf, tick_size) for tf, df_tf in raw_frames.items()}

            m5_df = tf_frames[MODE_CONFIG["SCALP"]["primary_tf"]]
            latest_candle_price = float(m5_df["close"].iloc[-1])
            if symbol == "BTCUSD":
                m5_closed = m5_df.iloc[get_closed_bar_index(m5_df, "M5")]
                btc_high_vol_stress = classify_regime(m5_closed) == "HIGH_VOL_SPIKE"

            live_spread: Optional[float] = None
            if live_bbo is not None and market_open:
                latest_live_price = (live_bbo[0] + live_bbo[1]) * 0.5
                live_spread = max(tick_size, live_bbo[1] - live_bbo[0])
            else:
                latest_live_price = latest_candle_price

            news_blocked, news_reason = check_news_blackout(sym_cfg["currencies"], macro_events)
            mkt_status_str = news_reason if news_blocked else ("OPEN" if market_open else mkt_reason)

            snapshots[symbol] = {
                "outage": False,
                "price": latest_live_price,
                "primary_source": tf_sources.get(MODE_CONFIG["SCALP"]["primary_tf"], "UNKNOWN"),
                "market_status": mkt_status_str,
                "sources": tf_sources,
            }

            for mode_name, mode_cfg in MODE_CONFIG.items():
                p_tf = mode_cfg["primary_tf"]
                c_tf = mode_cfg["context_tf"]
                m_tf = mode_cfg["macro_tf"]

                p_df = tf_frames[p_tf]
                c_df = tf_frames[c_tf]
                m_df = tf_frames[m_tf]

                bt = optimize_and_validate(symbol, mode_name, p_df, c_df, m_df, sym_cfg, mode_cfg, auditor)
                bt_results.append(bt)

                if not market_open:
                    eval_res = {"decision": "NO_SIGNAL", "reason": f"MARKET_CLOSED ({mkt_reason})", "regime": "CLOSED", "score": 0, "zscore": 0.0}
                    snapshots[symbol][mode_name] = eval_res
                    auditor.log("SIGNAL_EVALUATION", symbol, mode_name, p_tf, "NO_SIGNAL", eval_res["reason"])
                    continue

                if news_blocked and sym_cfg["market_type"] != "CRYPTO_24_7":
                    eval_res = {"decision": "NO_SIGNAL", "reason": news_reason, "regime": "NEWS_BLACKOUT", "score": 0, "zscore": 0.0}
                    snapshots[symbol][mode_name] = eval_res
                    auditor.log("SIGNAL_EVALUATION", symbol, mode_name, p_tf, "NO_SIGNAL", eval_res["reason"])
                    continue

                if is_rollover_illiquid_window(sym_cfg["market_type"], mode_name):
                    eval_res = {"decision": "NO_SIGNAL", "reason": "ILLIQUID_ROLLOVER_UTC (21:00-00:30)", "regime": "ROLLOVER", "score": 0, "zscore": 0.0}
                    snapshots[symbol][mode_name] = eval_res
                    auditor.log("SIGNAL_EVALUATION", symbol, mode_name, p_tf, "NO_SIGNAL", eval_res["reason"])
                    continue

                closed_idx = get_closed_bar_index(p_df, p_tf)
                closed_ts = p_df["timestamp"].iloc[closed_idx]
                ctx_bias = get_tf_bias(c_df, closed_ts)
                mac_bias = get_tf_bias(m_df, closed_ts)

                best_p = bt["best_params"]
                eff_min_score = best_p["min_score"] + (6 if (symbol == "ETHUSD" and btc_high_vol_stress) else 0)

                eval_res = evaluate_setup_at_index(
                    p_df,
                    closed_idx,
                    ctx_bias,
                    mac_bias,
                    sym_cfg,
                    mode_cfg,
                    sl_mult_override=best_p["sl_mult"],
                    tp1_rr_override=best_p["tp1_rr"],
                    min_score_override=eff_min_score,
                    live_spread_override=live_spread,
                )

                # Strict Out-of-Sample Statistical Edge Gate (skeptis terhadap edge yang belum teruji OOS)
                if eval_res["decision"] in ("BUY", "SELL") and GLOBAL_CONFIG["enforce_oos_gate"] and not bt["oos_healthy"]:
                    oos = bt["oos"]
                    eval_res = {
                        "decision": "NO_SIGNAL",
                        "reason": f"OOS_EDGE_UNPROVEN (OOS={oos['trades']}t, PF={oos['profit_factor']:.2f}, E={oos['expectancy_r']:+.2f}R)",
                        "regime": eval_res["regime"],
                        "score": eval_res["score"],
                        "zscore": eval_res["zscore"],
                    }

                # Guard batas zona entry valid terhadap harga terkini
                if eval_res["decision"] in ("BUY", "SELL"):
                    if not (eval_res["entry_min"] <= latest_live_price <= eval_res["entry_max"]):
                        eval_res = {
                            "decision": "NO_SIGNAL",
                            "reason": f"OUTSIDE_VALID_ENTRY_ZONE (live={format_price(latest_live_price, int(sym_cfg['digits']))})",
                            "regime": eval_res["regime"],
                            "score": eval_res["score"],
                            "zscore": eval_res["zscore"],
                        }

                # Guard korelasi grup (cegah double-exposure searah pada aset berkorelasi dalam 90 menit)
                if eval_res["decision"] in ("BUY", "SELL"):
                    corr_group = ("BTCUSD", "ETHUSD") if symbol in ("BTCUSD", "ETHUSD") else ("EURUSD", "XAUUSD")
                    if db.has_recent_correlated_signal(corr_group, eval_res["direction"], window_min=90):
                        eval_res = {
                            "decision": "NO_SIGNAL",
                            "reason": f"CORRELATED_EXPOSURE_GUARD ({corr_group})",
                            "regime": eval_res["regime"],
                            "score": eval_res["score"],
                            "zscore": eval_res["zscore"],
                        }

                # Guard cooldown, anti-flip-flop, & kuota harian
                if eval_res["decision"] in ("BUY", "SELL"):
                    if daily_count >= GLOBAL_CONFIG["max_daily_signals_total"]:
                        eval_res = {
                            "decision": "NO_SIGNAL",
                            "reason": "DAILY_SIGNAL_CAP_REACHED",
                            "regime": eval_res["regime"],
                            "score": eval_res["score"],
                            "zscore": eval_res["zscore"],
                        }
                    else:
                        ok_cd, cd_reason = db.check_cooldown_and_flipflop(
                            symbol,
                            mode_name,
                            eval_res["direction"],
                            int(mode_cfg["cooldown_minutes"]),
                            int(mode_cfg["anti_flip_flop_minutes"]),
                        )
                        if not ok_cd:
                            eval_res = {
                                "decision": "NO_SIGNAL",
                                "reason": cd_reason,
                                "regime": eval_res["regime"],
                                "score": eval_res["score"],
                                "zscore": eval_res["zscore"],
                            }

                snapshots[symbol][mode_name] = eval_res

                if eval_res["decision"] in ("BUY", "SELL"):
                    sig_payload = {
                        "timestamp_utc": closed_ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "symbol": symbol,
                        "mode": mode_name,
                        "direction": eval_res["direction"],
                        "entry": eval_res["entry"],
                        "entry_min": eval_res["entry_min"],
                        "entry_max": eval_res["entry_max"],
                        "sl": eval_res["sl"],
                        "tp1": eval_res["tp1"],
                        "tp2": eval_res["tp2"],
                        "tp3": eval_res["tp3"],
                        "lot": eval_res["lot"],
                        "score": eval_res["score"],
                        "regime": eval_res["regime"],
                        "zscore": eval_res["zscore"],
                        "er": eval_res["er"],
                        "oos_pf": bt["oos"]["profit_factor"],
                        "oos_exp": bt["oos"]["expectancy_r"],
                    }

                    msg = format_signal_notification(sig_payload, int(sym_cfg["digits"]))
                    send_telegram_message(msg)
                    send_discord_message(msg)
                    db.record_signal(sig_payload)
                    daily_count += 1
                    signals_sent_this_run += 1

                    auditor.log(
                        "SIGNAL_DISPATCHED",
                        symbol,
                        mode_name,
                        p_tf,
                        eval_res["direction"],
                        eval_res["reason"],
                        sig_payload,
                    )
                else:
                    auditor.log(
                        "SIGNAL_EVALUATION",
                        symbol,
                        mode_name,
                        p_tf,
                        "NO_SIGNAL",
                        eval_res["reason"],
                        {"score": eval_res.get("score", 0), "regime": eval_res.get("regime", "-")},
                    )

        if bt_results:
            render_backtest_chart(bt_results, GLOBAL_CONFIG["chart_path"])
            if GLOBAL_CONFIG["send_chart_on_signal"] and signals_sent_this_run > 0:
                send_telegram_photo(
                    GLOBAL_CONFIG["chart_path"],
                    f"📈 Quant Backtest IS vs OOS MT5 Headway ({utc_now().strftime('%Y-%m-%d %H:%M UTC')})",
                )

        process_telegram_check_command(db, snapshots)

        if len(outage_reasons) == len(SYMBOLS_CONFIG) or (
            outage_reasons and all(snapshots.get(s, {}).get("outage") for s in SYMBOLS_CONFIG)
        ):
            notify_data_outage(db, " | ".join(outage_reasons))
            auditor.log("PIPELINE_STATUS", "ALL", "ALL", "ALL", "NO_SIGNAL", "DATA_OUTAGE_SAFE_EXIT")
            db.save_audit_entries(auditor.entries)
            return 0

        if outage_reasons:
            notify_data_outage(db, " | ".join(outage_reasons))

        db.save_audit_entries(auditor.entries)
        return 0

    except Exception as exc:
        err_trace = traceback.format_exc()
        logger.error("Fatal pipeline error: %s\n%s", exc, err_trace)
        auditor.log("SYSTEM_ERROR", "ALL", "ALL", "ALL", "ERROR", str(exc))
        try:
            db.save_audit_entries(auditor.entries)
        except Exception:
            pass
        send_telegram_message(
            f"🚨 <b>BOT_ERROR</b>\n<code>{str(exc)[:280]}</code>\n🕒 <code>{utc_now().strftime('%H:%M UTC')}</code>"
        )
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(run_pipeline())
