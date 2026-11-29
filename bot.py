#!/usr/bin/env python3
"""
Production Synthetic Index Signal Bot for VOL_100 & VOL_88 (MT5 Headway)
Dual-Mode: SCALPING & SWING | Serverless GitHub Actions | SQLite State | Telegram /check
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
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import requests

try:
    import websocket  # websocket-client (optional public WS failover)
except ImportError:
    websocket = None


# ==============================================================================
# 1. KONFIGURASI TERPUSAT (MT5 HEADWAY: VOL_100 & VOL_88, MODE, & GLOBAL)
# ==============================================================================

EPS: float = 1e-8

GLOBAL_CONFIG: Dict[str, Any] = {
    "db_path": os.getenv("DB_PATH", "trading_signals.db"),
    "chart_path": os.getenv("CHART_PATH", "backtest_performance.png"),
    "data_dir": os.getenv("DATA_DIR", "data"),
    "account_balance_usd": float(os.getenv("ACCOUNT_BALANCE_USD", "250.0")),
    "risk_per_trade_pct": float(os.getenv("RISK_PER_TRADE_PCT", "1.0")),
    "max_daily_signals_total": int(os.getenv("MAX_DAILY_SIGNALS_TOTAL", "12")),
    "auto_create_local_template": os.getenv("AUTO_CREATE_LOCAL_TEMPLATE", "true").lower() == "true",
    "strict_remote_data": os.getenv("STRICT_REMOTE_DATA", "false").lower() == "true",
    "public_data_base_url": os.getenv("PUBLIC_DATA_BASE_URL", "").strip().rstrip("/"),
    "ws_endpoint_url": os.getenv("WS_ENDPOINT_URL", "").strip(),
    "ws_timeout_sec": float(os.getenv("WS_TIMEOUT_SEC", "6.0")),
    "http_timeout_sec": float(os.getenv("HTTP_TIMEOUT_SEC", "12.0")),
    "outage_alert_cooldown_min": int(os.getenv("OUTAGE_ALERT_COOLDOWN_MIN", "30")),
    "is_split_ratio": 0.70,
    "min_is_trades": 8,
    "min_oos_trades": 3,
    "enable_grid_search": os.getenv("ENABLE_GRID_SEARCH", "true").lower() == "true",
    "send_chart_on_signal": os.getenv("SEND_CHART_ON_SIGNAL", "false").lower() == "true",
}

# Konfigurasi per simbol khusus MT5 Broker Headway
# Catatan kalibrasi:
#   calibrated_price = (raw_price * price_scale) + price_offset
#   Untuk kalkulasi mode Futures/Contract:
#   risk_per_lot_usd = (abs(entry - sl) / tick_size) * tick_value * contract_size
SYMBOLS_CONFIG: Dict[str, Dict[str, Any]] = {
    "VOL_100": {
        "mt5_symbol": "VOL_100",
        "ws_symbol": os.getenv("WS_SYMBOL_VOL_100", "R_100"),
        "digits": int(os.getenv("DIGITS_VOL_100", "2")),
        "tick_size": float(os.getenv("TICK_SIZE_VOL_100", "0.01")),
        "tick_value": float(os.getenv("TICK_VALUE_VOL_100", "0.01")),
        "contract_size": float(os.getenv("CONTRACT_SIZE_VOL_100", "1.0")),
        "calc_mode": os.getenv("CALC_MODE_VOL_100", "FUTURES"),
        "price_scale": float(os.getenv("SCALE_VOL_100", "1.0")),
        "price_offset": float(os.getenv("OFFSET_VOL_100", "0.0")),
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": int(os.getenv("SPREAD_PTS_VOL_100", "45")),       # 0.45 poin harga
        "slippage_points": int(os.getenv("SLIPPAGE_PTS_VOL_100", "15")),   # 0.15 poin harga
        "commission_per_lot_usd": float(os.getenv("COMM_VOL_100", "0.0")),
        "min_stop_ticks": 50,                                              # min jarak SL/TP1 = 0.50
        "max_spread_to_sl_ratio": 0.28,
        "max_single_bar_jump_pct": 0.065,
        "synthetic_annual_vol": 1.00,
        "synthetic_seed_price": 1520.00,
        "synthetic_seed": 10042,
    },
    "VOL_88": {
        "mt5_symbol": "VOL_88",
        "ws_symbol": os.getenv("WS_SYMBOL_VOL_88", "R_75"),
        "digits": int(os.getenv("DIGITS_VOL_88", "3")),
        "tick_size": float(os.getenv("TICK_SIZE_VOL_88", "0.001")),
        "tick_value": float(os.getenv("TICK_VALUE_VOL_88", "0.001")),
        "contract_size": float(os.getenv("CONTRACT_SIZE_VOL_88", "1.0")),
        "calc_mode": os.getenv("CALC_MODE_VOL_88", "FUTURES"),
        "price_scale": float(os.getenv("SCALE_VOL_88", "1.0")),
        "price_offset": float(os.getenv("OFFSET_VOL_88", "0.0")),
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.00,
        "spread_points": int(os.getenv("SPREAD_PTS_VOL_88", "320")),      # 0.320 poin harga
        "slippage_points": int(os.getenv("SLIPPAGE_PTS_VOL_88", "110")),  # 0.110 poin harga
        "commission_per_lot_usd": float(os.getenv("COMM_VOL_88", "0.0")),
        "min_stop_ticks": 250,                                             # min jarak SL/TP1 = 0.250
        "max_spread_to_sl_ratio": 0.28,
        "max_single_bar_jump_pct": 0.058,
        "synthetic_annual_vol": 0.88,
        "synthetic_seed_price": 845.000,
        "synthetic_seed": 88042,
    },
}

MODE_CONFIG: Dict[str, Dict[str, Any]] = {
    "SCALP": {
        "label": "SCALP",
        "primary_tf": "M5",
        "context_tf": "M15",
        "macro_tf": "H1",
        "min_score": 72,
        "cooldown_minutes": 20,
        "anti_flip_flop_minutes": 45,
        "sl_atr_mult": 1.45,
        "tp_rr": (1.10, 1.90, 2.80),
        "min_adx": 18.0,
        "zscore_entry_cap": 2.25,
        "entry_zone_atr_mult": 0.35,
        "entry_zone_max_pct": 0.0045,
        "tp_weights": (0.40, 0.35, 0.25),
        "grid_sl_mults": [1.25, 1.45, 1.70],
        "grid_tp1_rrs": [1.00, 1.15, 1.35],
        "grid_min_scores": [70, 74],
    },
    "SWING": {
        "label": "SWING",
        "primary_tf": "H1",
        "context_tf": "H4",
        "macro_tf": "H4",
        "min_score": 74,
        "cooldown_minutes": 180,
        "anti_flip_flop_minutes": 360,
        "sl_atr_mult": 2.10,
        "tp_rr": (1.50, 2.60, 4.00),
        "min_adx": 20.0,
        "zscore_entry_cap": 2.50,
        "entry_zone_atr_mult": 0.45,
        "entry_zone_max_pct": 0.0100,
        "tp_weights": (0.35, 0.35, 0.30),
        "grid_sl_mults": [1.80, 2.10, 2.45],
        "grid_tp1_rrs": [1.35, 1.50, 1.75],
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
    "M5": 240,
    "M15": 180,
    "H1": 180,
    "H4": 110,
}

TEMPLATE_BARS_COUNT: Dict[str, int] = {
    "M5": 600,
    "M15": 420,
    "H1": 420,
    "H4": 260,
}

MAX_STALE_MULTIPLIER: float = 3.5
MAX_IDENTICAL_BARS: int = 5


# ==============================================================================
# 2. LOGGING & AUDIT FORENSIK TERSTRUKTUR
# ==============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S UTC",
)
logging.Formatter.converter = time.gmtime
logger = logging.getLogger("synthetic_signal_bot")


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
# 3. UTILITAS WAKTU, PRESISI HARGA, & KALKULASI LOT MT5 HEADWAY
# ==============================================================================

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def round_to_tick(price: float, tick_size: float, digits: int) -> float:
    if not math.isfinite(price) or tick_size <= 0:
        raise ValueError(f"Invalid price/tick_size: price={price}, tick_size={tick_size}")
    d_price = Decimal(str(price))
    d_tick = Decimal(str(tick_size))
    ticks = (d_price / d_tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    snapped = ticks * d_tick
    fmt = Decimal("1." + ("0" * digits)) if digits > 0 else Decimal("1")
    return float(snapped.quantize(fmt, rounding=ROUND_HALF_UP))


def format_price(price: float, digits: int) -> str:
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
    tick_value = float(sym_cfg["tick_value"])
    contract_size = float(sym_cfg["contract_size"])
    calc_mode = str(sym_cfg.get("calc_mode", "FUTURES")).upper()

    stop_dist = abs(entry_price - sl_price)
    if stop_dist <= EPS or tick_size <= EPS or tick_value <= EPS:
        return float(sym_cfg["lot_min"]), 0.0, 0.0

    stop_ticks = stop_dist / tick_size
    if calc_mode == "FUTURES":
        risk_per_lot = stop_ticks * tick_value * contract_size
    else:
        risk_per_lot = stop_dist * contract_size * (tick_value / max(tick_size, EPS))

    target_risk_usd = max(0.0, balance_usd * (risk_pct / 100.0))
    raw_lot = target_risk_usd / max(risk_per_lot, EPS)
    lot = quantize_lot(
        raw_lot,
        float(sym_cfg["lot_min"]),
        float(sym_cfg["lot_step"]),
        float(sym_cfg["lot_max"]),
    )
    actual_risk_usd = lot * risk_per_lot
    actual_risk_pct = (actual_risk_usd / max(balance_usd, EPS)) * 100.0
    return lot, round(actual_risk_usd, 2), round(actual_risk_pct, 2)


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

    if direction == "BUY":
        if not (sl < entry < tp1 < tp2 < tp3):
            return False, f"ORDER_BROKEN_BUY: SL={sl}, E={entry}, TP1={tp1}, TP2={tp2}, TP3={tp3}"
        if (entry - sl) < min_stop_dist - EPS:
            return False, f"SL_TOO_TIGHT_BUY: dist={entry - sl:.6f} < min={min_stop_dist:.6f}"
        if (tp1 - entry) < min_stop_dist - EPS:
            return False, f"TP1_TOO_TIGHT_BUY: dist={tp1 - entry:.6f} < min={min_stop_dist:.6f}"
    elif direction == "SELL":
        if not (sl > entry > tp1 > tp2 > tp3):
            return False, f"ORDER_BROKEN_SELL: SL={sl}, E={entry}, TP1={tp1}, TP2={tp2}, TP3={tp3}"
        if (sl - entry) < min_stop_dist - EPS:
            return False, f"SL_TOO_TIGHT_SELL: dist={sl - entry:.6f} < min={min_stop_dist:.6f}"
        if (entry - tp1) < min_stop_dist - EPS:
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

    def record_signal(
        self,
        sig: Dict[str, Any],
    ) -> None:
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
        # Jaga agar ukuran database tidak membengkak di GitHub Actions cache
        self.conn.execute(
            "DELETE FROM audit_logs WHERE id NOT IN (SELECT id FROM audit_logs ORDER BY id DESC LIMIT 1500)"
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


# ==============================================================================
# 5. SUMBER DATA PUBLIK TANPA API KEY, FAILOVER, & SANITASI DATA
# ==============================================================================

def _parse_raw_ohlcv_payload(raw_text: str, source_hint: str) -> Optional[pd.DataFrame]:
    text = raw_text.strip()
    if not text:
        return None
    try:
        if text.startswith("{") or text.startswith("[") or source_hint.lower().endswith(".json"):
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                for key in ("data", "candles", "ohlcv", "bars", "result"):
                    if key in parsed and isinstance(parsed[key], list):
                        parsed = parsed[key]
                        break
            if isinstance(parsed, list) and len(parsed) > 0:
                return pd.DataFrame(parsed)
            return None
        from io import StringIO
        return pd.read_csv(StringIO(text))
    except Exception:
        return None


def _fetch_http_public_feed(url: str, timeout_sec: float) -> Optional[pd.DataFrame]:
    backoff = 1.0
    for attempt in range(3):
        try:
            resp = requests.get(
                url,
                timeout=timeout_sec,
                headers={"User-Agent": "SyntheticSignalBot/1.0 (+GitHubActions)"},
            )
            if resp.status_code == 200:
                df = _parse_raw_ohlcv_payload(resp.text, url)
                if df is not None and not df.empty:
                    return df
                return None
            if resp.status_code in (429, 500, 502, 503, 504, 520, 522, 524):
                time.sleep(backoff)
                backoff *= 2.0
                continue
            return None
        except requests.RequestException:
            time.sleep(backoff)
            backoff *= 2.0
    return None


def _fetch_public_websocket_candles(
    ws_url: str,
    ws_symbol: str,
    tf: str,
    count: int,
    timeout_sec: float,
) -> Optional[pd.DataFrame]:
    """
    Opsional failover WebSocket publik (tanpa API key).
    Setiap error termasuk Cloudflare 520 / timeout / handshake ditangani aman tanpa exit 1.
    """
    if not ws_url or websocket is None:
        return None
    granularity = TIMEFRAME_SECONDS[tf]
    ws = None
    try:
        ws = websocket.create_connection(ws_url, timeout=timeout_sec)
        req_payload = {
            "ticks_history": ws_symbol,
            "adjust_start_time": 1,
            "count": min(max(count, 250), 1000),
            "end": "latest",
            "granularity": granularity,
            "style": "candles",
        }
        ws.send(json.dumps(req_payload))
        raw = ws.recv()
        data = json.loads(raw)
        if "error" in data:
            return None
        candles = data.get("candles")
        if not candles or not isinstance(candles, list):
            return None
        df = pd.DataFrame(candles)
        if "epoch" in df.columns:
            df["timestamp"] = pd.to_datetime(df["epoch"], unit="s", utc=True)
        if "tick_volume" not in df.columns and "volume" not in df.columns:
            # Estimasi aktivitas bar dari rentang harga sintetis bila feed WS tidak mengirim volume
            df["tick_volume"] = (
                (pd.to_numeric(df["high"], errors="coerce") - pd.to_numeric(df["low"], errors="coerce"))
                .abs()
                .fillna(0.0)
                * 100.0
                + 50.0
            ).round(0)
        return df
    except Exception:
        return None
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


def generate_valid_ohlcv_template(symbol: str, tf: str, sym_cfg: Dict[str, Any], out_csv_path: Path) -> pd.DataFrame:
    """
    Membuat template/sampel data indeks sintetis yang valid secara statistik
    (24/7 UTC, regime-switching volatility clustering sesuai profil VOL_100 / VOL_88)
    apabila file lokal belum ada di repositori.
    """
    out_csv_path.parent.mkdir(parents=True, exist_ok=True)
    tf_sec = TIMEFRAME_SECONDS[tf]
    n_bars = TEMPLATE_BARS_COUNT[tf]
    now_epoch = int(utc_now().timestamp())
    last_closed_epoch = ((now_epoch // tf_sec) - 1) * tf_sec
    epochs = [last_closed_epoch - (n_bars - 1 - i) * tf_sec for i in range(n_bars)]

    seed = int(sym_cfg["synthetic_seed"]) + tf_sec
    rng = np.random.default_rng(seed)
    annual_vol = float(sym_cfg["synthetic_annual_vol"])
    dt_years = tf_sec / (365.0 * 24.0 * 3600.0)
    base_sigma = annual_vol * math.sqrt(dt_years)

    digits = int(sym_cfg["digits"])
    tick_size = float(sym_cfg["tick_size"])
    price = float(sym_cfg["synthetic_seed_price"])

    rows: List[Dict[str, Any]] = []
    drift_regime = 0.0
    vol_mult = 1.0

    for i, ep in enumerate(epochs):
        if i % 45 == 0:
            drift_regime = float(rng.choice([-0.00055, -0.00025, 0.0, 0.00025, 0.00055], p=[0.18, 0.20, 0.24, 0.20, 0.18]))
            vol_mult = float(rng.uniform(0.75, 1.35))

        sigma = base_sigma * vol_mult
        ret = drift_regime + float(rng.normal(0.0, sigma))
        open_p = round_to_tick(price, tick_size, digits)
        close_p = round_to_tick(max(tick_size * 100, open_p * math.exp(ret)), tick_size, digits)

        wick_up = abs(float(rng.normal(0.0, sigma * 0.65))) * max(open_p, close_p)
        wick_dn = abs(float(rng.normal(0.0, sigma * 0.65))) * min(open_p, close_p)
        high_p = round_to_tick(max(open_p, close_p) + wick_up, tick_size, digits)
        low_p = round_to_tick(max(tick_size * 50, min(open_p, close_p) - wick_dn), tick_size, digits)

        tick_vol = int(max(40, round(180 + abs(ret / max(sigma, EPS)) * 220 + rng.uniform(0, 90))))
        ts_str = datetime.fromtimestamp(ep, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append(
            {
                "timestamp": ts_str,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p,
                "tick_volume": tick_vol,
            }
        )
        price = close_p

    df = pd.DataFrame(rows)
    df.to_csv(out_csv_path, index=False)
    return df


def sanitize_and_validate_ohlcv(
    raw_df: pd.DataFrame,
    symbol: str,
    tf: str,
    sym_cfg: Dict[str, Any],
    auditor: ForensicAuditor,
) -> Tuple[Optional[pd.DataFrame], str]:
    if raw_df is None or raw_df.empty:
        return None, "EMPTY_DATAFRAME"

    df = raw_df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]

    ts_col = None
    for cand in ("timestamp", "time", "datetime", "date", "epoch"):
        if cand in df.columns:
            ts_col = cand
            break
    if ts_col is None:
        return None, "MISSING_TIMESTAMP_COLUMN"

    if ts_col == "epoch" or pd.api.types.is_numeric_dtype(df[ts_col]):
        num_ts = pd.to_numeric(df[ts_col], errors="coerce")
        unit = "ms" if num_ts.dropna().median() > 1e11 else "s"
        df["timestamp"] = pd.to_datetime(num_ts, unit=unit, utc=True, errors="coerce")
    else:
        df["timestamp"] = pd.to_datetime(df[ts_col], utc=True, errors="coerce")

    for col in ("open", "high", "low", "close"):
        if col not in df.columns:
            return None, f"MISSING_COLUMN_{col.upper()}"
        df[col] = pd.to_numeric(df[col], errors="coerce")

    if "tick_volume" in df.columns:
        df["volume"] = pd.to_numeric(df["tick_volume"], errors="coerce")
    elif "volume" in df.columns:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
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

    # Kalibrasi harga ke skala MT5 Headway (jika sumber eksternal berbeda skala/offset)
    scale = float(sym_cfg["price_scale"])
    offset = float(sym_cfg["price_offset"])
    for col in ("open", "high", "low", "close"):
        df[col] = df[col] * scale + offset

    # Koreksi integritas wick internal
    df["high"] = np.maximum(df["high"], np.maximum(df["open"], df["close"]))
    df["low"] = np.minimum(df["low"], np.minimum(df["open"], df["close"]))

    # Isi volume yang hilang dengan proksi rentang bar sintetis
    if df["volume"].isna().all() or (df["volume"].fillna(0) <= 0).all():
        bar_range = (df["high"] - df["low"]).abs()
        med_range = max(float(bar_range.median()), float(sym_cfg["tick_size"]))
        df["volume"] = ((bar_range / med_range) * 150.0 + 50.0).round(2)
    else:
        med_vol = float(df["volume"].dropna().median()) if not df["volume"].dropna().empty else 100.0
        df["volume"] = df["volume"].fillna(max(med_vol, 1.0)).clip(lower=1.0)

    # Deteksi & sanitasi spike anomali ekstrem
    max_jump = float(sym_cfg["max_single_bar_jump_pct"])
    returns = df["close"].pct_change().abs().fillna(0.0)
    bar_ranges = (df["high"] - df["low"]).abs()
    med_atr = max(float(bar_ranges.rolling(20, min_periods=5).median().iloc[-1]), float(sym_cfg["tick_size"]))

    # Cek bar terbaru apakah mengalami spike anomali merusak
    latest_jump = float(returns.iloc[-1])
    latest_range = float(bar_ranges.iloc[-1])
    if latest_jump > max_jump and latest_range > 8.5 * med_atr:
        return None, f"ANOMALY_SPIKE_LATEST (jump={latest_jump:.4f}, range={latest_range:.4f})"

    # Sanitasi spike ekstrem pada bar historis lama agar indikator tidak bias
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

    # Cek stale timestamp (apakah data tidak bergerak / terlalu tua dibanding UTC sekarang)
    tf_sec = TIMEFRAME_SECONDS[tf]
    last_ts = df["timestamp"].iloc[-1].to_pydatetime()
    age_sec = (utc_now() - last_ts).total_seconds()
    max_stale_sec = tf_sec * MAX_STALE_MULTIPLIER + 120.0
    if age_sec > max_stale_sec:
        return None, f"STALE_TIMESTAMP (age={int(age_sec)}s > max={int(max_stale_sec)}s)"

    # Cek flatline beruntun (feed beku)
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


def fetch_ohlcv_with_failover(
    symbol: str,
    tf: str,
    sym_cfg: Dict[str, Any],
    auditor: ForensicAuditor,
) -> Tuple[Optional[pd.DataFrame], str, str]:
    """
    Urutan failover:
      1. URL publik khusus per simbol+TF via env: DATA_URL_<SYMBOL>_<TF>
      2. URL base publik via env: PUBLIC_DATA_BASE_URL/<SYMBOL>_<TF>.csv atau .json
      3. WebSocket publik opsional (WS_ENDPOINT_URL) — aman terhadap error Cloudflare 520
      4. File lokal repo: data/<SYMBOL>_<TF>.csv atau .json (otomatis dibuat template jika belum ada)
    """
    candidates: List[Tuple[str, str]] = []
    specific_url = os.getenv(f"DATA_URL_{symbol}_{tf}", "").strip()
    if specific_url:
        candidates.append(("HTTP_ENV_URL", specific_url))

    base_url = GLOBAL_CONFIG["public_data_base_url"]
    if base_url:
        candidates.append(("HTTP_BASE_CSV", f"{base_url}/{symbol}_{tf}.csv"))
        candidates.append(("HTTP_BASE_JSON", f"{base_url}/{symbol}_{tf}.json"))

    failure_reasons: List[str] = []

    for src_name, url in candidates:
        raw_df = _fetch_http_public_feed(url, GLOBAL_CONFIG["http_timeout_sec"])
        if raw_df is not None:
            clean_df, reason = sanitize_and_validate_ohlcv(raw_df, symbol, tf, sym_cfg, auditor)
            if clean_df is not None:
                return clean_df, src_name, "OK"
            failure_reasons.append(f"{src_name}:{reason}")
        else:
            failure_reasons.append(f"{src_name}:FETCH_FAILED")

    ws_url = GLOBAL_CONFIG["ws_endpoint_url"]
    if ws_url:
        ws_raw = _fetch_public_websocket_candles(
            ws_url,
            str(sym_cfg["ws_symbol"]),
            tf,
            MIN_BARS_REQUIRED[tf] + 150,
            GLOBAL_CONFIG["ws_timeout_sec"],
        )
        if ws_raw is not None:
            clean_df, reason = sanitize_and_validate_ohlcv(ws_raw, symbol, tf, sym_cfg, auditor)
            if clean_df is not None:
                return clean_df, "PUBLIC_WS", "OK"
            failure_reasons.append(f"PUBLIC_WS:{reason}")
        else:
            failure_reasons.append("PUBLIC_WS:WS_FAILED_OR_520")

    if not GLOBAL_CONFIG["strict_remote_data"]:
        data_dir = Path(GLOBAL_CONFIG["data_dir"])
        csv_path = data_dir / f"{symbol}_{tf}.csv"
        json_path = data_dir / f"{symbol}_{tf}.json"

        local_df: Optional[pd.DataFrame] = None
        local_src = ""
        if csv_path.exists():
            try:
                local_df = pd.read_csv(csv_path)
                local_src = "LOCAL_CSV"
            except Exception as exc:
                failure_reasons.append(f"LOCAL_CSV:READ_ERR({exc})")
        elif json_path.exists():
            try:
                local_df = _parse_raw_ohlcv_payload(json_path.read_text(encoding="utf-8"), str(json_path))
                local_src = "LOCAL_JSON"
            except Exception as exc:
                failure_reasons.append(f"LOCAL_JSON:READ_ERR({exc})")
        elif GLOBAL_CONFIG["auto_create_local_template"]:
            local_df = generate_valid_ohlcv_template(symbol, tf, sym_cfg, csv_path)
            local_src = "LOCAL_TEMPLATE_CREATED"
            auditor.log(
                "DATA_BOOTSTRAP",
                symbol,
                "ALL",
                tf,
                "TEMPLATE_CREATED",
                "Generated initial valid local OHLCV template CSV",
                {"path": str(csv_path), "bars": len(local_df)},
            )

        if local_df is not None:
            clean_df, reason = sanitize_and_validate_ohlcv(local_df, symbol, tf, sym_cfg, auditor)
            if clean_df is not None:
                return clean_df, local_src, "OK"
            failure_reasons.append(f"{local_src}:{reason}")

    return None, "NONE", "; ".join(failure_reasons) if failure_reasons else "NO_DATA_SOURCE_AVAILABLE"


# ==============================================================================
# 6. INDIKATOR KUANTITATIF, STRUKTUR PASAR, WICK FILTER & REGIME
# ==============================================================================

def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    close = out["close"]
    high = out["high"]
    low = out["low"]
    open_p = out["open"]
    vol = out["volume"]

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
    out["atr14"] = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean().clip(lower=EPS)
    out["atr_rank"] = out["atr14"].rolling(100, min_periods=20).rank(pct=True).fillna(0.5)

    # Directional Movement & ADX (Wilder)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=out.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=out.index)

    tr_smooth = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean().clip(lower=EPS)
    out["plus_di"] = 100.0 * (plus_dm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / tr_smooth)
    out["minus_di"] = 100.0 * (minus_dm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / tr_smooth)
    dx = 100.0 * ((out["plus_di"] - out["minus_di"]).abs() / (out["plus_di"] + out["minus_di"] + EPS))
    out["adx14"] = dx.ewm(alpha=1.0 / 14.0, adjust=False).mean().fillna(15.0)

    # RSI 14
    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs = gain / (loss + EPS)
    out["rsi14"] = 100.0 - (100.0 / (1.0 + rs))

    # Rolling Z-Score dengan proteksi + 1e-8
    roll_mean = close.rolling(20, min_periods=10).mean()
    roll_std = close.rolling(20, min_periods=10).std(ddof=0)
    out["zscore20"] = ((close - roll_mean) / (roll_std + EPS)).fillna(0.0)

    # Volume / Tick-activity flow Z-score
    vol_mean = vol.rolling(20, min_periods=10).mean()
    vol_std = vol.rolling(20, min_periods=10).std(ddof=0)
    out["vol_z20"] = ((vol - vol_mean) / (vol_std + EPS)).fillna(0.0)

    # Anatomi candle
    out["candle_range"] = (high - low).clip(lower=EPS)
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
    lookback: int = 90,
) -> Dict[str, Any]:
    """
    Mendeteksi Swing High/Low terkonfirmasi tanpa look-ahead bias hingga bar end_idx,
    serta BOS (Break of Structure) dan ChoCh (Change of Character).
    """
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

    # Bias efektif terkini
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
    """
    Penyaring Wick / Fakeout NON-MENGHAMBAT:
    - Jika terjadi sweep likuiditas searah setup -> +8 poin konfluensi.
    - Jika terjadi penolakan wick tajam melawan setup (potensi jebakan) -> -10 poin penalti.
    - Jika tidak ada sweep -> 0 (setup valid tetap bisa lolos).
    """
    sh = float(structure["last_swing_high"])
    sl = float(structure["last_swing_low"])

    bull_sweep = False
    bear_sweep = False
    for idx in range(max(0, end_idx - 1), end_idx + 1):
        row = df.iloc[idx]
        body = max(float(row["candle_body"]), EPS)
        if float(row["low"]) < sl and float(row["close"]) > sl and float(row["lower_wick"]) > 1.25 * body:
            bull_sweep = True
        if float(row["high"]) > sh and float(row["close"]) < sh and float(row["upper_wick"]) > 1.25 * body:
            bear_sweep = True

    if candidate_dir == "BUY":
        if bull_sweep and not bear_sweep:
            return 8, "BULL_SWEEP_CONFIRMED"
        if bear_sweep:
            return -10, "BEAR_TRAP_WICK_WARNING"
    elif candidate_dir == "SELL":
        if bear_sweep and not bull_sweep:
            return 8, "BEAR_SWEEP_CONFIRMED"
        if bull_sweep:
            return -10, "BULL_TRAP_WICK_WARNING"
    return 0, "NEUTRAL_WICK"


def classify_regime(row: pd.Series) -> str:
    adx = float(row["adx14"])
    atr = float(row["atr14"])
    atr_rank = float(row["atr_rank"])
    c_range = float(row["candle_range"])
    ema9 = float(row["ema9"])
    ema21 = float(row["ema21"])
    ema50 = float(row["ema50"])
    zscore = float(row["zscore20"])

    if atr_rank > 0.94 or c_range > 3.2 * atr:
        return "HIGH_VOL_SPIKE"
    if adx < 16.0 and abs(ema21 - ema50) / (atr + EPS) < 0.35:
        return "CHOPPY"
    if atr_rank > 0.62 and adx >= 20.0 and abs(zscore) >= 1.05:
        return "BREAKOUT"
    if adx >= 18.0 and ((ema9 > ema21 > ema50) or (ema9 < ema21 < ema50)):
        return "TREND"
    return "RANGE"


def get_closed_bar_index(df: pd.DataFrame, tf: str) -> int:
    """
    Memastikan evaluasi dilakukan pada candle TERTUTUP terbaru agar tidak repaint.
    Jika bar terakhir masih berjalan (< now_utc - tf_sec), gunakan bar -2.
    """
    if len(df) < 3:
        return len(df) - 1
    tf_sec = TIMEFRAME_SECONDS[tf]
    last_ts = df["timestamp"].iloc[-1].to_pydatetime()
    if (utc_now() - last_ts).total_seconds() < tf_sec - 5:
        return len(df) - 2
    return len(df) - 1


def get_tf_bias(df: pd.DataFrame, target_ts: pd.Timestamp) -> str:
    eligible = df[df["timestamp"] <= target_ts]
    if len(eligible) < 30:
        return "RANGE"
    idx = len(eligible) - 1
    row = eligible.iloc[idx]
    struct = analyze_structure_at_index(eligible, idx)
    ema_bull = float(row["ema21"]) > float(row["ema50"]) and float(row["close"]) > float(row["ema21"])
    ema_bear = float(row["ema21"]) < float(row["ema50"]) and float(row["close"]) < float(row["ema21"])

    if ema_bull and struct["bias"] in ("BULL", "RANGE"):
        return "BULL"
    if ema_bear and struct["bias"] in ("BEAR", "RANGE"):
        return "BEAR"
    if struct["bias"] in ("BULL", "BEAR"):
        return struct["bias"]
    return "RANGE"


# ==============================================================================
# 7. MESIN EVALUASI SINYAL DUAL-MODE (SCALP & SWING)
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
) -> Dict[str, Any]:
    row = primary_df.iloc[end_idx]
    regime = classify_regime(row)
    adx = float(row["adx14"])
    plus_di = float(row["plus_di"])
    minus_di = float(row["minus_di"])
    rsi = float(row["rsi14"])
    zscore = float(row["zscore20"])
    vol_z = float(row["vol_z20"])
    atr = float(row["atr14"])
    ema9 = float(row["ema9"])
    ema21 = float(row["ema21"])
    ema50 = float(row["ema50"])
    close_p = float(row["close"])
    open_p = float(row["open"])
    body_ratio = float(row["body_ratio"])

    min_score = int(min_score_override if min_score_override is not None else mode_cfg["min_score"])
    sl_mult = float(sl_mult_override if sl_mult_override is not None else mode_cfg["sl_atr_mult"])
    tp_rr = mode_cfg["tp_rr"]
    if tp1_rr_override is not None:
        tp_rr = (float(tp1_rr_override), float(tp1_rr_override) + 0.85, float(tp1_rr_override) + 1.85)

    if regime in ("CHOPPY", "HIGH_VOL_SPIKE"):
        return {"decision": "NO_SIGNAL", "reason": f"REGIME_FILTER ({regime})", "regime": regime, "score": 0, "zscore": zscore}

    if adx < float(mode_cfg["min_adx"]):
        return {"decision": "NO_SIGNAL", "reason": f"WEAK_ADX ({adx:.1f} < {mode_cfg['min_adx']})", "regime": regime, "score": 0, "zscore": zscore}

    struct = analyze_structure_at_index(primary_df, end_idx)

    # Hitung skor masing-masing arah (BUY dan SELL) secara objektif
    best_eval: Optional[Dict[str, Any]] = None
    for direction in ("BUY", "SELL"):
        score = 0
        reasons: List[str] = []

        # 1. Trend & EMA alignment (maks 22)
        if direction == "BUY":
            if ema9 > ema21 > ema50 and close_p > ema21:
                score += 22
            elif ema9 > ema21 and close_p > ema21:
                score += 14
            elif close_p > ema50:
                score += 7
            else:
                reasons.append("EMA_NOT_BULL")
        else:
            if ema9 < ema21 < ema50 and close_p < ema21:
                score += 22
            elif ema9 < ema21 and close_p < ema21:
                score += 14
            elif close_p < ema50:
                score += 7
            else:
                reasons.append("EMA_NOT_BEAR")

        # 2. Struktur Pasar: BOS / ChoCh / Swing Bias (maks 22)
        if direction == "BUY":
            if struct["bos"] == "BULL_BOS" or struct["choch"] == "BULL_CHOCH":
                score += 22
            elif struct["bias"] == "BULL":
                score += 15
            elif struct["bias"] == "RANGE":
                score += 6
            else:
                reasons.append("STRUCT_BEAR")
        else:
            if struct["bos"] == "BEAR_BOS" or struct["choch"] == "BEAR_CHOCH":
                score += 22
            elif struct["bias"] == "BEAR":
                score += 15
            elif struct["bias"] == "RANGE":
                score += 6
            else:
                reasons.append("STRUCT_BULL")

        # 3. Keselarasan Multi-Timeframe (maks 20)
        mtf_conflict = False
        if direction == "BUY":
            if context_bias == "BEAR" or macro_bias == "BEAR":
                mtf_conflict = True
                reasons.append(f"MTF_CONFLICT(ctx={context_bias},mac={macro_bias})")
            else:
                if context_bias == "BULL":
                    score += 12
                elif context_bias == "RANGE":
                    score += 6
                if macro_bias == "BULL":
                    score += 8
                elif macro_bias == "RANGE":
                    score += 4
        else:
            if context_bias == "BULL" or macro_bias == "BULL":
                mtf_conflict = True
                reasons.append(f"MTF_CONFLICT(ctx={context_bias},mac={macro_bias})")
            else:
                if context_bias == "BEAR":
                    score += 12
                elif context_bias == "RANGE":
                    score += 6
                if macro_bias == "BEAR":
                    score += 8
                elif macro_bias == "RANGE":
                    score += 4

        # 4. Momentum, ADX/DI & Tekanan Candle (maks 16)
        if direction == "BUY":
            if plus_di > minus_di and 48.0 <= rsi <= 69.0:
                score += 10
            elif plus_di > minus_di and 42.0 <= rsi <= 73.0:
                score += 6
            else:
                reasons.append(f"MOM_WEAK(RSI={rsi:.1f})")
            if close_p > open_p and body_ratio >= 0.42:
                score += 6
        else:
            if minus_di > plus_di and 31.0 <= rsi <= 52.0:
                score += 10
            elif minus_di > plus_di and 27.0 <= rsi <= 58.0:
                score += 6
            else:
                reasons.append(f"MOM_WEAK(RSI={rsi:.1f})")
            if close_p < open_p and body_ratio >= 0.42:
                score += 6

        # 5. Tick/Volume Flow & Rolling Z-Score Discipline (maks 12)
        z_cap = float(mode_cfg["zscore_entry_cap"])
        z_overextended = False
        if direction == "BUY":
            if 0.0 <= zscore <= 1.75:
                score += 7
            elif -0.60 <= zscore < 0.0:
                score += 4
            elif zscore > z_cap:
                z_overextended = True
                reasons.append(f"ZSCORE_OVEREXTENDED({zscore:+.2f})")
        else:
            if -1.75 <= zscore <= 0.0:
                score += 7
            elif 0.0 < zscore <= 0.60:
                score += 4
            elif zscore < -z_cap:
                z_overextended = True
                reasons.append(f"ZSCORE_OVEREXTENDED({zscore:+.2f})")

        if vol_z >= 0.15:
            score += 5
        elif vol_z >= -0.40:
            score += 2

        # 6. Wick / Fakeout Filter (Non-menghambat: bonus +8 atau penalti -10)
        wick_pts, wick_tag = evaluate_wick_fakeout(primary_df, end_idx, struct, direction)
        score = max(0, min(100, score + wick_pts))

        eval_obj = {
            "direction": direction,
            "score": int(score),
            "mtf_conflict": mtf_conflict,
            "z_overextended": z_overextended,
            "wick_tag": wick_tag,
            "reasons": reasons,
        }
        if best_eval is None or eval_obj["score"] > best_eval["score"]:
            best_eval = eval_obj

    assert best_eval is not None
    direction = best_eval["direction"]
    score = best_eval["score"]

    if best_eval["mtf_conflict"]:
        return {
            "decision": "NO_SIGNAL",
            "reason": "; ".join(best_eval["reasons"]),
            "regime": regime,
            "score": score,
            "zscore": zscore,
        }
    if best_eval["z_overextended"]:
        return {
            "decision": "NO_SIGNAL",
            "reason": "; ".join(best_eval["reasons"]),
            "regime": regime,
            "score": score,
            "zscore": zscore,
        }
    if score < min_score:
        return {
            "decision": "NO_SIGNAL",
            "reason": f"SCORE_BELOW_THRESHOLD ({score} < {min_score}; {', '.join(best_eval['reasons']) or 'CONFLUENCE_LOW'})",
            "regime": regime,
            "score": score,
            "zscore": zscore,
        }

    # Kalkulasi harga Entry, SL, TP1, TP2, TP3 sesuai presisi simbol MT5 Headway
    digits = int(sym_cfg["digits"])
    tick_size = float(sym_cfg["tick_size"])
    spread_price = float(sym_cfg["spread_points"]) * tick_size
    slippage_price = float(sym_cfg["slippage_points"]) * tick_size
    min_stop_dist = max(float(sym_cfg["min_stop_ticks"]) * tick_size, spread_price * 2.2)

    raw_sl_dist = max(atr * sl_mult, min_stop_dist)
    if spread_price / max(raw_sl_dist, EPS) > float(sym_cfg["max_spread_to_sl_ratio"]):
        return {
            "decision": "NO_SIGNAL",
            "reason": f"SPREAD_TO_SL_TOO_HIGH ({spread_price:.{digits}f}/{raw_sl_dist:.{digits}f})",
            "regime": regime,
            "score": score,
            "zscore": zscore,
        }

    entry = round_to_tick(close_p, tick_size, digits)
    zone_half = min(
        atr * float(mode_cfg["entry_zone_atr_mult"]),
        entry * float(mode_cfg["entry_zone_max_pct"]),
    )
    zone_half = max(zone_half, tick_size * 5.0)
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

    # Validasi wajib urutan harga sebelum mengizinkan sinyal keluar
    ok_order, order_reason = validate_price_order(direction, entry, sl, tp1, tp2, tp3, min_stop_dist)
    if not ok_order:
        return {
            "decision": "NO_SIGNAL",
            "reason": f"INVALID_PRICE_ORDER ({order_reason})",
            "regime": regime,
            "score": score,
            "zscore": zscore,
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
        "spread_price": round(spread_price, digits),
        "slippage_price": round(slippage_price, digits),
        "wick_tag": best_eval["wick_tag"],
        "adx": round(adx, 1),
        "rsi": round(rsi, 1),
    }


# ==============================================================================
# 8. BACKTEST REALISTIS, GRID SEARCH BERPENALTI, & EVALUASI OUT-OF-SAMPLE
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
    """
    Simulasi bar-by-bar tanpa look-ahead bias dengan biaya spread + slippage + komisi MT5,
    resolusi konservatif SL-sebelum-TP dalam bar yang sama, dan breakeven trail @ TP1.
    """
    tick_size = float(sym_cfg["tick_size"])
    spread_price = float(sym_cfg["spread_points"]) * tick_size
    slippage_price = float(sym_cfg["slippage_points"]) * tick_size
    cost_half = (spread_price * 0.5) + slippage_price
    tp_weights = mode_cfg["tp_weights"]

    # Peta bias MTF untuk pencarian cepat berbasis timestamp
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

        ctx_row = context_df.iloc[ctx_pos]
        mac_row = macro_df.iloc[mac_pos]
        ctx_bias = "BULL" if float(ctx_row["ema21"]) > float(ctx_row["ema50"]) else "BEAR"
        mac_bias = "BULL" if float(mac_row["ema21"]) > float(mac_row["ema50"]) else "BEAR"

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
        # Pastikan open bar berikutnya masih berada dalam zona entry valid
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
                # Konservatif: cek SL terlebih dahulu bila dalam satu bar tersentuh keduanya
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
                    active_sl = max(active_sl, fill_entry)  # Trail BE @ TP1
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
                    active_sl = min(active_sl, fill_entry)  # Trail BE @ TP1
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

        # Kurangi komisi berbasis R bila ada
        comm_usd = float(sym_cfg.get("commission_per_lot_usd", 0.0))
        if comm_usd > 0:
            realized_r -= 0.02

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
    win_rate = (wins / trades) * 100.0 if trades > 0 else 0.0
    net_ret_pct = (equity - 1.0) * 100.0

    return {
        "trades": trades,
        "wins": wins,
        "win_rate_pct": round(win_rate, 1),
        "profit_factor": round(pf, 2),
        "expectancy_r": round(expectancy_r, 3),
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
    split_idx = min(split_idx, n - 30)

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
                    sample_penalty = 0.0 if res["trades"] >= min_tr else (min_tr - res["trades"]) * 4.0
                    dd_penalty = res["max_drawdown_pct"] * 1.45
                    pf_capped = min(res["profit_factor"], 4.0)
                    obj = (
                        (res["expectancy_r"] * 24.0)
                        + (pf_capped * 8.0)
                        + (res["net_return_pct"] * 0.35)
                        - dd_penalty
                        - sample_penalty
                    )
                    if obj > best_obj:
                        best_obj = obj
                        best_is_res = res
                        best_params = {"sl_mult": float(sl_m), "tp1_rr": float(tp1_r), "min_score": int(sc_min)}

    # Evaluasi Out-of-Sample tanpa mengubah parameter hasil IS
    oos_res = simulate_backtest(
        primary_df, context_df, macro_df, split_idx, n, sym_cfg, mode_cfg,
        best_params["sl_mult"], best_params["tp1_rr"], best_params["min_score"],
    )

    is_healthy = (
        oos_res["trades"] >= GLOBAL_CONFIG["min_oos_trades"]
        and oos_res["profit_factor"] >= 1.00
    )
    audit_status = "VALIDATED_OOS" if is_healthy else "OOS_LOW_EDGE_OR_SAMPLE"
    auditor.log(
        "BACKTEST_VALIDATION",
        symbol,
        mode,
        mode_cfg["primary_tf"],
        audit_status,
        f"IS trades={best_is_res['trades']}, OOS trades={oos_res['trades']}, OOS PF={oos_res['profit_factor']}",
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
    fig, axes = plt.subplots(2, 2, figsize=(13, 8), dpi=130)
    fig.patch.set_facecolor("#0d1117")
    flat_axes = axes.flatten()

    for idx in range(4):
        ax = flat_axes[idx]
        ax.set_facecolor("#161b22")
        ax.tick_params(colors="#c9d1d9", labelsize=8)
        for spine in ax.spines.values():
            spine.set_color("#30363d")

        if idx >= len(bt_results):
            ax.set_title("No Data", color="#8b949e", fontsize=10)
            continue

        item = bt_results[idx]
        is_eq = item["is"]["equity_curve"]
        oos_eq = item["oos"]["equity_curve"]
        oos_scale = is_eq[-1] if is_eq else 1.0
        combined_eq = list(is_eq) + [oos_scale * x for x in oos_eq[1:]]
        x_vals = list(range(len(combined_eq)))
        split_x = max(0, len(is_eq) - 1)

        ax.plot(x_vals[: split_x + 1], combined_eq[: split_x + 1], color="#58a6ff", linewidth=1.8, label="In-Sample (70%)")
        if len(combined_eq) > split_x + 1:
            ax.plot(x_vals[split_x:], combined_eq[split_x:], color="#3fb950", linewidth=2.0, label="Out-of-Sample (30%)")
        ax.axvline(split_x, color="#f0883e", linestyle="--", linewidth=1.0, alpha=0.85)
        ax.axhline(1.0, color="#8b949e", linestyle=":", linewidth=0.9, alpha=0.6)

        oos = item["oos"]
        in_s = item["is"]
        title = (
            f"{item['symbol']} | {item['mode']} — "
            f"IS PF:{in_s['profit_factor']:.2f} ({in_s['trades']}t) | "
            f"OOS PF:{oos['profit_factor']:.2f} ({oos['trades']}t) DD:{oos['max_drawdown_pct']:.1f}%"
        )
        ax.set_title(title, color="#f0f6fc", fontsize=9.2, fontweight="bold", pad=8)
        ax.set_xlabel("Closed Trades", color="#8b949e", fontsize=8)
        ax.set_ylabel("Equity (Base 1.0)", color="#8b949e", fontsize=8)
        ax.grid(color="#21262d", linestyle="-", linewidth=0.6)
        ax.legend(loc="upper left", fontsize=7.5, facecolor="#0d1117", edgecolor="#30363d", labelcolor="#c9d1d9")

    fig.suptitle(
        f"VOL_100 & VOL_88 Quantitative Backtest (IS vs OOS + Spread/Slippage) | {utc_now().strftime('%Y-%m-%d %H:%M UTC')}",
        color="#f0f6fc",
        fontsize=11,
        fontweight="bold",
        y=0.98,
    )
    plt.tight_layout(rect=[0, 0, 1, 0.95])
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
        f"📐 Lot: <code>{sig['lot']:.2f}</code> | Skor: <code>{sig['score']}/100</code> | Regime: <code>{sig['regime']}</code>\n"
        f"🔄 Trail: Aktif @ TP1 (BE) | 🕒 <code>{now_hhmm}</code>\n"
        f"📊 Zona: <code>{emin_str}-{emax_str}</code> | Z: <code>{sig['zscore']:+.2f}</code> | OOS PF: <code>{sig['oos_pf']:.2f}</code>"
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
        lines = [f"📡 <b>STATUS LIVE VOL_100 &amp; VOL_88</b> | 🕒 <code>{utc_now().strftime('%H:%M UTC')}</code>"]
        for symbol in ("VOL_100", "VOL_88"):
            snap = snapshots.get(symbol, {})
            if snap.get("outage"):
                lines.append(f"• <b>{symbol}</b>: <code>DATA_OUTAGE</code> ({snap.get('reason', 'N/A')})")
                continue
            digits = int(SYMBOLS_CONFIG[symbol]["digits"])
            price_str = format_price(float(snap.get("price", 0.0)), digits)
            scalp = snap.get("SCALP", {})
            swing = snap.get("SWING", {})
            last_sig = db.get_last_signal(symbol)
            last_txt = (
                f"{last_sig['mode']} {last_sig['direction']} @ {format_price(float(last_sig['entry']), digits)}"
                if last_sig
                else "Belum ada"
            )
            lines.append(
                f"• <b>{symbol}</b> (<code>{price_str}</code>)\n"
                f"  SCALP: <code>{scalp.get('decision', 'NO_SIGNAL')}</code> ({scalp.get('score', 0)}/100, {scalp.get('regime', '-')}) — {scalp.get('reason', '-')}\n"
                f"  SWING: <code>{swing.get('decision', 'NO_SIGNAL')}</code> ({swing.get('score', 0)}/100, {swing.get('regime', '-')}) — {swing.get('reason', '-')}\n"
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
        f"Sumber data VOL_100/VOL_88 gagal, kosong, atau stale.\n"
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

    try:
        daily_count = db.count_signals_today_utc()
        for symbol, sym_cfg in SYMBOLS_CONFIG.items():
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

            tf_frames: Dict[str, pd.DataFrame] = {}
            tf_sources: Dict[str, str] = {}
            symbol_failed = False

            for tf in needed_tfs:
                df_tf, src, reason = fetch_ohlcv_with_failover(symbol, tf, sym_cfg, auditor)
                if df_tf is None:
                    symbol_failed = True
                    outage_reasons.append(f"{symbol}_{tf}: {reason}")
                    auditor.log("DATA_FEED", symbol, "ALL", tf, "DATA_OUTAGE", reason)
                    break
                tf_frames[tf] = compute_indicators(df_tf)
                tf_sources[tf] = src

            if symbol_failed:
                snapshots[symbol] = {"outage": True, "reason": outage_reasons[-1]}
                continue

            # Harga referensi terkini dari TF terkecil (M5)
            m5_df = tf_frames[MODE_CONFIG["SCALP"]["primary_tf"]]
            closed_m5_idx = get_closed_bar_index(m5_df, MODE_CONFIG["SCALP"]["primary_tf"])
            latest_live_price = float(m5_df["close"].iloc[-1])

            snapshots[symbol] = {
                "outage": False,
                "price": latest_live_price,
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

                closed_idx = get_closed_bar_index(p_df, p_tf)
                closed_ts = p_df["timestamp"].iloc[closed_idx]
                ctx_bias = get_tf_bias(c_df, closed_ts)
                mac_bias = get_tf_bias(m_df, closed_ts)

                best_p = bt["best_params"]
                eval_res = evaluate_setup_at_index(
                    p_df,
                    closed_idx,
                    ctx_bias,
                    mac_bias,
                    sym_cfg,
                    mode_cfg,
                    sl_mult_override=best_p["sl_mult"],
                    tp1_rr_override=best_p["tp1_rr"],
                    min_score_override=best_p["min_score"],
                )

                # Guard batas zona entry valid terhadap harga terkini agar tidak mengejar harga jauh
                if eval_res["decision"] in ("BUY", "SELL"):
                    if not (eval_res["entry_min"] <= latest_live_price <= eval_res["entry_max"]):
                        eval_res = {
                            "decision": "NO_SIGNAL",
                            "reason": f"OUTSIDE_VALID_ENTRY_ZONE (live={latest_live_price:.{sym_cfg['digits']}f})",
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
                        "oos_pf": bt["oos"]["profit_factor"],
                    }

                    msg = format_signal_notification(sig_payload, int(sym_cfg["digits"]))
                    send_telegram_message(msg)
                    send_discord_message(msg)
                    db.record_signal(sig_payload)
                    daily_count += 1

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

        # Render grafik backtest jika ada hasil simulasi
        if bt_results:
            render_backtest_chart(bt_results, GLOBAL_CONFIG["chart_path"])
            if GLOBAL_CONFIG["send_chart_on_signal"]:
                send_telegram_photo(
                    GLOBAL_CONFIG["chart_path"],
                    f"📈 Backtest IS vs OOS VOL_100 & VOL_88 ({utc_now().strftime('%Y-%m-%d %H:%M UTC')})",
                )

        # Layani perintah /check di Telegram secara tervalidasi
        process_telegram_check_command(db, snapshots)

        # Tangani kondisi DATA_OUTAGE secara aman (catat audit, lapor Telegram, exit 0)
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
