#!/usr/bin/env python3
"""
Quantitative XAUUSD Signal Bot — V6.0 Battle-Ready (Forensic-Hardened)
Symbol  : XAUUSD only
Core    : Zero-lookahead EURUSD H4 macro filter + Winsorized VWAP pullback + Structure bias
Strategy: 5-factor confluence, mode-preserving TP ladder, London/NY session filter
Engine  : Keep-Alive parallel fetch, live BBO spread & drift guard, vectorized OOS walk-forward
Security: Strict env/input bounds, SSRF & payload caps, authorized Telegram chat whitelist
"""

from __future__ import annotations

import concurrent.futures
import html
import ipaddress
import json
import logging
import math
import os
import sqlite3
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from io import StringIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter

# ==============================================================================
# 1. KONFIGURASI & VALIDASI KETAT
# ==============================================================================

EPS: float = 1e-10


def _env_float(name: str, default: float, min_val: float, max_val: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError as exc:
        raise ValueError(f"Config error: {name}='{raw}' bukan float valid") from exc
    if not math.isfinite(val) or val < min_val or val > max_val:
        raise ValueError(f"Config error: {name}={val} di luar batas [{min_val}, {max_val}]")
    return val


def _env_int(name: str, default: int, min_val: int, max_val: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError as exc:
        raise ValueError(f"Config error: {name}='{raw}' bukan integer valid") from exc
    if val < min_val or val > max_val:
        raise ValueError(f"Config error: {name}={val} di luar batas [{min_val}, {max_val}]")
    return val


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"Config error: {name}='{raw}' bukan boolean valid (true/false)")


def load_validated_config() -> Dict[str, Any]:
    acct_type = os.getenv("ACCOUNT_TYPE", "CENT").strip().upper()
    if acct_type not in ("CENT", "STANDARD"):
        raise ValueError(f"Config error: ACCOUNT_TYPE='{acct_type}' harus CENT atau STANDARD")

    balance = _env_float("ACCOUNT_BALANCE_USD", 28.24, 1.0, 10_000_000.0)
    risk_pct = _env_float("RISK_PER_TRADE_PCT", 1.5, 0.1, 5.0)
    max_risk_pct = _env_float("MAX_ACTUAL_RISK_PCT", 2.6, risk_pct, 10.0)
    max_margin_pct = _env_float("MAX_MARGIN_USAGE_PCT", 40.0, 5.0, 80.0)

    allowed_chats_raw = os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "").strip()
    primary_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    allowed_chats: Set[str] = {
        c.strip() for c in allowed_chats_raw.split(",") if c.strip()
    }
    if primary_chat:
        allowed_chats.add(primary_chat)

    return {
        "db_path": os.getenv("DB_PATH", "trading_signals.db").strip() or "trading_signals.db",
        "chart_path": os.getenv("CHART_PATH", "backtest_performance.png").strip() or "backtest_performance.png",
        "data_dir": os.getenv("DATA_DIR", "data").strip() or "data",
        "account_type": acct_type,
        "account_balance_usd": balance,
        "risk_per_trade_pct": risk_pct,
        "max_actual_risk_pct": max_risk_pct,
        "max_margin_usage_pct": max_margin_pct,
        "max_daily_signals_total": _env_int("MAX_DAILY_SIGNALS_TOTAL", 6, 1, 50),
        "public_data_base_url": os.getenv("PUBLIC_DATA_BASE_URL", "").strip().rstrip("/"),
        "allow_private_feed_urls": _env_bool("ALLOW_PRIVATE_FEED_URLS", False),
        "max_http_payload_bytes": _env_int("MAX_HTTP_PAYLOAD_BYTES", 10 * 1024 * 1024, 65536, 50 * 1024 * 1024),
        "http_timeout_sec": _env_float("HTTP_TIMEOUT_SEC", 6.0, 2.0, 30.0),
        "outage_alert_cooldown_min": _env_int("OUTAGE_ALERT_COOLDOWN_MIN", 45, 5, 1440),
        "is_split_ratio": _env_float("IS_SPLIT_RATIO", 0.60, 0.40, 0.80),
        "min_is_trades": _env_int("MIN_IS_TRADES", 6, 2, 100),
        "min_is_profit_factor": _env_float("MIN_IS_PF", 0.95, 0.5, 5.0),
        "min_oos_trades_scalp": _env_int("MIN_OOS_TRADES_SCALP", 4, 2, 100),
        "min_oos_trades_swing": _env_int("MIN_OOS_TRADES_SWING", 3, 2, 100),
        "min_oos_profit_factor": _env_float("MIN_OOS_PF", 1.10, 0.8, 5.0),
        "min_oos_expectancy_r": _env_float("MIN_OOS_EXP_R", 0.05, -0.5, 3.0),
        "min_fold_trades_for_gate": _env_int("MIN_FOLD_TRADES_FOR_GATE", 3, 1, 50),
        "max_fold_negative_r": _env_float("MAX_FOLD_NEG_R", -0.25, -2.0, 0.0),
        "validation_ttl_hours": _env_int("VALIDATION_TTL_HOURS", 12, 1, 168),
        "raw_ohlcv_ttl_hours": _env_int("RAW_OHLCV_TTL_HOURS", 12, 1, 168),
        "is_oos_divergence_pf_low": _env_float("IS_OOS_DIV_PF_LOW", 0.80, 0.1, 2.0),
        "is_oos_divergence_pf_high": _env_float("IS_OOS_DIV_PF_HIGH", 2.50, 1.2, 10.0),
        "enforce_oos_gate": _env_bool("ENFORCE_OOS_GATE", True),
        "enable_grid_search": _env_bool("ENABLE_GRID_SEARCH", True),
        "enable_news_blackout": _env_bool("ENABLE_NEWS_BLACKOUT", True),
        "news_before_min": _env_int("NEWS_BEFORE_MIN", 30, 5, 180),
        "news_after_min": _env_int("NEWS_AFTER_MIN", 45, 5, 180),
        "max_bt_bars": _env_int("MAX_BT_BARS", 5000, 350, 20000),
        "max_live_spot_drift_atr": _env_float("MAX_LIVE_SPOT_DRIFT_ATR", 0.35, 0.05, 1.5),
        "max_basis_offset_usd": _env_float("MAX_BASIS_OFFSET_USD", 120.0, 5.0, 250.0),
        "telegram_allowed_chat_ids": allowed_chats,
    }


GLOBAL_CONFIG: Dict[str, Any] = load_validated_config()

_IS_CENT = GLOBAL_CONFIG["account_type"] == "CENT"
_CENT_SCALE = 0.01 if _IS_CENT else 1.0

SYMBOLS_CONFIG: Dict[str, Dict[str, Any]] = {
    "XAUUSD": {
        "market_type": "METALS_5D",
        "currencies": ("USD",),
        "digits": 2,
        "tick_size": 0.01,
        "tick_value_usd": _env_float("TICK_VAL_XAUUSD", 1.0 * _CENT_SCALE, 0.0001, 100.0),
        "contract_size_usd_units": _env_float("CONTRACT_UNITS_XAUUSD", 100.0 * _CENT_SCALE, 0.01, 1000.0),
        "leverage": _env_float("LEV_METALS", 200.0, 1.0, 2000.0),
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": _env_int("SPREAD_PTS_XAUUSD", 42, 1, 1000),
        "slippage_points": _env_int("SLIPPAGE_PTS_XAUUSD", 15, 0, 500),
        "min_stop_ticks": 250,
        "max_spread_to_sl_ratio": 0.18,
        "max_single_bar_jump_pct": 0.05,
        "yahoo_symbol": "GC=F",
        "yahoo_spot_symbol": "XAUUSD=X",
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
        "min_score": 70,
        "cooldown_minutes": 60,
        "anti_flip_flop_minutes": 120,
        "sl_atr_mult": 1.50,
        "max_sl_atr_mult": 2.20,
        "tp_rr": (1.00, 1.80, 2.80),
        "tp_weights": (0.35, 0.40, 0.25),
        "min_adx": 18.0,
        "min_er": 0.22,
        "vwap_proximity_atr": 0.90,
        "vwap_max_dist_atr": 1.85,
        "entry_zone_atr_mult": 0.25,
        "entry_zone_max_pct": 0.0035,
        "grid_sl_mults": [1.30, 1.50, 1.70],
        "grid_tp1_rrs": [0.95, 1.05, 1.20],
        "grid_min_scores": [68, 72],
        "max_hold_bars": 24,
        "cooldown_bars": 2,
        "require_eurusd_alignment": False,
    },
    "SWING": {
        "label": "SWING",
        "primary_tf": "H1",
        "context_tf": "H4",
        "macro_tf": "H4",
        "min_score": 72,
        "cooldown_minutes": 240,
        "anti_flip_flop_minutes": 480,
        "sl_atr_mult": 1.80,
        "max_sl_atr_mult": 2.40,
        "tp_rr": (1.20, 2.20, 3.60),
        "tp_weights": (0.35, 0.40, 0.25),
        "min_adx": 18.0,
        "min_er": 0.22,
        "vwap_proximity_atr": 0.85,
        "vwap_max_dist_atr": 1.85,
        "entry_zone_atr_mult": 0.25,
        "entry_zone_max_pct": 0.0050,
        "grid_sl_mults": [1.60, 1.80, 2.00],
        "grid_tp1_rrs": [1.10, 1.20, 1.35],
        "grid_min_scores": [70, 74],
        "max_hold_bars": 60,
        "cooldown_bars": 2,
        "require_eurusd_alignment": True,
    },
}

TIMEFRAME_SECONDS: Dict[str, int] = {"M5": 300, "M15": 900, "H1": 3600, "H4": 14400}
MIN_BARS_REQUIRED: Dict[str, int] = {"M5": 400, "M15": 320, "H1": 220, "H4": 120}
MAX_STALE_MULTIPLIER: float = 4.0
MAX_WEEKEND_STALE_SEC: float = 64.0 * 3600.0
MAX_IDENTICAL_BARS: int = 8


# ==============================================================================
# 2. LOGGING, AUDIT & THREAD-SAFE HTTP POOL
# ==============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S UTC",
)
logging.Formatter.converter = time.gmtime
logger = logging.getLogger("quant_signal_bot_v6")

_thread_local = threading.local()


def _get_http_session() -> requests.Session:
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=0)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update({"User-Agent": "Mozilla/5.0 (compatible; QuantHeadwayBot/6.0)"})
        _thread_local.session = sess
    return sess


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
        self._lock = threading.Lock()
        self.entries: List[AuditEntry] = []

    def log(self, category: str, symbol: str, mode: str, timeframe: str,
            status: str, reason: str, details: Optional[Dict[str, Any]] = None) -> None:
        entry = AuditEntry(
            timestamp_utc=utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            category=category, symbol=symbol, mode=mode, timeframe=timeframe,
            status=status, reason=reason, details=details or {},
        )
        with self._lock:
            self.entries.append(entry)
        forensic_audit_log(entry)

    def drain(self) -> List[AuditEntry]:
        with self._lock:
            drained = list(self.entries)
            self.entries.clear()
            return drained


def forensic_audit_log(entry: AuditEntry) -> None:
    payload = {
        "ts": entry.timestamp_utc, "cat": entry.category, "sym": entry.symbol,
        "mode": entry.mode, "tf": entry.timeframe, "status": entry.status,
        "reason": entry.reason, "details": entry.details,
    }
    logger.info("FORENSIC_AUDIT | %s", json.dumps(payload, ensure_ascii=False, default=str))


# ==============================================================================
# 3. UTILITAS WAKTU, KILLZONE, PRESISI, LOT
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
    """SCALP restricted to active London + NY overlap liquidity (07:00-17:00 UTC)."""
    if market_type == "CRYPTO_24_7" or mode_label != "SCALP":
        return True
    return 7 <= dt_utc.hour < 17


def round_to_tick(price: float, tick_size: float, digits: int) -> float:
    if not math.isfinite(price) or not math.isfinite(tick_size) or tick_size <= 0 or digits < 0:
        raise ValueError(f"Invalid price/tick_size: price={price}, tick_size={tick_size}, digits={digits}")
    d_price = Decimal(f"{price:.10f}")
    d_tick = Decimal(f"{tick_size:.10f}".rstrip("0").rstrip(".") or "1")
    ticks = (d_price / d_tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    snapped = ticks * d_tick
    fmt = Decimal("1." + ("0" * digits)) if digits > 0 else Decimal("1")
    return float(snapped.quantize(fmt, rounding=ROUND_HALF_UP))


def format_price(price: float, digits: int) -> str:
    if not math.isfinite(price):
        return "NaN"
    if digits <= 0:
        return f"{int(round(price))}"
    return f"{price:.{digits}f}"


def quantize_lot(raw_lot: float, lot_min: float, lot_step: float, lot_max: float) -> float:
    if not math.isfinite(raw_lot) or raw_lot <= 0 or lot_step <= 0:
        return lot_min
    d_lot = Decimal(f"{raw_lot:.8f}")
    d_step = Decimal(f"{lot_step:.8f}")
    steps = (d_lot / d_step).to_integral_value(rounding=ROUND_DOWN)
    floored = float(steps * d_step)
    clamped = max(lot_min, min(lot_max, floored))
    return float(Decimal(f"{clamped:.8f}").quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def compute_discrete_tp_weights(
    lot: float, ideal_weights: Tuple[float, float, float]
) -> Tuple[float, float, float]:
    if lot <= 0.015:
        return (0.0, 1.0, 0.0)
    if lot <= 0.025:
        return (0.50, 0.50, 0.0)
    steps = max(3, int(round(Decimal(f"{lot:.2f}") / Decimal("0.01"))))
    s1 = max(1, int(math.floor(steps * ideal_weights[0])))
    s2 = max(1, int(math.floor(steps * ideal_weights[1])))
    if s1 + s2 >= steps:
        s2 = max(1, steps - s1 - 1)
    s3 = max(1, steps - s1 - s2)
    total = float(s1 + s2 + s3)
    return (s1 / total, s2 / total, s3 / total)


def calculate_lot_and_risk(
    entry_price: float, sl_price: float, sym_cfg: Dict[str, Any],
    balance_usd: float, risk_pct: float,
) -> Tuple[float, float, float, float, bool, str]:
    if not (math.isfinite(entry_price) and math.isfinite(sl_price) and math.isfinite(balance_usd) and math.isfinite(risk_pct)):
        return float(sym_cfg["lot_min"]), 0.0, 0.0, 0.0, False, "NON_FINITE_RISK_INPUT"
    if balance_usd <= 0 or risk_pct <= 0:
        return float(sym_cfg["lot_min"]), 0.0, 0.0, 0.0, False, "NON_POSITIVE_BALANCE_OR_RISK"

    tick_size = float(sym_cfg["tick_size"])
    tick_val_usd = float(sym_cfg["tick_value_usd"])
    contract_units = float(sym_cfg["contract_size_usd_units"])
    leverage = max(float(sym_cfg.get("leverage", 100.0)), 1.0)

    stop_dist = abs(entry_price - sl_price)
    if stop_dist <= EPS or tick_size <= EPS or tick_val_usd <= EPS:
        return float(sym_cfg["lot_min"]), 0.0, 0.0, 0.0, False, "INVALID_STOP_OR_TICK_VAL"

    stop_ticks = stop_dist / tick_size
    risk_per_lot_usd = stop_ticks * tick_val_usd

    target_risk_usd = balance_usd * (risk_pct / 100.0)
    raw_lot = target_risk_usd / max(risk_per_lot_usd, EPS)
    lot = quantize_lot(raw_lot, float(sym_cfg["lot_min"]),
                       float(sym_cfg["lot_step"]), float(sym_cfg["lot_max"]))
    actual_risk_usd = lot * risk_per_lot_usd
    actual_risk_pct = (actual_risk_usd / balance_usd) * 100.0

    notional_usd = lot * contract_units * entry_price
    est_margin_usd = notional_usd / leverage
    margin_pct = (est_margin_usd / balance_usd) * 100.0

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
    direction: str, entry: float, sl: float, tp1: float, tp2: float, tp3: float,
    min_stop_dist: float,
) -> Tuple[bool, str]:
    values = [entry, sl, tp1, tp2, tp3]
    if any(not math.isfinite(v) or v <= 0 for v in values):
        return False, "NON_FINITE_OR_NON_POSITIVE_PRICE"
    tol = min_stop_dist * 1e-6
    if direction == "BUY":
        if not (sl < entry < tp1 < tp2 < tp3):
            return False, "ORDER_BROKEN_BUY"
        if (entry - sl) < min_stop_dist - tol:
            return False, "SL_TOO_TIGHT_BUY"
        if (tp1 - entry) < min_stop_dist - tol:
            return False, "TP1_TOO_TIGHT_BUY"
    elif direction == "SELL":
        if not (sl > entry > tp1 > tp2 > tp3):
            return False, "ORDER_BROKEN_SELL"
        if (sl - entry) < min_stop_dist - tol:
            return False, "SL_TOO_TIGHT_SELL"
        if (entry - tp1) < min_stop_dist - tol:
            return False, "TP1_TOO_TIGHT_SELL"
    else:
        return False, f"UNKNOWN_DIRECTION:{direction}"
    return True, "VALID_PRICE_ORDER"


# ==============================================================================
# 4. DATABASE (INDEXED & THREAD-SAFE)
# ==============================================================================

class SignalDatabase:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        db_parent = Path(db_path).parent
        if str(db_parent) not in ("", "."):
            db_parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self.conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA busy_timeout=10000;")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp_utc TEXT NOT NULL, symbol TEXT NOT NULL, mode TEXT NOT NULL,
                    direction TEXT NOT NULL, entry REAL NOT NULL, entry_min REAL NOT NULL,
                    entry_max REAL NOT NULL, sl REAL NOT NULL, tp1 REAL NOT NULL,
                    tp2 REAL NOT NULL, tp3 REAL NOT NULL, lot REAL NOT NULL,
                    score INTEGER NOT NULL, regime TEXT NOT NULL, zscore REAL NOT NULL,
                    oos_pf REAL NOT NULL, status TEXT NOT NULL DEFAULT 'SENT',
                    created_at TEXT NOT NULL
                );
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_signals_created_at ON signals(created_at);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_signals_sym_id ON signals(symbol, id DESC);")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS cooldowns (
                    symbol TEXT NOT NULL, mode TEXT NOT NULL,
                    last_signal_utc TEXT NOT NULL, last_direction TEXT NOT NULL,
                    consecutive_signals INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (symbol, mode)
                );
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS bot_state (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
                );
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp_utc TEXT NOT NULL, category TEXT NOT NULL,
                    symbol TEXT NOT NULL, mode TEXT NOT NULL, timeframe TEXT NOT NULL,
                    status TEXT NOT NULL, reason TEXT NOT NULL, details_json TEXT NOT NULL
                );
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs(timestamp_utc);")
            self.conn.commit()

    def get_state(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._lock:
            row = self.conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_state(self, key: str, value: str) -> None:
        now_str = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            self.conn.execute(
                "INSERT INTO bot_state (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at;",
                (key, value, now_str),
            )
            self.conn.commit()

    def count_signals_today_utc(self) -> int:
        today_prefix = utc_now().strftime("%Y-%m-%d")
        with self._lock:
            row = self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM signals WHERE created_at >= ? AND created_at < ?",
                (f"{today_prefix}T00:00:00Z", f"{today_prefix}T99:99:99Z"),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def get_cooldown_info(self, symbol: str, mode: str) -> Optional[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM cooldowns WHERE symbol = ? AND mode = ?",
                (symbol, mode),
            ).fetchone()

    def check_cooldown_and_flipflop(
        self, symbol: str, mode: str, candidate_direction: str,
        cooldown_minutes: int, anti_flip_flop_minutes: int,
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
        with self._lock:
            prev = self.conn.execute(
                "SELECT last_direction, consecutive_signals FROM cooldowns WHERE symbol = ? AND mode = ?",
                (sig["symbol"], sig["mode"]),
            ).fetchone()
            consec = int(prev["consecutive_signals"]) + 1 if (
                prev and prev["last_direction"] == sig["direction"]
            ) else 1
            self.conn.execute(
                "INSERT INTO signals (timestamp_utc, symbol, mode, direction, entry, "
                "entry_min, entry_max, sl, tp1, tp2, tp3, lot, score, regime, zscore, "
                "oos_pf, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    sig["timestamp_utc"], sig["symbol"], sig["mode"], sig["direction"],
                    sig["entry"], sig["entry_min"], sig["entry_max"], sig["sl"],
                    sig["tp1"], sig["tp2"], sig["tp3"], sig["lot"], sig["score"],
                    sig["regime"], sig["zscore"], sig["oos_pf"], "SENT", now_str,
                ),
            )
            self.conn.execute(
                "INSERT INTO cooldowns (symbol, mode, last_signal_utc, last_direction, "
                "consecutive_signals) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(symbol, mode) DO UPDATE SET "
                "last_signal_utc = excluded.last_signal_utc, "
                "last_direction = excluded.last_direction, "
                "consecutive_signals = excluded.consecutive_signals;",
                (sig["symbol"], sig["mode"], now_str, sig["direction"], consec),
            )
            self.conn.commit()

    def get_last_signal(self, symbol: str) -> Optional[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM signals WHERE symbol = ? ORDER BY id DESC LIMIT 1",
                (symbol,),
            ).fetchone()

    def save_audit_entries(self, entries: List[AuditEntry]) -> None:
        if not entries:
            return
        rows = [
            (e.timestamp_utc, e.category, e.symbol, e.mode, e.timeframe,
             e.status, e.reason, json.dumps(e.details, ensure_ascii=False, default=str))
            for e in entries
        ]
        with self._lock:
            self.conn.executemany(
                "INSERT INTO audit_logs (timestamp_utc, category, symbol, mode, "
                "timeframe, status, reason, details_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            self.conn.execute(
                "DELETE FROM audit_logs WHERE id NOT IN "
                "(SELECT id FROM audit_logs ORDER BY id DESC LIMIT 2500)"
            )
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()


# ==============================================================================
# 5. KALENDER MAKRO & REAL-TIME DATA FEED (PARALLEL + SSRF-SAFE)
# ==============================================================================

def _is_safe_public_url(url: str) -> Tuple[bool, str]:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False, "INVALID_URL"
    if parsed.scheme.lower() not in ("http", "https"):
        return False, "UNSUPPORTED_SCHEME"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "MISSING_HOST"
    if GLOBAL_CONFIG["allow_private_feed_urls"]:
        return True, "OK"
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or host.endswith(".local"):
        return False, "BLOCKED_PRIVATE_HOST"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False, "BLOCKED_PRIVATE_IP"
    except ValueError:
        pass
    return True, "OK"


def _http_get_json(url: str, params: Optional[Dict[str, Any]] = None,
                   timeout: float = 6.0, retries: int = 2) -> Optional[Any]:
    sess = _get_http_session()
    max_bytes = int(GLOBAL_CONFIG["max_http_payload_bytes"])
    backoff = 0.4
    for attempt in range(retries + 1):
        try:
            resp = sess.get(url, params=params, timeout=timeout)
            if resp.status_code == 200:
                if len(resp.content) > max_bytes:
                    logger.warning("HTTP payload melebihi batas %d bytes: %s", max_bytes, url)
                    return None
                return resp.json()
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(backoff)
                backoff *= 2.0
                continue
            return None
        except (requests.RequestException, ValueError):
            if attempt < retries:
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
    raw = _http_get_json("https://nfs.faireconomy.media/ff_calendar_thisweek.json",
                         timeout=min(float(GLOBAL_CONFIG["http_timeout_sec"]), 6.0), retries=1)
    if isinstance(raw, list):
        filtered: List[Dict[str, Any]] = []
        for ev in raw:
            if (str(ev.get("impact", "")).strip() == "High"
                    and str(ev.get("country", "")).strip() == "USD"):
                dt_str = str(ev.get("date", "")).strip()
                try:
                    ev_utc = datetime.fromisoformat(dt_str).astimezone(timezone.utc)
                    filtered.append({
                        "title": str(ev.get("title", "Macro Event"))[:120],
                        "country": "USD",
                        "utc": ev_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    })
                except ValueError:
                    continue
        db.set_state("ff_calendar_cache_json", json.dumps(filtered))
        db.set_state("ff_calendar_cached_at", now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        return filtered
    auditor.log("MACRO_CALENDAR", "ALL", "ALL", "ALL", "WARN",
                "Economic calendar unavailable; using cached or empty")
    try:
        return json.loads(cached_json) if cached_json else []
    except json.JSONDecodeError:
        return []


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


def _fetch_yahoo_chart_ohlcv(yahoo_sym: str, tf: str, timeout: float,
                             drop_forming_h4: bool = False) -> Optional[pd.DataFrame]:
    cfg_map = {
        "M5": ("5m", "1mo"),
        "M15": ("15m", "60d"),
        "H1": ("1h", "6mo"),
        "H4": ("1h", "1y"),
    }
    iv, rng = cfg_map[tf]
    data = None
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        data = _http_get_json(
            f"https://{host}/v8/finance/chart/{yahoo_sym}",
            params={"interval": iv, "range": rng}, timeout=timeout, retries=1,
        )
        if data:
            break
    if not data:
        return None
    try:
        res = data["chart"]["result"][0]
        ts_list = res["timestamp"]
        q = res["indicators"]["quote"][0]
        df = pd.DataFrame({
            "timestamp": pd.to_datetime(ts_list, unit="s", utc=True),
            "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
            "volume": q.get("volume", [0] * len(ts_list)),
        }).dropna(subset=["timestamp", "open", "high", "low", "close"])
        if df.empty:
            return None
        raw_latest_close = float(df["close"].iloc[-1])

        if tf == "H4":
            df = (
                df.set_index("timestamp")
                .resample("4h", label="left", closed="left")
                .agg({"open": "first", "high": "max", "low": "min",
                      "close": "last", "volume": "sum"})
                .dropna(subset=["open", "high", "low", "close"])
                .reset_index()
            )
            if drop_forming_h4 and len(df) >= 2:
                last_open = df["timestamp"].iloc[-1].to_pydatetime()
                if (utc_now() - last_open).total_seconds() < 14400 - 10:
                    df = df.iloc[:-1].reset_index(drop=True)
        else:
            # Deduplicate Yahoo unaligned intraday quote ticks (e.g. :16:02 V=0 H==L) onto tf_sec grid
            tf_sec = TIMEFRAME_SECONDS[tf]
            ts_sec_arr = _series_to_epoch_sec(df["timestamp"])
            buckets: Dict[int, Dict[str, Any]] = {}
            opens_a = df["open"].to_numpy(dtype=np.float64)
            highs_a = df["high"].to_numpy(dtype=np.float64)
            lows_a = df["low"].to_numpy(dtype=np.float64)
            closes_a = df["close"].to_numpy(dtype=np.float64)
            vols_a = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0).to_numpy(dtype=np.float64)
            for k in range(len(df)):
                t_sec = int(ts_sec_arr[k])
                aligned_sec = (t_sec // tf_sec) * tf_sec
                is_exact = (t_sec % tf_sec) == 0
                o_k, h_k, l_k, c_k, v_k = float(opens_a[k]), float(highs_a[k]), float(lows_a[k]), float(closes_a[k]), float(vols_a[k])
                prev = buckets.get(aligned_sec)
                if prev is None:
                    buckets[aligned_sec] = {
                        "open": o_k, "high": h_k, "low": l_k, "close": c_k, "volume": v_k,
                    }
                elif not is_exact and v_k <= 0.0 and abs(h_k - l_k) <= EPS:
                    continue
                else:
                    prev["high"] = max(prev["high"], h_k)
                    prev["low"] = min(prev["low"], l_k)
                    prev["close"] = c_k
                    prev["volume"] += max(v_k, 0.0)
            sorted_keys = sorted(buckets.keys())
            df = pd.DataFrame({
                "timestamp": pd.to_datetime(sorted_keys, unit="s", utc=True),
                "open": [buckets[k]["open"] for k in sorted_keys],
                "high": [buckets[k]["high"] for k in sorted_keys],
                "low": [buckets[k]["low"] for k in sorted_keys],
                "close": [buckets[k]["close"] for k in sorted_keys],
                "volume": [buckets[k]["volume"] for k in sorted_keys],
            })
        df.attrs["raw_latest_close"] = raw_latest_close
        return df
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _fetch_swissquote_bbo(base: str, quote: str, timeout: float) -> Optional[Tuple[float, float, str]]:
    """
    Returns (bid, ask, profile_summary) with outlier & crossed-book filtering.
    """
    data = _http_get_json(
        f"https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/{base}/{quote}",
        timeout=timeout, retries=1,
    )
    if not isinstance(data, list) or not data:
        return None
    candidates: List[Tuple[str, float, float, float]] = []
    for item in data:
        for p in item.get("spreadProfilePrices") or []:
            prof = str(p.get("spreadProfile", "")).lower()
            bid = p.get("bid")
            ask = p.get("ask")
            if (isinstance(bid, (int, float)) and isinstance(ask, (int, float))
                    and math.isfinite(bid) and math.isfinite(ask)
                    and bid > 0 and ask >= bid):
                mid = 0.5 * (float(bid) + float(ask))
                spread = float(ask) - float(bid)
                # Reject absurd spreads (> 1.5% of mid)
                if spread <= mid * 0.015:
                    candidates.append((prof, float(bid), float(ask), mid))
    if not candidates:
        return None

    mids = np.array([c[3] for c in candidates], dtype=np.float64)
    med_mid = float(np.median(mids))
    # Filter out outlier profiles deviating > 0.35% from consensus median
    consensus = [c for c in candidates if abs(c[3] - med_mid) <= med_mid * 0.0035]
    if not consensus:
        consensus = candidates

    for prof, bid, ask, _ in consensus:
        if "standard" in prof:
            return bid, ask, f"swissquote:{prof}"
    consensus.sort(key=lambda x: x[2] - x[1])
    mid_idx = len(consensus) // 2
    sel = consensus[mid_idx]
    return sel[1], sel[2], f"swissquote:{sel[0]}"


def _fetch_custom_http_feed(url: str, timeout: float) -> Optional[pd.DataFrame]:
    ok_url, url_reason = _is_safe_public_url(url)
    if not ok_url:
        logger.warning("Custom feed URL ditolak (%s): %s", url_reason, url)
        return None
    sess = _get_http_session()
    max_bytes = int(GLOBAL_CONFIG["max_http_payload_bytes"])
    try:
        resp = sess.get(url, timeout=timeout)
        if resp.status_code != 200 or len(resp.content) > max_bytes:
            return None
        txt = resp.text.strip()
        if not txt:
            return None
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
    raw_df: pd.DataFrame, symbol: str, tf: str, sym_cfg: Dict[str, Any],
    market_open: bool, auditor: ForensicAuditor,
    basis_offset: float = 0.0, allow_exchange_delay_sec: float = 0.0,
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

    df = df.replace([np.inf, -np.inf], np.nan)
    before_clean = len(df)
    df = df.dropna(subset=["timestamp", "open", "high", "low", "close"])
    df = df[(df["open"] > 0) & (df["high"] > 0) & (df["low"] > 0) & (df["close"] > 0)]
    df = df.drop_duplicates(subset=["timestamp"], keep="last")
    df = df.sort_values("timestamp").reset_index(drop=True)
    dropped_rows = before_clean - len(df)

    if before_clean > 0 and (dropped_rows / before_clean) > 0.15:
        return None, f"CORRUPTED_FEED_EXCESS_DROPS ({dropped_rows}/{before_clean})"
    if len(df) < MIN_BARS_REQUIRED[tf]:
        return None, f"INSUFFICIENT_BARS ({len(df)} < {MIN_BARS_REQUIRED[tf]})"

    # Check inverted high < low BEFORE clamping
    inverted_ratio = float((df["high"] < df["low"] - EPS).mean())
    if inverted_ratio > 0.02:
        return None, f"CORRUPTED_INVERTED_BARS ({inverted_ratio:.1%})"

    if abs(basis_offset) > EPS:
        if not math.isfinite(basis_offset) or abs(basis_offset) > float(GLOBAL_CONFIG["max_basis_offset_usd"]):
            return None, f"BASIS_OFFSET_OUT_OF_RANGE ({basis_offset:+.2f})"
        for col in ("open", "high", "low", "close"):
            df[col] = df[col] + basis_offset

    df["high"] = np.maximum(df["high"], np.maximum(df["open"], df["close"]))
    df["low"] = np.minimum(df["low"], np.minimum(df["open"], df["close"]))

    if reject_excessive_flat_bars:
        flat_ratio = float(((df["high"] - df["low"]).tail(100) <= EPS).mean())
        if flat_ratio > 0.15:
            return None, f"EXCESSIVE_FLAT_BARS ({flat_ratio:.0%})"

    tick_size = float(sym_cfg["tick_size"])
    # Fix partial-zero volume distortion in VWAP
    zero_or_nan_ratio = float((df["volume"].isna() | (df["volume"] <= 0)).mean())
    if zero_or_nan_ratio > 0.30:
        bar_range = (df["high"] - df["low"]).abs()
        med_range = max(float(bar_range.median()), tick_size)
        df["volume"] = ((bar_range / med_range) * 150.0 + 50.0).round(2)
    else:
        med_vol = float(df["volume"].dropna().median()) if not df["volume"].dropna().empty else 100.0
        vol_clean = df["volume"].fillna(max(med_vol, 1.0)).clip(lower=1.0)
        p99_cap = max(float(vol_clean.quantile(0.99)) * 3.0, med_vol * 10.0, 10.0)
        df["volume"] = vol_clean.clip(upper=p99_cap)

    max_jump = float(sym_cfg["max_single_bar_jump_pct"])
    returns = df["close"].pct_change().abs().fillna(0.0)
    bar_ranges = (df["high"] - df["low"]).abs()
    local_med_atr = bar_ranges.rolling(20, min_periods=5).median().shift(1).bfill().clip(lower=tick_size)
    latest_jump = float(returns.iloc[-1])
    latest_range = float(bar_ranges.iloc[-1])
    latest_med = float(local_med_atr.iloc[-1])
    if latest_jump > max_jump and latest_range > 8.5 * latest_med:
        return None, "ANOMALY_SPIKE_LATEST"

    spike_mask = (returns > max_jump) & (bar_ranges > 9.0 * local_med_atr)
    spike_count = int(spike_mask.iloc[:-1].sum())
    if spike_count > 0:
        for idx in np.where(spike_mask.iloc[:-1].values)[0]:
            if idx > 0:
                prev_c = float(df.at[idx - 1, "close"])
                loc_atr = float(local_med_atr.iloc[idx])
                cap = prev_c * (1.0 + max_jump) if df.at[idx, "close"] > prev_c else prev_c * (1.0 - max_jump)
                df.at[idx, "close"] = cap
                df.at[idx, "high"] = min(float(df.at[idx, "high"]),
                                          max(float(df.at[idx, "open"]), cap) + 3.0 * loc_atr)
                df.at[idx, "low"] = max(float(df.at[idx, "low"]),
                                         min(float(df.at[idx, "open"]), cap) - 3.0 * loc_atr)

    tf_sec = TIMEFRAME_SECONDS[tf]
    last_ts = df["timestamp"].iloc[-1].to_pydatetime()
    age_sec = (utc_now() - last_ts).total_seconds()
    max_stale_sec = (
        tf_sec * MAX_STALE_MULTIPLIER + 180.0 + allow_exchange_delay_sec
        if market_open else MAX_WEEKEND_STALE_SEC
    )
    if age_sec > max_stale_sec:
        return None, f"STALE_TIMESTAMP (age={int(age_sec)}s > max={int(max_stale_sec)}s)"

    tail_closes = df["close"].tail(MAX_IDENTICAL_BARS)
    tail_ranges = (df["high"] - df["low"]).tail(MAX_IDENTICAL_BARS)
    if tail_closes.nunique() == 1 and (tail_ranges <= EPS).all():
        return None, "STALE_FLATLINE"

    if dropped_rows > 0 or spike_count > 0:
        auditor.log("DATA_HYGIENE", symbol, "ALL", tf, "SANITIZED",
                    "Cleaned bad rows or spikes",
                    {"dropped_rows": dropped_rows, "sanitized_spikes": spike_count, "bars": len(df)})
    return df, "OK"


# ==============================================================================
# 5b. RAW CACHE & BOUNDARY-AWARE EURUSD H4 MACRO FEED
# ==============================================================================

def _cache_raw_ohlcv(db: SignalDatabase, symbol: str, tf: str, df: pd.DataFrame) -> None:
    if df is None or df.empty:
        return
    try:
        payload = {
            "ts": utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last_bar": df["timestamp"].iloc[-1].strftime("%Y-%m-%dT%H:%M:%SZ"),
            "rows": df[["timestamp", "open", "high", "low", "close", "volume"]]
                     .assign(timestamp=lambda x: x["timestamp"].astype(str))
                     .to_dict(orient="records"),
        }
        db.set_state(f"raw_ohlcv_{symbol}_{tf}", json.dumps(payload, default=str))
    except Exception as exc:
        logger.warning("cache_raw_ohlcv gagal %s/%s: %s", symbol, tf, exc)


def _load_cached_ohlcv(db: SignalDatabase, symbol: str, tf: str,
                       ttl_hours: float = 12.0,
                       require_latest_h4_close: bool = False) -> Optional[pd.DataFrame]:
    raw = db.get_state(f"raw_ohlcv_{symbol}_{tf}")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        cache_ts = datetime.fromisoformat(str(parsed["ts"]).replace("Z", "+00:00"))
        now = utc_now()
        if (now - cache_ts).total_seconds() / 3600.0 > ttl_hours:
            return None
        if require_latest_h4_close and parsed.get("last_bar"):
            last_bar_dt = datetime.fromisoformat(str(parsed["last_bar"]).replace("Z", "+00:00"))
            # Expected most recent closed H4 bar open time
            expected_open_epoch = (int(now.timestamp()) // 14400 - 1) * 14400
            if int(last_bar_dt.timestamp()) < expected_open_epoch and (now.timestamp() - expected_open_epoch) > 14400 + 300:
                return None
        df = pd.DataFrame(parsed["rows"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
        for col in ("open", "high", "low", "close", "volume"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=["timestamp", "open", "high", "low", "close"])
        df = df.sort_values("timestamp").reset_index(drop=True)
        return df if not df.empty else None
    except (json.JSONDecodeError, KeyError, ValueError, TypeError):
        return None


def _fetch_eurusd_h4(db: SignalDatabase, auditor: ForensicAuditor) -> Optional[pd.DataFrame]:
    cfg = EURUSD_CFG
    cached = _load_cached_ohlcv(db, "EURUSD", "H4", ttl_hours=1.5, require_latest_h4_close=True)
    if cached is not None:
        return compute_indicators(cached, tick_size=float(cfg["tick_size"]))
    raw = _fetch_yahoo_chart_ohlcv(cfg["yahoo_symbol"], "H4",
                                   timeout=float(GLOBAL_CONFIG["http_timeout_sec"]),
                                   drop_forming_h4=True)
    if raw is None or raw.empty:
        auditor.log("MACRO_FEED", "EURUSD", "ALL", "H4", "DATA_OUTAGE", "FETCH_FAILED")
        return None
    clean, reason = sanitize_and_validate_ohlcv(
        raw, "EURUSD", "H4", cfg, market_open=True, auditor=auditor,
        allow_exchange_delay_sec=14400.0,
    )
    if clean is None:
        auditor.log("MACRO_FEED", "EURUSD", "ALL", "H4", "DATA_OUTAGE", reason)
        return None
    _cache_raw_ohlcv(db, "EURUSD", "H4", clean)
    return compute_indicators(clean, tick_size=float(cfg["tick_size"]))


def _series_to_epoch_sec(ts_series: pd.Series) -> np.ndarray:
    """Pandas 1.x/2.x/3.x unit-independent UTC epoch seconds array (int64)."""
    utc_s = pd.to_datetime(ts_series, utc=True)
    epoch = pd.Timestamp("1970-01-01T00:00:00Z")
    return ((utc_s - epoch) // pd.Timedelta(seconds=1)).to_numpy(dtype=np.int64)


def _ts_to_epoch_sec(ts: pd.Timestamp) -> int:
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return int(ts.timestamp())


def classify_eurusd_bias(eurusd_df: Optional[pd.DataFrame], bar_ts: pd.Timestamp, primary_tf: str) -> str:
    """
    ZERO-LOOKAHEAD: Uses get_closed_context_pos with unit-independent epoch seconds
    so EURUSD H4 bar must have closed at or before the primary bar's close time!
    """
    if eurusd_df is None or eurusd_df.empty:
        return "RANGE"
    eur_ts_sec = _series_to_epoch_sec(eurusd_df["timestamp"])
    idx = get_closed_context_pos(eur_ts_sec, bar_ts, primary_tf, "H4")
    if idx < 30:
        return "RANGE"
    return classify_row_bias(eurusd_df.iloc[idx])


# ==============================================================================
# 5c. PARALLEL TIMEFRAME FETCH & REAL-TIME BBO ANCHORING
# ==============================================================================

def _fetch_single_tf(
    symbol: str, tf: str, sym_cfg: Dict[str, Any], market_open: bool,
    live_bbo: Optional[Tuple[float, float, str]], timeout: float, auditor: ForensicAuditor,
) -> Tuple[str, Optional[pd.DataFrame], str, Optional[str]]:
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
                return tf, clean_df, "HTTP_CUSTOM", None
            failure_reasons.append(f"HTTP_CUSTOM:{reason}")

    # Primary/fallback Yahoo GC=F anchored to live Swissquote spot BBO
    raw_df = _fetch_yahoo_chart_ohlcv(sym_cfg["yahoo_symbol"], tf, timeout, drop_forming_h4=(tf == "H4"))
    if raw_df is not None:
        basis_adj = 0.0
        exchange_delay = 720.0
        abort_yahoo = False
        if live_bbo is not None and not raw_df.empty:
            spot_mid = (live_bbo[0] + live_bbo[1]) * 0.5
            raw_close_attr = raw_df.attrs.get("raw_latest_close")
            clean_close = pd.to_numeric(raw_df["close"], errors="coerce").dropna()
            if isinstance(raw_close_attr, (int, float)) and math.isfinite(float(raw_close_attr)) and float(raw_close_attr) > 0:
                last_gc = float(raw_close_attr)
                diff = spot_mid - last_gc
                max_basis = float(GLOBAL_CONFIG["max_basis_offset_usd"])
                if abs(diff) <= max_basis:
                    basis_adj = diff
                else:
                    failure_reasons.append(f"YAHOO_GC:BASIS_OUT_OF_RANGE({diff:+.2f})")
                    abort_yahoo = True
            elif not clean_close.empty:
                last_gc = float(clean_close.iloc[-1])
                diff = spot_mid - last_gc
                max_basis = float(GLOBAL_CONFIG["max_basis_offset_usd"])
                if abs(diff) <= max_basis:
                    basis_adj = diff
                else:
                    failure_reasons.append(f"YAHOO_GC:BASIS_OUT_OF_RANGE({diff:+.2f})")
                    abort_yahoo = True
        elif live_bbo is None and market_open:
            failure_reasons.append("YAHOO_GC:NO_SWISSQUOTE_BBO_TO_ANCHOR")
            abort_yahoo = True

        if not abort_yahoo:
            clean_df, reason = sanitize_and_validate_ohlcv(
                raw_df, symbol, tf, sym_cfg, market_open, auditor,
                basis_offset=basis_adj, allow_exchange_delay_sec=exchange_delay,
            )
            if clean_df is not None:
                return tf, clean_df, "YAHOO_GC_SPOT_ADJ", None
            failure_reasons.append(f"YAHOO_GC:{reason}")
    else:
        failure_reasons.append("YAHOO_GC:FETCH_FAILED")

    csv_path = Path(GLOBAL_CONFIG["data_dir"]) / f"{symbol}_{tf}.csv"
    if csv_path.exists():
        try:
            raw_local = pd.read_csv(csv_path)
            clean_df, reason = sanitize_and_validate_ohlcv(raw_local, symbol, tf, sym_cfg, market_open, auditor)
            if clean_df is not None:
                return tf, clean_df, "LOCAL_CSV", None
            failure_reasons.append(f"LOCAL_CSV:{reason}")
        except Exception as exc:
            failure_reasons.append(f"LOCAL_CSV:ERR({exc})")

    reason_str = "; ".join(failure_reasons) if failure_reasons else "NO_SOURCE_AVAILABLE"
    auditor.log("DATA_FEED", symbol, "ALL", tf, "DATA_OUTAGE", reason_str)
    return tf, loaded_df, loaded_src, reason_str


def fetch_symbol_timeframes_with_failover(
    symbol: str, needed_tfs: List[str], sym_cfg: Dict[str, Any],
    market_open: bool, auditor: ForensicAuditor,
    live_bbo: Optional[Tuple[float, float, str]] = None,
) -> Tuple[Dict[str, pd.DataFrame], Dict[str, str], Optional[Tuple[float, float, str]], Dict[str, str]]:
    timeout = float(GLOBAL_CONFIG["http_timeout_sec"])
    if live_bbo is None and "swissquote_pair" in sym_cfg:
        base_c, quote_c = sym_cfg["swissquote_pair"]
        live_bbo = _fetch_swissquote_bbo(base_c, quote_c, timeout=min(timeout, 5.0))

    frames: Dict[str, pd.DataFrame] = {}
    sources: Dict[str, str] = {}
    tf_errors: Dict[str, str] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(needed_tfs)))) as pool:
        futs = [
            pool.submit(_fetch_single_tf, symbol, tf, sym_cfg, market_open, live_bbo, timeout, auditor)
            for tf in needed_tfs
        ]
        for fut in concurrent.futures.as_completed(futs):
            tf, df, src, err = fut.result()
            if df is not None:
                frames[tf] = df
                sources[tf] = src
            elif err:
                tf_errors[tf] = err

    return frames, sources, live_bbo, tf_errors


# ==============================================================================
# 6. INDIKATOR & STRUKTUR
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
    tstats[window - 1:] = t_arr
    return pd.Series(tstats, index=series.index).replace([np.inf, -np.inf], 0.0).fillna(0.0)


def compute_indicators(df: pd.DataFrame, tick_size: float) -> pd.DataFrame:
    out = df.copy()
    close, high, low, open_p, vol = out["close"], out["high"], out["low"], out["open"], out["volume"]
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
    tr_smooth = out["atr14"]
    out["plus_di"] = 100.0 * (plus_dm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / tr_smooth)
    out["minus_di"] = 100.0 * (minus_dm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / tr_smooth)
    dx = 100.0 * ((out["plus_di"] - out["minus_di"]).abs() / (out["plus_di"] + out["minus_di"] + EPS))
    out["adx14"] = dx.ewm(alpha=1.0 / 14.0, adjust=False).mean().fillna(15.0)

    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    out["rsi14"] = 100.0 - (100.0 / (1.0 + (gain / (loss + EPS))))

    roll_mean = close.rolling(20, min_periods=10).mean()
    roll_std = close.rolling(20, min_periods=10).std(ddof=0)
    out["zscore20"] = ((close - roll_mean) / (roll_std + EPS)).fillna(0.0)

    vol_mean = vol.rolling(20, min_periods=10).mean()
    vol_std = vol.rolling(20, min_periods=10).std(ddof=0)
    out["vol_z20"] = ((vol - vol_mean) / (vol_std + EPS)).fillna(0.0)

    tp = (high + low + close) / 3.0
    out["rvwap24"] = (
        (tp * vol).rolling(24, min_periods=5).sum()
        / (vol.rolling(24, min_periods=5).sum() + EPS)
    ).fillna(close)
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


def analyze_structure_arrays(
    highs: np.ndarray, lows: np.ndarray, closes: np.ndarray,
    end_idx: int, left: int = 3, right: int = 3, lookback: int = 75,
) -> Dict[str, Any]:
    start_idx = max(0, end_idx - lookback)
    swing_highs: List[float] = []
    swing_lows: List[float] = []
    max_center = end_idx - right
    for i in range(start_idx + left, max_center + 1):
        win_h = highs[i - left:i + right + 1]
        win_l = lows[i - left:i + right + 1]
        hi = highs[i]
        lo = lows[i]
        if hi == np.max(win_h) and np.sum(win_h == hi) == 1:
            swing_highs.append(float(hi))
        if lo == np.min(win_l) and np.sum(win_l == lo) == 1:
            swing_lows.append(float(lo))

    last_sh = swing_highs[-1] if swing_highs else float(np.max(highs[start_idx:end_idx]))
    prev_sh = swing_highs[-2] if len(swing_highs) >= 2 else last_sh
    last_sl = swing_lows[-1] if swing_lows else float(np.min(lows[start_idx:end_idx]))
    prev_sl = swing_lows[-2] if len(swing_lows) >= 2 else last_sl
    cur_close = float(closes[end_idx])
    prev_close = float(closes[max(0, end_idx - 1)])

    prior_bias = "RANGE"
    if len(swing_highs) >= 2 and len(swing_lows) >= 2:
        if last_sh > prev_sh and last_sl >= prev_sl:
            prior_bias = "BULL"
        elif last_sl < prev_sl and last_sh <= prev_sh:
            prior_bias = "BEAR"

    bos, choch, fresh_break = "NONE", "NONE", False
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
        "bias": effective_bias, "prior_bias": prior_bias, "bos": bos,
        "choch": choch, "fresh_break": fresh_break,
        "last_swing_high": last_sh, "last_swing_low": last_sl,
    }


def classify_regime_vals(adx: float, atr: float, atr_rank: float,
                         c_range: float, er20: float, vr4: float, tstat: float) -> str:
    abs_t = abs(tstat)
    if atr_rank > 0.96 or c_range > 3.5 * atr:
        return "HIGH_VOL_SPIKE"
    if (er20 < 0.16 and vr4 < 0.85) or (adx < 14.0 and abs_t < 1.0):
        return "CHOPPY"
    if atr_rank > 0.62 and er20 >= 0.30 and vr4 >= 1.05 and abs_t >= 2.0:
        return "BREAKOUT"
    if adx >= 18.0 and er20 >= 0.22 and abs_t >= 1.5:
        return "TREND"
    return "RANGE"


def classify_row_bias(row: pd.Series) -> str:
    ema21, ema50 = float(row["ema21"]), float(row["ema50"])
    close_p, atr = float(row["close"]), float(row["atr14"])
    tstat = float(row["slope_tstat20"])
    if not all(math.isfinite(x) for x in (ema21, ema50, close_p, atr, tstat)):
        return "RANGE"
    sep = (ema21 - ema50) / max(atr, EPS)
    if (sep > 0.18 and close_p > ema50) or (tstat >= 2.2 and close_p > ema21):
        return "BULL"
    if (sep < -0.18 and close_p < ema50) or (tstat <= -2.2 and close_p < ema21):
        return "BEAR"
    return "RANGE"


def get_closed_bar_index(df: pd.DataFrame, tf: str) -> int:
    if len(df) < 3:
        return len(df) - 1
    tf_sec = TIMEFRAME_SECONDS[tf]
    now_sec = int(utc_now().timestamp())
    ts_sec_arr = _series_to_epoch_sec(df["timestamp"])
    for idx in range(len(df) - 1, -1, -1):
        if int(ts_sec_arr[idx]) + tf_sec <= now_sec - 5:
            return idx
    return 0


def get_closed_context_pos(ctx_ts_sec: np.ndarray, primary_open_ts: pd.Timestamp,
                           primary_tf: str, context_tf: str) -> int:
    cutoff_open_sec = (
        _ts_to_epoch_sec(primary_open_ts)
        + TIMEFRAME_SECONDS[primary_tf]
        - TIMEFRAME_SECONDS[context_tf]
    )
    return int(np.searchsorted(ctx_ts_sec, cutoff_open_sec, side="right")) - 1


# ==============================================================================
# 7. MESIN EVALUASI V6.0 — NaN-IMMUNE, LIVE SPREAD & ENTRY DRIFT GUARD
# ==============================================================================

def _resolve_tp_rr_ladder(mode_cfg: Dict[str, Any], tp1_rr_override: Optional[float]) -> Tuple[float, float, float]:
    base_tp1, base_tp2, base_tp3 = mode_cfg["tp_rr"]
    if tp1_rr_override is None:
        return float(base_tp1), float(base_tp2), float(base_tp3)
    tp1 = float(tp1_rr_override)
    scale = tp1 / max(float(base_tp1), EPS)
    return tp1, round(float(base_tp2) * scale, 4), round(float(base_tp3) * scale, 4)


def evaluate_setup_core(
    vals: Dict[str, float],
    struct: Dict[str, Any],
    context_bias: str,
    eurusd_bias: str,
    sym_cfg: Dict[str, Any],
    mode_cfg: Dict[str, Any],
    sl_mult_override: Optional[float] = None,
    tp1_rr_override: Optional[float] = None,
    min_score_override: Optional[int] = None,
    live_bbo: Optional[Tuple[float, float, str]] = None,
) -> Dict[str, Any]:
    required_nums = (
        vals["adx14"], vals["atr14"], vals["atr_rank"], vals["zscore20"],
        vals["vol_z20"], vals["vwap_dist_atr"], vals["er20"], vals["vr4"],
        vals["slope_tstat20"], vals["ema9"], vals["ema21"], vals["ema50"],
        vals["rvwap24"], vals["high"], vals["low"],
        vals["close"], vals["open"], vals["candle_range"], vals["lower_wick"], vals["upper_wick"],
    )
    if not all(math.isfinite(x) for x in required_nums):
        return {"decision": "NO_SIGNAL", "reason": "NON_FINITE_INDICATOR",
                "regime": "UNKNOWN", "score": 0, "zscore": 0.0, "er": 0.0}

    adx = vals["adx14"]
    atr = vals["atr14"]
    atr_rank = vals["atr_rank"]
    zscore = vals["zscore20"]
    vol_z = vals["vol_z20"]
    vwap_dist_atr = vals["vwap_dist_atr"]
    er20 = vals["er20"]
    vr4 = vals["vr4"]
    tstat = vals["slope_tstat20"]
    ema9, ema21, ema50 = vals["ema9"], vals["ema21"], vals["ema50"]
    rvwap24 = vals["rvwap24"]
    high_p, low_p = vals["high"], vals["low"]
    close_p, open_p = vals["close"], vals["open"]
    lower_wick, upper_wick, candle_range = vals["lower_wick"], vals["upper_wick"], vals["candle_range"]

    regime = classify_regime_vals(adx, atr, atr_rank, candle_range, er20, vr4, tstat)
    min_score = int(min_score_override if min_score_override is not None else mode_cfg["min_score"])
    sl_mult = float(sl_mult_override if sl_mult_override is not None else mode_cfg["sl_atr_mult"])
    max_sl_mult = float(mode_cfg["max_sl_atr_mult"])
    tp_rr = _resolve_tp_rr_ladder(mode_cfg, tp1_rr_override)

    if regime in ("CHOPPY", "HIGH_VOL_SPIKE"):
        return {"decision": "NO_SIGNAL", "reason": f"REGIME_FILTER ({regime}, ER={er20:.2f})",
                "regime": regime, "score": 0, "zscore": zscore, "er": er20}
    if adx < float(mode_cfg["min_adx"]):
        return {"decision": "NO_SIGNAL", "reason": f"ADX_LOW ({adx:.1f} < {mode_cfg['min_adx']})",
                "regime": regime, "score": 0, "zscore": zscore, "er": er20}
    if er20 < float(mode_cfg["min_er"]):
        return {"decision": "NO_SIGNAL", "reason": f"ER_LOW ({er20:.2f} < {mode_cfg['min_er']})",
                "regime": regime, "score": 0, "zscore": zscore, "er": er20}
    abs_vwap = abs(vwap_dist_atr)
    vwap_max = float(mode_cfg["vwap_max_dist_atr"])
    if abs_vwap > vwap_max:
        return {"decision": "NO_SIGNAL", "reason": f"VWAP_TOO_FAR ({vwap_dist_atr:+.2f} ATR > {vwap_max})",
                "regime": regime, "score": 0, "zscore": zscore, "er": er20}

    best_eval: Optional[Dict[str, Any]] = None
    proximity = float(mode_cfg["vwap_proximity_atr"])
    require_eur = bool(mode_cfg.get("require_eurusd_alignment", False))

    for direction in ("BUY", "SELL"):
        score = 0
        if direction == "BUY":
            if struct["bos"] == "BULL_BOS" or struct["choch"] == "BULL_CHOCH":
                score += 28 if struct["fresh_break"] else 22
            elif struct["bias"] == "BULL":
                score += 18
            elif struct["bias"] == "RANGE":
                score += 10
            else:
                continue

            if ema9 > ema21 > ema50 and tstat >= 1.4 and close_p > ema50:
                score += 24
            elif ema9 > ema21 and close_p > ema50:
                score += 18
            elif close_p > ema50 and ema21 > ema50:
                score += 12
            else:
                continue

            near_vwap = vwap_dist_atr <= proximity
            touched_value = low_p <= max(rvwap24, ema21) + 0.30 * atr
            if not near_vwap and not touched_value:
                continue
            if close_p <= open_p and (lower_wick / max(candle_range, EPS)) < 0.28:
                continue

            if context_bias == "BEAR":
                continue
            score += 18 if context_bias == "BULL" else 9

            if require_eur and eurusd_bias == "BEAR":
                continue
            score += 14 if eurusd_bias == "BULL" else (8 if eurusd_bias == "RANGE" else 0)
        else:
            if struct["bos"] == "BEAR_BOS" or struct["choch"] == "BEAR_CHOCH":
                score += 28 if struct["fresh_break"] else 22
            elif struct["bias"] == "BEAR":
                score += 18
            elif struct["bias"] == "RANGE":
                score += 10
            else:
                continue

            if ema9 < ema21 < ema50 and tstat <= -1.4 and close_p < ema50:
                score += 24
            elif ema9 < ema21 and close_p < ema50:
                score += 18
            elif close_p < ema50 and ema21 < ema50:
                score += 12
            else:
                continue

            near_vwap = vwap_dist_atr >= -proximity
            touched_value = high_p >= min(rvwap24, ema21) - 0.30 * atr
            if not near_vwap and not touched_value:
                continue
            if close_p >= open_p and (upper_wick / max(candle_range, EPS)) < 0.28:
                continue

            if context_bias == "BULL":
                continue
            score += 18 if context_bias == "BEAR" else 9

            if require_eur and eurusd_bias == "BULL":
                continue
            score += 14 if eurusd_bias == "BEAR" else (8 if eurusd_bias == "RANGE" else 0)

        if abs_vwap <= proximity:
            score += 14
        elif abs_vwap <= vwap_max * 0.85:
            score += 9
        else:
            score += 4

        if vol_z >= 0.2:
            score += 4
        elif vol_z >= -0.2:
            score += 2

        score = min(100, score)
        if best_eval is None or score > best_eval["score"]:
            best_eval = {"direction": direction, "score": int(score)}

    if best_eval is None:
        return {"decision": "NO_SIGNAL", "reason": "NO_DIRECTIONAL_CONFLUENCE",
                "regime": regime, "score": 0, "zscore": zscore, "er": er20}

    direction = best_eval["direction"]
    score = best_eval["score"]
    if score < min_score:
        return {"decision": "NO_SIGNAL", "reason": f"SCORE_BELOW_THRESHOLD ({score} < {min_score})",
                "regime": regime, "score": score, "zscore": zscore, "er": er20}

    digits = int(sym_cfg["digits"])
    tick_size = float(sym_cfg["tick_size"])
    default_spread = float(sym_cfg["spread_points"]) * tick_size
    live_spread = (live_bbo[1] - live_bbo[0]) if live_bbo is not None else default_spread
    spread_price = max(default_spread, live_spread) if live_bbo is not None else default_spread
    slippage_price = float(sym_cfg["slippage_points"]) * tick_size
    min_stop_dist = max(float(sym_cfg["min_stop_ticks"]) * tick_size, spread_price * 2.5)

    base_sl_dist = max(atr * sl_mult, min_stop_dist)
    max_sl_dist = max(atr * max_sl_mult, min_stop_dist * 1.4)

    bar_entry = round_to_tick(close_p, tick_size, digits)
    zone_half = min(atr * float(mode_cfg["entry_zone_atr_mult"]),
                    bar_entry * float(mode_cfg["entry_zone_max_pct"]))
    zone_half = max(zone_half, tick_size * 10.0)
    entry_min = round_to_tick(bar_entry - zone_half, tick_size, digits)
    entry_max = round_to_tick(bar_entry + zone_half, tick_size, digits)

    # Real-time live price drift guard & execution price anchoring
    entry = bar_entry
    if live_bbo is not None:
        live_bid, live_ask, _ = live_bbo
        live_exec = live_ask if direction == "BUY" else live_bid
        max_drift = max(zone_half, atr * float(GLOBAL_CONFIG["max_live_spot_drift_atr"]))
        if abs(live_exec - bar_entry) > max_drift:
            return {"decision": "NO_SIGNAL",
                    "reason": f"LIVE_PRICE_DRIFTED ({live_exec:.2f} vs bar={bar_entry:.2f})",
                    "regime": regime, "score": score, "zscore": zscore, "er": er20}
        entry = round_to_tick(live_exec, tick_size, digits)

    if direction == "BUY":
        struct_dist = (entry - float(struct["last_swing_low"])) + (0.20 * atr)
    else:
        struct_dist = (float(struct["last_swing_high"]) - entry) + (0.20 * atr)

    if struct_dist > max_sl_dist * 1.35:
        return {"decision": "NO_SIGNAL", "reason": "STRUCTURAL_SL_TOO_WIDE",
                "regime": regime, "score": score, "zscore": zscore, "er": er20}

    if 0.85 * base_sl_dist <= struct_dist <= max_sl_dist:
        raw_sl_dist = max(base_sl_dist, struct_dist)
    else:
        raw_sl_dist = (
            min(max_sl_dist, max(base_sl_dist, struct_dist))
            if struct_dist > max_sl_dist else base_sl_dist
        )

    if spread_price / max(raw_sl_dist, EPS) > float(sym_cfg["max_spread_to_sl_ratio"]):
        return {"decision": "NO_SIGNAL",
                "reason": f"SPREAD_TO_SL_TOO_HIGH (spread={spread_price:.2f}, sl={raw_sl_dist:.2f})",
                "regime": regime, "score": score, "zscore": zscore, "er": er20}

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
        return {"decision": "NO_SIGNAL", "reason": f"INVALID_PRICE_ORDER ({order_reason})",
                "regime": regime, "score": score, "zscore": zscore, "er": er20}

    lot, risk_usd, risk_pct_actual, margin_usd, ok_risk, risk_reason = calculate_lot_and_risk(
        entry, sl, sym_cfg, GLOBAL_CONFIG["account_balance_usd"],
        GLOBAL_CONFIG["risk_per_trade_pct"])
    if not ok_risk:
        return {"decision": "NO_SIGNAL", "reason": risk_reason,
                "regime": regime, "score": score, "zscore": zscore, "er": er20}

    tp_weights = compute_discrete_tp_weights(lot, mode_cfg["tp_weights"])
    return {
        "decision": direction, "reason": "VALID_SETUP",
        "direction": direction, "entry": entry, "entry_min": entry_min,
        "entry_max": entry_max, "sl": sl, "tp1": tp1, "tp2": tp2, "tp3": tp3,
        "lot": lot, "tp_weights": tp_weights, "risk_usd": risk_usd,
        "risk_pct": risk_pct_actual, "margin_usd": margin_usd, "score": score,
        "regime": regime, "zscore": round(zscore, 2), "er": round(er20, 2),
        "vr4": round(vr4, 2), "tstat": round(tstat, 2),
        "spread_price": round(spread_price, digits),
        "slippage_price": round(slippage_price, digits),
        "wick_tag": "CONFLUENCE_OK", "eurusd_bias": eurusd_bias,
    }


def evaluate_setup_at_index(
    primary_df: pd.DataFrame, end_idx: int, context_bias: str,
    eurusd_bias: str, sym_cfg: Dict[str, Any], mode_cfg: Dict[str, Any],
    sl_mult_override: Optional[float] = None, tp1_rr_override: Optional[float] = None,
    min_score_override: Optional[int] = None,
    live_bbo: Optional[Tuple[float, float, str]] = None,
) -> Dict[str, Any]:
    row = primary_df.iloc[end_idx]
    vals = {
        k: float(row[k]) for k in (
            "adx14", "atr14", "atr_rank", "zscore20", "vol_z20", "vwap_dist_atr",
            "er20", "vr4", "slope_tstat20", "ema9", "ema21", "ema50", "rvwap24",
            "high", "low", "close", "open", "candle_range", "lower_wick", "upper_wick",
        )
    }
    struct = analyze_structure_arrays(
        primary_df["high"].to_numpy(), primary_df["low"].to_numpy(),
        primary_df["close"].to_numpy(), end_idx,
    )
    return evaluate_setup_core(
        vals, struct, context_bias, eurusd_bias, sym_cfg, mode_cfg,
        sl_mult_override=sl_mult_override, tp1_rr_override=tp1_rr_override,
        min_score_override=min_score_override, live_bbo=live_bbo,
    )


# ==============================================================================
# 8. BACKTEST & OOS GATE (PRECOMPUTED ARRAYS — 15x FASTER, ZERO LOOKAHEAD)
# ==============================================================================

def _precompute_bt_context(
    primary_df: pd.DataFrame, context_df: pd.DataFrame,
    eurusd_df: Optional[pd.DataFrame], mode_cfg: Dict[str, Any],
) -> Dict[str, Any]:
    n = len(primary_df)
    p_tf, c_tf = mode_cfg["primary_tf"], mode_cfg["context_tf"]
    highs = primary_df["high"].to_numpy(dtype=np.float64)
    lows = primary_df["low"].to_numpy(dtype=np.float64)
    closes = primary_df["close"].to_numpy(dtype=np.float64)
    opens = primary_df["open"].to_numpy(dtype=np.float64)
    ts_series = primary_df["timestamp"]

    ctx_ts_sec = _series_to_epoch_sec(context_df["timestamp"])
    ctx_biases = [classify_row_bias(context_df.iloc[k]) for k in range(len(context_df))]

    eur_ts_sec = _series_to_epoch_sec(eurusd_df["timestamp"]) if eurusd_df is not None else None
    eur_biases = (
        [classify_row_bias(eurusd_df.iloc[k]) for k in range(len(eurusd_df))]
        if eurusd_df is not None else []
    )

    cols = {
        k: primary_df[k].to_numpy(dtype=np.float64)
        for k in ("adx14", "atr14", "atr_rank", "zscore20", "vol_z20", "vwap_dist_atr",
                  "er20", "vr4", "slope_tstat20", "ema9", "ema21", "ema50", "rvwap24",
                  "high", "low", "close", "open", "candle_range", "lower_wick", "upper_wick")
    }

    structs: List[Optional[Dict[str, Any]]] = [None] * n
    bar_ctx_bias: List[str] = ["RANGE"] * n
    bar_eur_bias: List[str] = ["RANGE"] * n
    bar_ctx_ok: List[bool] = [False] * n
    bar_liquid: List[bool] = [False] * n

    for idx in range(60, n):
        bar_ts = ts_series.iloc[idx]
        bar_liquid[idx] = is_scalp_session_liquid("METALS_5D", mode_cfg["label"], bar_ts.to_pydatetime())
        if not bar_liquid[idx]:
            continue
        c_pos = get_closed_context_pos(ctx_ts_sec, bar_ts, p_tf, c_tf)
        if c_pos < 30:
            continue
        bar_ctx_ok[idx] = True
        bar_ctx_bias[idx] = ctx_biases[c_pos]
        if eur_ts_sec is not None:
            # ZERO-LOOKAHEAD: H4 macro bar must be closed!
            e_pos = get_closed_context_pos(eur_ts_sec, bar_ts, p_tf, "H4")
            bar_eur_bias[idx] = eur_biases[e_pos] if e_pos >= 30 else "RANGE"
        structs[idx] = analyze_structure_arrays(highs, lows, closes, idx)

    return {
        "n": n, "opens": opens, "highs": highs, "lows": lows, "closes": closes,
        "cols": cols, "structs": structs, "ctx_bias": bar_ctx_bias,
        "eur_bias": bar_eur_bias, "ctx_ok": bar_ctx_ok, "liquid": bar_liquid,
    }


def simulate_backtest_precomputed(
    pre: Dict[str, Any], start_idx: int, end_idx: int,
    sym_cfg: Dict[str, Any], mode_cfg: Dict[str, Any],
    sl_mult: float, tp1_rr: float, min_score: int,
) -> Dict[str, Any]:
    tick_size = float(sym_cfg["tick_size"])
    spread_price = float(sym_cfg["spread_points"]) * tick_size
    slippage_price = float(sym_cfg["slippage_points"]) * tick_size
    cost_half = (spread_price * 0.5) + slippage_price

    opens, highs, lows, closes = pre["opens"], pre["highs"], pre["lows"], pre["closes"]
    cols = pre["cols"]

    equity, equity_curve, trade_r_list = 1.0, [1.0], []
    peak, max_dd = 1.0, 0.0
    i = max(start_idx, 60)
    cooldown_bars, max_hold_bars = int(mode_cfg["cooldown_bars"]), int(mode_cfg["max_hold_bars"])

    while i < end_idx - 2:
        if not pre["liquid"][i] or not pre["ctx_ok"][i] or pre["structs"][i] is None:
            i += 1
            continue

        vals = {k: float(arr[i]) for k, arr in cols.items()}
        sig = evaluate_setup_core(
            vals, pre["structs"][i], pre["ctx_bias"][i], pre["eur_bias"][i],
            sym_cfg, mode_cfg, sl_mult_override=sl_mult,
            tp1_rr_override=tp1_rr, min_score_override=min_score, live_bbo=None,
        )
        if sig["decision"] == "NO_SIGNAL":
            i += 1
            continue

        direction = sig["direction"]
        next_open = float(opens[i + 1])
        if not (sig["entry_min"] <= next_open <= sig["entry_max"]):
            i += 1
            continue

        fill_entry = next_open + cost_half if direction == "BUY" else next_open - cost_half
        sl = float(sig["sl"])
        tp1, tp2, tp3 = float(sig["tp1"]), float(sig["tp2"]), float(sig["tp3"])
        risk_dist = abs(fill_entry - sl)
        if risk_dist <= EPS:
            i += 1
            continue

        tp_weights = sig["tp_weights"]
        is_single_lot = sig["lot"] <= 0.015
        rem_weight = 1.0
        realized_r = 0.0
        hit_tp1, hit_tp2 = False, False
        active_sl = sl
        last_j = min(end_idx - 1, i + max_hold_bars)
        exit_bar = last_j
        be_trigger_1r = (
            (fill_entry + 1.00 * risk_dist) if direction == "BUY"
            else (fill_entry - 1.00 * risk_dist)
        )

        for j in range(i + 1, min(end_idx, i + max_hold_bars + 1)):
            h, l, c = float(highs[j]), float(lows[j]), float(closes[j])

            if is_single_lot:
                if direction == "BUY":
                    if l <= active_sl:
                        realized_r = (active_sl - cost_half - fill_entry) / risk_dist
                        exit_bar = j
                        break
                    if h >= tp2:
                        realized_r = (tp2 - cost_half - fill_entry) / risk_dist
                        exit_bar = j
                        break
                    if h >= tp1:
                        active_sl = max(active_sl, fill_entry + 0.35 * risk_dist + cost_half)
                    elif h >= be_trigger_1r:
                        active_sl = max(active_sl, fill_entry - 0.25 * risk_dist)
                else:
                    if h >= active_sl:
                        realized_r = (fill_entry - (active_sl + cost_half)) / risk_dist
                        exit_bar = j
                        break
                    if l <= tp2:
                        realized_r = (fill_entry - (tp2 + cost_half)) / risk_dist
                        exit_bar = j
                        break
                    if l <= tp1:
                        active_sl = min(active_sl, fill_entry - 0.35 * risk_dist - cost_half)
                    elif l <= be_trigger_1r:
                        active_sl = min(active_sl, fill_entry + 0.25 * risk_dist)
                if j == last_j:
                    realized_r = (
                        ((c - cost_half - fill_entry) / risk_dist) if direction == "BUY"
                        else ((fill_entry - (c + cost_half)) / risk_dist)
                    )
                    exit_bar = j
                continue

            if direction == "BUY":
                if l <= active_sl:
                    realized_r += rem_weight * (((active_sl - cost_half) - fill_entry) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
                    break
                if not hit_tp1 and h >= tp1:
                    hit_tp1 = True
                    w1 = tp_weights[0]
                    if w1 > 0:
                        realized_r += w1 * (((tp1 - cost_half) - fill_entry) / risk_dist)
                        rem_weight -= w1
                    active_sl = max(active_sl, fill_entry + cost_half)
                    # Conservative intrabar check: if bar closed/reversed back below BE after hitting TP1
                    if l <= active_sl and c < tp1 and rem_weight > EPS:
                        realized_r += rem_weight * (((active_sl - cost_half) - fill_entry) / risk_dist)
                        rem_weight = 0.0
                        exit_bar = j
                        break
                if not hit_tp2 and h >= tp2 and rem_weight > EPS:
                    hit_tp2 = True
                    w2 = min(rem_weight, tp_weights[1])
                    if w2 > 0:
                        realized_r += w2 * (((tp2 - cost_half) - fill_entry) / risk_dist)
                        rem_weight -= w2
                    active_sl = max(active_sl, tp1)
                    if rem_weight <= EPS:
                        exit_bar = j
                        break
                if h >= tp3 and rem_weight > EPS:
                    realized_r += rem_weight * (((tp3 - cost_half) - fill_entry) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
                    break
                if j == last_j and rem_weight > EPS:
                    realized_r += rem_weight * (((c - cost_half) - fill_entry) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j
            else:
                if h >= active_sl:
                    realized_r += rem_weight * ((fill_entry - (active_sl + cost_half)) / risk_dist)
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
                    if h >= active_sl and c > tp1 and rem_weight > EPS:
                        realized_r += rem_weight * ((fill_entry - (active_sl + cost_half)) / risk_dist)
                        rem_weight = 0.0
                        exit_bar = j
                        break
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
                if j == last_j and rem_weight > EPS:
                    realized_r += rem_weight * ((fill_entry - (c + cost_half)) / risk_dist)
                    rem_weight = 0.0
                    exit_bar = j

        risk_frac = float(sig["risk_pct"]) / 100.0
        equity *= max(0.05, 1.0 + realized_r * risk_frac)
        equity_curve.append(equity)
        trade_r_list.append(realized_r)
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / max(peak, EPS))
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
        "trades": trades, "wins": wins, "win_rate_pct": round(win_rate, 1),
        "profit_factor": round(pf, 2), "expectancy_r": round(expectancy_r, 3),
        "t_stat_r": round(t_stat_r, 2), "max_drawdown_pct": round(max_dd * 100.0, 2),
        "net_return_pct": round(net_ret_pct, 2), "equity_curve": equity_curve,
    }


def optimize_and_validate(
    symbol: str, mode: str, primary_df: pd.DataFrame,
    context_df: pd.DataFrame, eurusd_df: Optional[pd.DataFrame],
    sym_cfg: Dict[str, Any], mode_cfg: Dict[str, Any], auditor: ForensicAuditor,
) -> Dict[str, Any]:
    max_bars = int(GLOBAL_CONFIG["max_bt_bars"])
    bt_primary = (primary_df.tail(max_bars).reset_index(drop=True)
                  if len(primary_df) > max_bars else primary_df)
    n = len(bt_primary)
    split_idx = max(100, int(n * GLOBAL_CONFIG["is_split_ratio"]))
    split_idx = min(split_idx, n - 40)
    oos_mid_idx = split_idx + max(20, (n - split_idx) // 2)

    pre = _precompute_bt_context(bt_primary, context_df, eurusd_df, mode_cfg)

    default_params = {"sl_mult": float(mode_cfg["sl_atr_mult"]),
                      "tp1_rr": float(mode_cfg["tp_rr"][0]),
                      "min_score": int(mode_cfg["min_score"])}
    best_params = dict(default_params)
    best_is_res = simulate_backtest_precomputed(
        pre, 60, split_idx, sym_cfg, mode_cfg,
        best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"])

    if GLOBAL_CONFIG["enable_grid_search"]:
        grid_records = []
        for i_sl, sl_m in enumerate(mode_cfg["grid_sl_mults"]):
            for i_tp, tp1_r in enumerate(mode_cfg["grid_tp1_rrs"]):
                for i_sc, sc_min in enumerate(mode_cfg["grid_min_scores"]):
                    res = simulate_backtest_precomputed(
                        pre, 60, split_idx, sym_cfg, mode_cfg, float(sl_m), float(tp1_r), int(sc_min))
                    min_tr = int(GLOBAL_CONFIG["min_is_trades"])
                    sample_penalty = 0.0 if res["trades"] >= min_tr else (min_tr - res["trades"]) * 5.0
                    dd_penalty = res["max_drawdown_pct"] * 1.80
                    pf_capped = min(res["profit_factor"], 3.5)
                    raw_obj = (
                        (res["expectancy_r"] * 25.0) + (res["t_stat_r"] * 3.5)
                        + (pf_capped * 8.0) + (res["net_return_pct"] * 0.30)
                        - dd_penalty - sample_penalty
                    )
                    grid_records.append((
                        (i_sl, i_tp, i_sc),
                        {"sl_mult": float(sl_m), "tp1_rr": float(tp1_r), "min_score": int(sc_min)},
                        res, raw_obj))
        obj_map = {k: obj for k, _, _, obj in grid_records}
        best_plateau_obj = -1e9
        for (i_sl, i_tp, i_sc), params, res, raw_obj in grid_records:
            nbrs = [obj_map[(a, b, c)] for (a, b, c) in obj_map
                    if abs(a - i_sl) + abs(b - i_tp) + abs(c - i_sc) == 1]
            nbr_mean = float(np.mean(nbrs)) if nbrs else raw_obj
            plateau_obj = 0.70 * raw_obj + 0.30 * nbr_mean
            if plateau_obj > best_plateau_obj:
                best_plateau_obj = plateau_obj
                best_is_res = res
                best_params = params

    oos_res = simulate_backtest_precomputed(pre, split_idx, n, sym_cfg, mode_cfg,
                                            best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"])
    oos_f1 = simulate_backtest_precomputed(pre, split_idx, oos_mid_idx, sym_cfg, mode_cfg,
                                           best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"])
    oos_f2 = simulate_backtest_precomputed(pre, oos_mid_idx, n, sym_cfg, mode_cfg,
                                           best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"])

    min_oos_tr = int(GLOBAL_CONFIG["min_oos_trades_scalp"]
                     if mode == "SCALP" else GLOBAL_CONFIG["min_oos_trades_swing"])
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
            return False, f"COLLAPSE(E={e_r:+.2f}R)"
        return True, "OK"

    f1_ok, f1_tag = _fold_ok(oos_f1)
    f2_ok, f2_tag = _fold_ok(oos_f2)
    folds_non_collapsing = f1_ok and f2_ok

    min_is_tr = int(GLOBAL_CONFIG["min_is_trades"])
    is_tr_ok = best_is_res["trades"] >= min_is_tr
    is_pf_ok = best_is_res["profit_factor"] >= float(GLOBAL_CONFIG["min_is_profit_factor"])
    is_viable = is_tr_ok and is_pf_ok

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

    auditor.log("BACKTEST_VALIDATION", symbol, mode, mode_cfg["primary_tf"], audit_status,
                f"IS={best_is_res['trades']}t(PF:{best_is_res['profit_factor']:.2f}) | "
                f"OOS={oos_res['trades']}t(PF:{oos_res['profit_factor']:.2f}, "
                f"E:{oos_res['expectancy_r']:+.3f}R) | "
                f"F1({oos_f1['trades']}t):{oos_f1['expectancy_r']:+.2f}R[{f1_tag}] "
                f"F2({oos_f2['trades']}t):{oos_f2['expectancy_r']:+.2f}R[{f2_tag}] | "
                f"gate={'PASS' if is_healthy else gate_reason}",
                {"best_params": best_params,
                 "in_sample": {k: v for k, v in best_is_res.items() if k != "equity_curve"},
                 "out_of_sample": {k: v for k, v in oos_res.items() if k != "equity_curve"},
                 "oos_fold_1": {k: v for k, v in oos_f1.items() if k != "equity_curve"},
                 "oos_fold_2": {k: v for k, v in oos_f2.items() if k != "equity_curve"},
                 "gate_reason": gate_reason})

    is_oos_divergent = (
        best_is_res["profit_factor"] < float(GLOBAL_CONFIG["is_oos_divergence_pf_low"])
        and oos_res["profit_factor"] > float(GLOBAL_CONFIG["is_oos_divergence_pf_high"])
        and oos_res["trades"] >= min_oos_tr
    ) or (
        best_is_res["profit_factor"] > float(GLOBAL_CONFIG["is_oos_divergence_pf_high"])
        and oos_res["profit_factor"] < float(GLOBAL_CONFIG["is_oos_divergence_pf_low"])
    )
    if is_oos_divergent:
        auditor.log("REGIME_CHECK", symbol, mode, mode_cfg["primary_tf"], "WARN_DIVERGENCE",
                    f"IS/OOS divergence: IS PF={best_is_res['profit_factor']:.2f} vs "
                    f"OOS PF={oos_res['profit_factor']:.2f}",
                    {"is_pf": best_is_res["profit_factor"],
                     "oos_pf": oos_res["profit_factor"],
                     "is_trades": best_is_res["trades"],
                     "oos_trades": oos_res["trades"]})

    return {"symbol": symbol, "mode": mode, "best_params": best_params,
            "is": best_is_res, "oos": oos_res, "oos_f1": oos_f1, "oos_f2": oos_f2,
            "oos_healthy": is_healthy, "gate_reason": gate_reason,
            "is_oos_divergent": is_oos_divergent}


def render_backtest_chart(bt_results: List[Dict[str, Any]], chart_path: str) -> None:
    n_items = max(len(bt_results), 1)
    rows = max(1, math.ceil(n_items / 2))
    fig, axes = plt.subplots(rows, 2, figsize=(13, 3.6 * rows), dpi=130)
    fig.patch.set_facecolor("#0d1117")
    flat_axes = np.atleast_1d(axes).flatten()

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
        ax.plot(x_vals[:split_x + 1], combined_eq[:split_x + 1],
                color="#58a6ff", linewidth=1.8, label="In-Sample (60%)")
        if len(combined_eq) > split_x + 1:
            ax.plot(x_vals[split_x:], combined_eq[split_x:],
                    color="#3fb950", linewidth=2.0, label="Out-of-Sample (40%)")
        ax.axvline(split_x, color="#f0883e", linestyle="--", linewidth=1.0, alpha=0.85)
        ax.axhline(1.0, color="#8b949e", linestyle=":", linewidth=0.9, alpha=0.6)
        oos, in_s = item["oos"], item["is"]
        gate_lbl = "PASS" if item["oos_healthy"] else "BLOCK"
        title = (f"{item['symbol']} | {item['mode']} [{gate_lbl}] — "
                 f"IS PF:{in_s['profit_factor']:.2f} ({in_s['trades']}t) | "
                 f"OOS PF:{oos['profit_factor']:.2f} E:{oos['expectancy_r']:+.2f}R ({oos['trades']}t)")
        ax.set_title(title, color="#f0f6fc", fontsize=8.8, fontweight="bold", pad=8)
        ax.set_xlabel("Closed Trades", color="#8b949e", fontsize=8)
        ax.set_ylabel("Equity (Base 1.0)", color="#8b949e", fontsize=8)
        ax.grid(color="#21262d", linestyle="-", linewidth=0.6)
        ax.legend(loc="upper left", fontsize=7.5, facecolor="#0d1117",
                  edgecolor="#30363d", labelcolor="#c9d1d9")

    fig.suptitle(
        f"XAUUSD V6.2 Zero-Lookahead Walk-Forward | {utc_now().strftime('%Y-%m-%d %H:%M UTC')}",
        color="#f0f6fc", fontsize=11, fontweight="bold", y=0.99)
    plt.tight_layout(rect=[0, 0, 1, 0.96])
    out_parent = Path(chart_path).parent
    if str(out_parent) not in ("", "."):
        out_parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(chart_path, facecolor=fig.get_facecolor())
    plt.close(fig)


# ==============================================================================
# 9. TELEGRAM (AUTHORIZED CHAT WHITELIST + GROUP COMMAND PARSING)
# ==============================================================================

def _esc(val: Any) -> str:
    return html.escape(str(val), quote=False)


def _telegram_request(method: str, payload: Optional[Dict[str, Any]] = None,
                      files: Optional[Dict[str, Any]] = None,
                      timeout: float = 8.0) -> Optional[Dict[str, Any]]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        return None
    sess = _get_http_session()
    url = f"https://api.telegram.org/bot{token}/{method}"
    backoff = 0.8
    for attempt in range(3):
        try:
            if files:
                resp = sess.post(url, data=payload, files=files, timeout=timeout)
            else:
                resp = sess.post(url, json=payload or {}, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                return data if data.get("ok") else None
            if resp.status_code == 429:
                retry_after = 2.0
                try:
                    retry_after = float(resp.json().get("parameters", {}).get("retry_after", backoff))
                except Exception:
                    pass
                time.sleep(min(retry_after + 0.5, 10.0))
                backoff *= 2.0
                continue
            if resp.status_code >= 500:
                time.sleep(backoff)
                backoff *= 2.0
                continue
            logger.error("Telegram HTTP %s: %s", resp.status_code, resp.text[:200])
            return None
        except requests.RequestException as exc:
            logger.warning("Telegram request error (attempt %d): %s", attempt + 1, exc)
            time.sleep(backoff)
            backoff *= 2.0
    return None


def send_telegram_message(text: str, chat_id: Optional[str] = None) -> bool:
    target_chat = (chat_id or os.getenv("TELEGRAM_CHAT_ID", "")).strip()
    if not target_chat:
        return False
    res = _telegram_request("sendMessage",
                            {"chat_id": target_chat, "text": text, "parse_mode": "HTML",
                             "disable_web_page_preview": True})
    return res is not None


def send_discord_message(text: str) -> None:
    webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return
    ok_url, _ = _is_safe_public_url(webhook_url)
    if not ok_url:
        return
    sess = _get_http_session()
    clean_text = (html.unescape(text).replace("<b>", "**").replace("</b>", "**")
                  .replace("<code>", "`").replace("</code>", "`"))
    backoff = 0.8
    for _ in range(3):
        try:
            resp = sess.post(webhook_url, json={"content": clean_text}, timeout=8.0)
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
    risk_dist = abs(float(sig["entry"]) - float(sig["sl"]))
    one_r_price = (float(sig["entry"]) + risk_dist) if sig["direction"] == "BUY" else (float(sig["entry"]) - risk_dist)
    one_r_str = format_price(one_r_price, digits)
    tp1_lock_price = (
        (float(sig["entry"]) + 0.35 * risk_dist) if sig["direction"] == "BUY"
        else (float(sig["entry"]) - 0.35 * risk_dist)
    )
    tp1_lock_str = format_price(tp1_lock_price, digits)
    acct_type = GLOBAL_CONFIG["account_type"]
    balance = float(GLOBAL_CONFIG["account_balance_usd"])
    lot_val = float(sig["lot"])
    score = int(sig["score"])
    eurusd_bias = sig.get("eurusd_bias", "RANGE")
    confidence_icon = "🔥" if score >= 92 else ("🟢" if score >= 85 else ("🟡" if score >= 80 else "🟠"))

    if lot_val <= 0.015:
        exec_plan = ("🎯 <b>EKSEKUSI 0.01 LOT (SINGLE-SHOT)</b>\n"
                     f"  • CLOSE 100% di <b>TP2</b> ({tp2_str})\n"
                     f"  • Trail: +1.00R @ {one_r_str} → SL ke -0.25R\n"
                     f"  • Trail: TP1 @ {tp1_str} → SL lock +0.35R ({tp1_lock_str})\n"
                     f"  • TP3 ({tp3_str}) = target continuation (info)")
    else:
        w1, w2, w3 = sig["tp_weights"]
        exec_plan = (f"🎯 <b>EKSEKUSI {lot_val:.2f} LOT (SPLIT-TP)</b>\n"
                     f"  • TP1: {tp1_str} → close {w1*100:.0f}% | SL → BE\n"
                     f"  • TP2: {tp2_str} → close {w2*100:.0f}% | SL → TP1\n"
                     f"  • TP3: {tp3_str} → close {w3*100:.0f}% (runner)")

    return (
        f"🚨 <b>SIGNAL {_esc(sig['symbol'])}</b> | {_esc(sig['mode'])} | "
        f"<b>{sig['direction']}</b> {confidence_icon}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⏰ {now_hhmm}\n"
        f"💵 Akun: {acct_type} (${balance:.2f})\n"
        f"📊 Score: {score}/100 | Regime: {_esc(sig['regime'])}\n"
        f"🌐 EURUSD: <b>{eurusd_bias}</b> | OOS PF: {float(sig['oos_pf']):.2f}\n"
        f"📈 ER: {float(sig['er']):.2f} | t: {float(sig['tstat']):+.2f} | "
        f"Z: {float(sig['zscore']):+.2f}\n\n"
        f"💹 <b>ENTRY ZONE</b>: {emin_str} — {emax_str}\n"
        f"🎯 <b>ENTRY FILL</b>: {e_str}\n"
        f"🛡️ <b>SL</b>: {sl_str} (Risk: ${float(sig['risk_usd']):.2f} / "
        f"{float(sig['risk_pct']):.2f}%)\n"
        f"🎯 <b>TP1</b>: {tp1_str}\n"
        f"🎯 <b>TP2</b>: {tp2_str}\n"
        f"🎯 <b>TP3</b>: {tp3_str}\n\n"
        f"{exec_plan}\n\n"
        f"📦 Lot: <b>{lot_val:.2f}</b> | Margin est: ${float(sig['margin_usd']):.2f}\n"
        f"📉 Live Spread: {format_price(float(sig['spread_price']), digits)} | "
        f"Slip: {format_price(float(sig['slippage_price']), digits)}"
    )


# ==============================================================================
# 10. /check HANDLER (AUTHORIZED ONLY)
# ==============================================================================

def _is_authorized_chat(chat_id: str) -> bool:
    allowed = GLOBAL_CONFIG.get("telegram_allowed_chat_ids") or set()
    return bool(chat_id) and chat_id in allowed


def _fetch_recent_audit(db: SignalDatabase, limit: int = 12) -> List[sqlite3.Row]:
    with db._lock:
        return db.conn.execute(
            "SELECT timestamp_utc, category, symbol, mode, timeframe, status, reason "
            "FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def _fetch_audit_stats_today(db: SignalDatabase) -> Dict[str, int]:
    today = utc_now().strftime("%Y-%m-%d")
    with db._lock:
        rows = db.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM audit_logs "
            "WHERE timestamp_utc >= ? AND timestamp_utc < ? GROUP BY status",
            (f"{today}T00:00:00Z", f"{today}T99:99:99Z")).fetchall()
    return {str(r["status"]): int(r["cnt"]) for r in rows}


def format_check_report(db: SignalDatabase) -> str:
    now = utc_now()
    lines: List[str] = [
        f"📊 <b>BOT STATUS V6.2</b> | {now.strftime('%Y-%m-%d %H:%M UTC')}",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        f"💵 Balance: <b>${GLOBAL_CONFIG['account_balance_usd']:.2f}</b> ({GLOBAL_CONFIG['account_type']})",
        f"📊 Risk/trade: {GLOBAL_CONFIG['risk_per_trade_pct']:.2f}% | Hard-cap: {GLOBAL_CONFIG['max_actual_risk_pct']:.2f}%",
        f"📈 Sinyal hari ini: <b>{db.count_signals_today_utc()}/{GLOBAL_CONFIG['max_daily_signals_total']}</b>",
        "",
    ]
    eur_cached = _load_cached_ohlcv(db, "EURUSD", "H4", ttl_hours=24.0)
    if eur_cached is not None and not eur_cached.empty:
        eur_df = compute_indicators(eur_cached, tick_size=float(EURUSD_CFG["tick_size"]))
        eur_bias = classify_row_bias(eur_df.iloc[-1])
        lines.append(f"🌐 <b>EURUSD H4 macro bias</b>: {eur_bias}")
        lines.append("")

    lines.append("<b>🔬 Validasi OOS (cached)</b>")
    any_val = False
    for sym in SYMBOLS_CONFIG:
        for mode in MODE_CONFIG:
            val_json = db.get_state(f"validation_v62_{sym}_{mode}")
            val_ts = db.get_state(f"validation_v62_{sym}_{mode}_ts")
            if not val_json:
                continue
            try:
                v = json.loads(val_json)
                gate = "✅" if v.get("oos_healthy") else "❌"
                div = " ⚠️" if v.get("is_oos_divergent") else ""
                oos = v.get("oos", {})
                is_m = v.get("is", {})
                age_str = ""
                if val_ts:
                    try:
                        prev_dt = datetime.fromisoformat(val_ts.replace("Z", "+00:00"))
                        age_h = (now - prev_dt).total_seconds() / 3600.0
                        age_str = f" · cache {age_h:.1f}h"
                    except ValueError:
                        pass
                lines.append(
                    f"  {gate}{div} <b>{_esc(sym)}</b> {_esc(mode)} — "
                    f"IS:{is_m.get('profit_factor', 0):.2f}({is_m.get('trades', 0)}t) → "
                    f"OOS:{oos.get('profit_factor', 0):.2f}({oos.get('trades', 0)}t, "
                    f"E:{oos.get('expectancy_r', 0):+.2f}R){age_str}")
                if not v.get("oos_healthy") and v.get("gate_reason"):
                    lines.append(f"     <i>🚫 {_esc(str(v['gate_reason'])[:80])}</i>")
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
                lines.append(f"  • {_esc(sym)}: <b>{last['direction']}</b> @ {px} ({_esc(last['mode'])}) · {ts_short}")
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
            lines.append(f"  <code>{ts}</code> {_esc(r['category'])}/{_esc(r['symbol'])} → {_esc(r['status'])}")
            if r["reason"]:
                lines.append(f"     <i>{_esc(str(r['reason'])[:60])}</i>")
    return "\n".join(lines)


def process_telegram_updates(db: SignalDatabase, auditor: ForensicAuditor) -> None:
    if not os.getenv("TELEGRAM_BOT_TOKEN", "").strip():
        return
    last_id_raw = db.get_state("telegram_last_update_id")
    payload: Dict[str, Any] = {"timeout": 0, "allowed_updates": ["message"]}
    if last_id_raw:
        try:
            payload["offset"] = int(last_id_raw) + 1
        except ValueError:
            pass
    data = _telegram_request("getUpdates", payload, timeout=6.0)
    if not data or not data.get("ok"):
        return
    max_update_id = 0
    handled_cmds: Set[str] = set()
    for upd in data.get("result", []) or []:
        try:
            update_id = int(upd.get("update_id", 0))
            max_update_id = max(max_update_id, update_id)
        except (TypeError, ValueError):
            continue
        msg = upd.get("message") or {}
        text_raw = str(msg.get("text") or "").strip()
        cmd = text_raw.split()[0].split("@")[0].lower() if text_raw else ""
        chat_id = str((msg.get("chat") or {}).get("id", "")).strip()
        if not _is_authorized_chat(chat_id):
            if cmd in ("/check", "/status", "/start"):
                auditor.log("TELEGRAM_AUTH", "ALL", "ALL", "ALL", "BLOCK_UNAUTH",
                            f"Unauthorized {cmd} from chat_id={chat_id}")
            continue
        dedup_key = f"{chat_id}:{cmd}"
        if cmd in ("/check", "/status") and dedup_key not in handled_cmds:
            handled_cmds.add(dedup_key)
            try:
                send_telegram_message(format_check_report(db), chat_id=chat_id)
                auditor.log("TELEGRAM_CMD", "ALL", "ALL", "ALL", "OK", f"{cmd} dari chat {chat_id}")
            except Exception as exc:
                logger.exception("format_check_report gagal: %s", exc)
                auditor.log("TELEGRAM_CMD", "ALL", "ALL", "ALL", "ERROR", str(exc)[:150])
        elif cmd == "/start" and dedup_key not in handled_cmds:
            handled_cmds.add(dedup_key)
            welcome = ("🤖 <b>XAUUSD Signal Bot V6.2</b>\n"
                       "Strategy: Zero-lookahead EURUSD macro + VWAP pullback\n"
                       "Perintah: /check atau /status")
            send_telegram_message(welcome, chat_id=chat_id)

    if max_update_id > 0:
        db.set_state("telegram_last_update_id", str(max_update_id))


# ==============================================================================
# 11. VALIDATION CACHE (CACHE-FIRST, NO WASTED COMPUTE)
# ==============================================================================

def get_cached_validation(symbol: str, mode: str, db: SignalDatabase,
                          ttl_hours: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if ttl_hours is None:
        ttl_hours = int(GLOBAL_CONFIG["validation_ttl_hours"])
    cache_key = f"validation_v62_{symbol}_{mode}"
    cached_ts = db.get_state(f"{cache_key}_ts")
    cached_json = db.get_state(cache_key)
    if cached_ts and cached_json:
        try:
            prev_dt = datetime.fromisoformat(cached_ts.replace("Z", "+00:00"))
            if (utc_now() - prev_dt).total_seconds() / 3600.0 < ttl_hours:
                return json.loads(cached_json)
        except (ValueError, json.JSONDecodeError):
            pass
    return None


def load_or_run_validation(
    symbol: str, mode: str, primary_df: pd.DataFrame, context_df: pd.DataFrame,
    eurusd_df: Optional[pd.DataFrame], sym_cfg: Dict[str, Any], mode_cfg: Dict[str, Any],
    db: SignalDatabase, auditor: ForensicAuditor,
    ttl_hours: Optional[int] = None, force: bool = False,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    if not force:
        cached = get_cached_validation(symbol, mode, db, ttl_hours=ttl_hours)
        if cached is not None:
            return cached, None

    cache_key = f"validation_v62_{symbol}_{mode}"
    try:
        live = optimize_and_validate(symbol, mode, primary_df, context_df, eurusd_df,
                                       sym_cfg, mode_cfg, auditor)
    except Exception as exc:
        logger.exception("optimize_and_validate gagal %s/%s: %s", symbol, mode, exc)
        auditor.log("VALIDATION", symbol, mode, mode_cfg["primary_tf"], "ERROR",
                    f"Optimize exception: {str(exc)[:180]}")
        return {"symbol": symbol, "mode": mode,
                "best_params": {"sl_mult": float(mode_cfg["sl_atr_mult"]),
                                "tp1_rr": float(mode_cfg["tp_rr"][0]),
                                "min_score": int(mode_cfg["min_score"])},
                "is": {"trades": 0, "profit_factor": 0.0, "expectancy_r": 0.0},
                "oos": {"trades": 0, "profit_factor": 0.0, "expectancy_r": 0.0},
                "oos_healthy": False,
                "gate_reason": f"EXCEPTION: {str(exc)[:120]}",
                "is_oos_divergent": False}, None

    summary = {"symbol": live["symbol"], "mode": live["mode"],
               "best_params": live["best_params"],
               "is": {k: v for k, v in live["is"].items() if k != "equity_curve"},
               "oos": {k: v for k, v in live["oos"].items() if k != "equity_curve"},
               "oos_healthy": bool(live["oos_healthy"]),
               "gate_reason": live.get("gate_reason", "UNKNOWN"),
               "is_oos_divergent": bool(live.get("is_oos_divergent", False))}
    try:
        db.set_state(cache_key, json.dumps(summary, default=str))
        db.set_state(f"{cache_key}_ts", utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"))
    except (sqlite3.Error, TypeError) as exc:
        logger.warning("Gagal cache validation %s/%s: %s", symbol, mode, exc)
    return summary, live


# ==============================================================================
# 12. PIPELINE
# ==============================================================================

def _market_open_gate(sym_cfg: Dict[str, Any]) -> Tuple[bool, str]:
    is_open, reason = is_market_open(sym_cfg["market_type"])
    return (True, "OK") if is_open else (False, reason)


def run_symbol_mode(
    symbol: str, mode: str, sym_cfg: Dict[str, Any], mode_cfg: Dict[str, Any],
    frames: Dict[str, pd.DataFrame], eurusd_df: Optional[pd.DataFrame],
    live_bbo: Optional[Tuple[float, float, str]],
    db: SignalDatabase, auditor: ForensicAuditor,
    events: List[Dict[str, Any]], fresh_validations: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    p_tf, c_tf = mode_cfg["primary_tf"], mode_cfg["context_tf"]
    for tf in (p_tf, c_tf):
        if tf not in frames:
            auditor.log("CYCLE", symbol, mode, tf, "SKIP", f"TF_MISSING ({tf})")
            return None

    tick_size = float(sym_cfg["tick_size"])
    val_summary = get_cached_validation(symbol, mode, db)
    if val_summary is None:
        raw_ttl = float(GLOBAL_CONFIG["raw_ohlcv_ttl_hours"])
        val_p_raw = _load_cached_ohlcv(db, symbol, p_tf, ttl_hours=raw_ttl)
        if val_p_raw is None:
            val_p_raw = frames[p_tf].copy()
            _cache_raw_ohlcv(db, symbol, p_tf, val_p_raw)
        val_c_raw = _load_cached_ohlcv(db, symbol, c_tf, ttl_hours=raw_ttl)
        if val_c_raw is None:
            val_c_raw = frames[c_tf].copy()
            _cache_raw_ohlcv(db, symbol, c_tf, val_c_raw)

        val_primary = compute_indicators(val_p_raw, tick_size)
        val_context = compute_indicators(val_c_raw, tick_size)
        val_summary, val_live = load_or_run_validation(
            symbol, mode, val_primary, val_context, eurusd_df,
            sym_cfg, mode_cfg, db, auditor)
        if val_live is not None:
            fresh_validations.append(val_live)

    if not val_summary.get("oos_healthy", False):
        is_metrics = val_summary.get("is", {})
        oos_metrics = val_summary.get("oos", {})
        gate_reason = str(val_summary.get("gate_reason", "UNKNOWN"))
        div_flag = " ⚠️DIVERGENT" if val_summary.get("is_oos_divergent", False) else ""
        if GLOBAL_CONFIG["enforce_oos_gate"]:
            auditor.log("SIGNAL_GATE", symbol, mode, p_tf, "BLOCK_OOS",
                        f"GATE_FAIL{div_flag} [{gate_reason}] | "
                        f"IS PF={is_metrics.get('profit_factor', 0):.2f}"
                        f"({is_metrics.get('trades', 0)}t) | "
                        f"OOS PF={oos_metrics.get('profit_factor', 0):.2f}"
                        f"({oos_metrics.get('trades', 0)}t,"
                        f"E={oos_metrics.get('expectancy_r', 0):+.3f}R)",
                        {"gate_reason": gate_reason,
                         "is_oos_divergent": val_summary.get("is_oos_divergent", False)})
            return None
        auditor.log("SIGNAL_GATE", symbol, mode, p_tf, "WARN_OOS_BYPASS",
                    f"OOS unhealthy tapi ENFORCE_OOS_GATE=false — {gate_reason}")

    primary_df = compute_indicators(frames[p_tf], tick_size)
    try:
        idx = get_closed_bar_index(primary_df, p_tf)
    except Exception as exc:
        auditor.log("CYCLE", symbol, mode, p_tf, "ERROR", f"closed_bar_idx: {exc}")
        return None
    if idx < 60:
        return None

    bar_ts = primary_df["timestamp"].iloc[idx]
    bar_ts_iso = bar_ts.strftime("%Y-%m-%dT%H:%M:%SZ")
    last_eval_key = f"last_eval_bar_{symbol}_{mode}"
    if db.get_state(last_eval_key) == bar_ts_iso:
        return None

    try:
        bar_ts_py = bar_ts.to_pydatetime()
    except (AttributeError, ValueError):
        return None

    if not is_scalp_session_liquid(sym_cfg["market_type"], mode, bar_ts_py):
        window = "07:00-17:00 UTC" if mode == "SCALP" else "24/5"
        auditor.log("SESSION", symbol, mode, p_tf, "SKIP",
                    f"KILLZONE_FILTER (bar={bar_ts_py.strftime('%H:%M UTC')}, window={window})")
        db.set_state(last_eval_key, bar_ts_iso)
        return None

    context_df = compute_indicators(frames[c_tf], tick_size)
    try:
        ctx_ts_sec = _series_to_epoch_sec(context_df["timestamp"])
        ctx_pos = get_closed_context_pos(ctx_ts_sec, bar_ts, p_tf, c_tf)
        if ctx_pos < 30:
            return None
        ctx_bias = classify_row_bias(context_df.iloc[ctx_pos])
    except (IndexError, KeyError, ValueError) as exc:
        auditor.log("CYCLE", symbol, mode, p_tf, "ERROR", f"bias_calc: {exc}")
        return None

    eurusd_bias = classify_eurusd_bias(eurusd_df, bar_ts, p_tf) if eurusd_df is not None else "RANGE"

    best_params = val_summary.get("best_params", {})
    sig = evaluate_setup_at_index(
        primary_df, idx, ctx_bias, eurusd_bias, sym_cfg, mode_cfg,
        sl_mult_override=best_params.get("sl_mult"),
        tp1_rr_override=best_params.get("tp1_rr"),
        min_score_override=best_params.get("min_score"),
        live_bbo=live_bbo,
    )

    if sig["decision"] not in ("BUY", "SELL"):
        auditor.log("SIGNAL_EVAL", symbol, mode, p_tf, "NO_SIGNAL",
                    str(sig.get("reason", "—")),
                    {"score": sig.get("score", 0), "regime": sig.get("regime", "—"),
                     "eurusd_bias": eurusd_bias})
        db.set_state(last_eval_key, bar_ts_iso)
        return None

    direction = sig["direction"]
    is_blackout, blackout_reason = check_news_blackout(sym_cfg["currencies"], events)
    if is_blackout:
        auditor.log("NEWS", symbol, mode, p_tf, "BLOCK", blackout_reason)
        return None

    if db.count_signals_today_utc() >= GLOBAL_CONFIG["max_daily_signals_total"]:
        auditor.log("DAILY_LIMIT", symbol, mode, p_tf, "BLOCK",
                    f"MAX_DAILY_REACHED ({GLOBAL_CONFIG['max_daily_signals_total']})")
        return None

    ok, cd_reason = db.check_cooldown_and_flipflop(
        symbol, mode, direction,
        int(mode_cfg["cooldown_minutes"]),
        int(mode_cfg["anti_flip_flop_minutes"]))
    if not ok:
        auditor.log("COOLDOWN", symbol, mode, p_tf, "BLOCK", cd_reason)
        return None

    sig["symbol"] = symbol
    sig["mode"] = mode
    sig["timestamp_utc"] = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
    sig["oos_pf"] = float(val_summary.get("oos", {}).get("profit_factor", 0.0))
    sig["eurusd_bias"] = eurusd_bias

    try:
        db.record_signal(sig)
        db.set_state(last_eval_key, bar_ts_iso)
    except sqlite3.Error as exc:
        logger.exception("record_signal gagal: %s", exc)
        auditor.log("DB_WRITE", symbol, mode, p_tf, "ERROR", str(exc)[:150])
        return None

    auditor.log("SIGNAL_EMITTED", symbol, mode, p_tf, "SENT",
                f"{direction} score={sig['score']} @ {sig['entry']}",
                {"entry": sig["entry"], "sl": sig["sl"], "tp1": sig["tp1"],
                 "lot": sig["lot"], "risk_pct": sig["risk_pct"],
                 "score": sig["score"], "regime": sig["regime"],
                 "ctx_bias": ctx_bias, "eurusd_bias": eurusd_bias})

    try:
        text = format_signal_notification(sig, int(sym_cfg["digits"]))
        send_telegram_message(text)
        send_discord_message(text)
    except Exception as exc:
        logger.exception("Notifikasi gagal %s/%s: %s", symbol, mode, exc)
        auditor.log("NOTIFY", symbol, mode, p_tf, "ERROR", str(exc)[:150])

    return sig


# ==============================================================================
# 13. ORKESTRASI PARALEL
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
    return sorted(needed)


def run_cycle(db: SignalDatabase, auditor: ForensicAuditor) -> None:
    cycle_start = time.time()
    logger.info("=== CYCLE START ===")
    needed_tfs = _needed_timeframes_for_symbol()
    timeout = float(GLOBAL_CONFIG["http_timeout_sec"])

    # Phase 1: Parallel fetch of Calendar + Telegram Updates + EURUSD H4 + Swissquote Live BBO
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        fut_events = pool.submit(fetch_high_impact_events, db, auditor)
        fut_tg = pool.submit(process_telegram_updates, db, auditor)
        fut_eur = pool.submit(_fetch_eurusd_h4, db, auditor)
        fut_bbo = pool.submit(_fetch_swissquote_bbo, "XAU", "USD", min(timeout, 5.0))

        events = fut_events.result()
        try:
            fut_tg.result()
        except Exception as exc:
            logger.exception("Telegram polling error: %s", exc)
        try:
            eurusd_df = fut_eur.result()
        except Exception as exc:
            logger.warning("EURUSD fetch gagal: %s", exc)
            eurusd_df = None
        try:
            live_bbo = fut_bbo.result()
        except Exception:
            live_bbo = None

    if eurusd_df is not None and not eurusd_df.empty:
        logger.info("EURUSD macro bias: %s", classify_row_bias(eurusd_df.iloc[-1]))

    fresh_validations: List[Dict[str, Any]] = []

    for symbol, sym_cfg in SYMBOLS_CONFIG.items():
        market_open, mo_reason = _market_open_gate(sym_cfg)
        if not market_open:
            auditor.log("MARKET", symbol, "ALL", "ALL", "CLOSED", mo_reason)
            continue

        try:
            frames, sources, resolved_bbo, tf_errors = fetch_symbol_timeframes_with_failover(
                symbol, needed_tfs, sym_cfg, market_open, auditor, live_bbo=live_bbo)
        except Exception as exc:
            logger.exception("fetch_symbol_timeframes_with_failover gagal %s: %s", symbol, exc)
            auditor.log("DATA_FEED", symbol, "ALL", "ALL", "ERROR", str(exc)[:150])
            continue

        if not frames:
            _send_outage_alert_once(symbol, tf_errors, db)
            continue

        auditor.log("DATA_FEED", symbol, "ALL", "ALL", "OK",
                    f"sources={sources}",
                    {"frames": {tf: len(df) for tf, df in frames.items()},
                     "live_bbo": resolved_bbo})

        for mode, mode_cfg in MODE_CONFIG.items():
            try:
                run_symbol_mode(symbol, mode, sym_cfg, mode_cfg, frames, eurusd_df,
                                resolved_bbo, db, auditor, events, fresh_validations)
            except Exception as exc:
                logger.exception("run_symbol_mode gagal %s/%s: %s", symbol, mode, exc)
                auditor.log("CYCLE", symbol, mode, mode_cfg["primary_tf"], "ERROR", str(exc)[:150])

    if fresh_validations:
        try:
            render_backtest_chart(fresh_validations, GLOBAL_CONFIG["chart_path"])
            logger.info("Chart dirender: %s (%d subplot)",
                        GLOBAL_CONFIG["chart_path"], len(fresh_validations))
        except Exception as exc:
            logger.warning("Chart render gagal: %s", exc)

    try:
        entries = auditor.drain()
        if entries:
            db.save_audit_entries(entries)
    except sqlite3.Error as exc:
        logger.warning("save_audit_entries gagal: %s", exc)

    logger.info("=== CYCLE END (%.2fs) ===", time.time() - cycle_start)


def main() -> None:
    logger.info("╔══════════════════════════════════════════════════════╗")
    logger.info("║  XAUUSD Signal Bot V6.2 BATTLE-READY (FORENSIC)      ║")
    logger.info("║  Zero-Lookahead | Parallel Keep-Alive | Hard Guards  ║")
    logger.info("║  Account: %s | Balance: $%.2f",
                GLOBAL_CONFIG["account_type"], GLOBAL_CONFIG["account_balance_usd"])
    logger.info("╚══════════════════════════════════════════════════════╝")

    db = SignalDatabase(GLOBAL_CONFIG["db_path"])
    auditor = ForensicAuditor()

    cycle_sec = _env_int("CYCLE_INTERVAL_SEC", 180, 30, 3600)
    logger.info("Cycle interval: %ds", cycle_sec)

    try:
        while True:
            try:
                run_cycle(db, auditor)
            except Exception as exc:
                logger.exception("Unhandled cycle error: %s", exc)
                try:
                    auditor.log("CYCLE", "ALL", "ALL", "ALL", "FATAL", str(exc)[:200])
                    db.save_audit_entries(auditor.drain())
                except Exception:
                    logger.exception("Gagal flush audit setelah fatal")
            time.sleep(cycle_sec)
    except KeyboardInterrupt:
        logger.info("Shutdown signal diterima — graceful exit.")
    finally:
        try:
            entries = auditor.drain()
            if entries:
                db.save_audit_entries(entries)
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
