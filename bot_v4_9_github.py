"""
==============================================================================
XAUUSD INSTITUTIONAL MULTI-STYLE SETUP ANALYZER (5-LAYER PIPELINE)
==============================================================================
Modul Python bersih, modular, dan terdokumentasi penuh untuk analisis setup
XAUUSD lintas tiga gaya trading:
  - SCALPING : TF Bias Besar (M15 / M5)  -> TF Eksekusi (M1 / M5)
  - INTRADAY : TF Bias Besar (H1 / H4)   -> TF Eksekusi (M15 / M5)
  - SWING    : TF Bias Besar (H4 / D1)   -> TF Eksekusi (H1 / M15)

Alur 5 Lapis Disiplin & Objektif:
  1. Peta Fase & Multi-TF Top-Down (Bias, Fase Gelombang, Struktur Bersih/Choppy)
  2. Zona Pantau (Fibonacci Retracement + Order Block + Target Ekstensi)
  3. Likuiditas & Sesi (BSL/SSL, Equal Highs/Lows, Sweep, Sesi, Spread, News)
  4. Pemicu, Validasi & Ruang Gerak (BOS/CHoCH pasca-reaksi zona + ATR/RSI)
  5. Invalidasi & Keputusan (Batas SL/Wave Rule + EKSEKUSI/TUNGGU/LEWATI)

Dirancang agar berjalan mulus baik dengan NumPy/Pandas maupun Pure Python
(tanpa error impor pada environment minimal) serta kompatibel langsung dengan
pipeline bot kuantitatif v4.9-hardened.
==============================================================================
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo
import math

NY_TZ = ZoneInfo("America/New_York")
LDN_TZ = ZoneInfo("Europe/London")


class TradingStyle(str, Enum):
    """Gaya trading beserta pasangan timeframe bias & eksekusi."""
    SCALPING = "SCALPING"
    INTRADAY = "INTRADAY"
    SWING = "SWING"


class BiasDirection(str, Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    NEUTRAL = "NEUTRAL"


class StructureQuality(str, Enum):
    CLEAN = "CLEAN"
    CHOPPY = "CHOPPY"
    NARROW_SIDEWAYS = "NARROW_SIDEWAYS"


class WavePhase(str, Enum):
    IMPULSE = "IMPULSE"
    CORRECTION = "CORRECTION"
    UNCLEAR = "UNCLEAR"


class TradeVerdict(str, Enum):
    EXECUTE = "EKSEKUSI"
    WAIT_CONFIRMATION = "TUNGGU KONFIRMASI"
    SKIP = "LEWATI (NO TRADE)"


STYLE_TIMEFRAMES: Dict[TradingStyle, Dict[str, Any]] = {
    TradingStyle.SCALPING: {
        "htf_primary": "M15",
        "htf_secondary": "M5",
        "ltf_primary": "M5",
        "ltf_trigger": "M1",
        "swing_lookback_htf": 3,
        "swing_lookback_ltf": 2,
        "min_room_atr": 1.35,
        "max_spread_pts": 0.45,
        "eq_tol_atr": 0.18,
    },
    TradingStyle.INTRADAY: {
        "htf_primary": "H4",
        "htf_secondary": "H1",
        "ltf_primary": "M15",
        "ltf_trigger": "M5",
        "swing_lookback_htf": 3,
        "swing_lookback_ltf": 3,
        "min_room_atr": 1.60,
        "max_spread_pts": 0.65,
        "eq_tol_atr": 0.22,
    },
    TradingStyle.SWING: {
        "htf_primary": "D1",
        "htf_secondary": "H4",
        "ltf_primary": "H1",
        "ltf_trigger": "M15",
        "swing_lookback_htf": 3,
        "swing_lookback_ltf": 3,
        "min_room_atr": 2.00,
        "max_spread_pts": 0.90,
        "eq_tol_atr": 0.25,
    },
}


@dataclass(frozen=True)
class Candle:
    """Representasi bar OHLCV kausal tunggal (timestamp UTC)."""
    ts: str
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    @property
    def range(self) -> float:
        return max(self.high - self.low, 1e-9)

    @property
    def body(self) -> float:
        return abs(self.close - self.open)

    @property
    def is_bullish(self) -> bool:
        return self.close > self.open

    @property
    def is_bearish(self) -> bool:
        return self.close < self.open


@dataclass(frozen=True)
class SwingPoint:
    """Titik pivot Swing High / Swing Low terkonfirmasi secara kausal."""
    index: int
    ts: str
    price: float
    kind: str  # "HIGH" | "LOW"


@dataclass(frozen=True)
class OrderBlock:
    """Zona Order Block institusional yang diikuti displacement/BOS."""
    kind: str  # "BULLISH_OB" | "BEARISH_OB"
    low: float
    high: float
    mid: float
    origin_ts: str
    displacement_atr: float
    mitigated: bool


@dataclass(frozen=True)
class LiquidityPool:
    """Area likuiditas terdekat (Swing High/Low atau Equal Highs/Lows)."""
    label: str  # "BSL" | "SSL" | "EQH" | "EQL"
    price: float
    swept: bool
    sweep_ts: Optional[str] = None


@dataclass(frozen=True)
class PhaseMapResult:
    bias: BiasDirection
    wave_phase: WavePhase
    wave_label: str
    structure_quality: StructureQuality
    htf_adx: float
    htf_er: float
    htf_swings: Tuple[SwingPoint, ...]
    rationale: str


@dataclass(frozen=True)
class WatchZoneResult:
    impulse_start: float
    impulse_end: float
    fib_500: float
    fib_618: float
    fib_786: float
    zone_low: float
    zone_high: float
    order_block: Optional[OrderBlock]
    targets: Dict[str, float]
    price_in_zone: bool


@dataclass(frozen=True)
class LiquiditySessionResult:
    session_name: str
    session_conducive: bool
    spread_pts: float
    spread_ok: bool
    news_risk: str
    pools: Tuple[LiquidityPool, ...]
    nearest_sweep: Optional[LiquidityPool]


@dataclass(frozen=True)
class TriggerValidationResult:
    structure_signal: str  # "CHoCH_BULL" | "BOS_BULL" | "CHoCH_BEAR" | "BOS_BEAR" | "NONE"
    zone_reaction_confirmed: bool
    atr_ltf: float
    rsi_ltf: float
    rsi_state: str
    room_to_target_atr: float
    trigger_price: Optional[float]
    notes: str


@dataclass(frozen=True)
class InvalidationDecision:
    verdict: TradeVerdict
    direction: Optional[str]  # "BUY" | "SELL" | None
    entry_plan: Optional[float]
    invalidation_sl: Optional[float]
    tp1: Optional[float]
    tp2: Optional[float]
    rr_to_tp1: Optional[float]
    rr_to_tp2: Optional[float]
    void_scenario: str
    reasons: Tuple[str, ...]


@dataclass(frozen=True)
class XAUUSDSetupReport:
    style: TradingStyle
    timeframes: Dict[str, Any]
    current_price: float
    layer1_phase: PhaseMapResult
    layer2_zone: WatchZoneResult
    layer3_liquidity: LiquiditySessionResult
    layer4_trigger: TriggerValidationResult
    layer5_decision: InvalidationDecision

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ==============================================================================
# UTILITAS INDIKATOR KAUSAL (PURE PYTHON, PRESISI SAMA DENGAN PANDAS/WILDER)
# ==============================================================================
def compute_atr_series(candles: Sequence[Candle], period: int = 14) -> List[float]:
    """Menghitung Wilder ATR(14) secara kausal tanpa lookahead."""
    n = len(candles)
    if n == 0:
        return []
    tr = [candles[0].range]
    for i in range(1, n):
        pc = candles[i - 1].close
        c = candles[i]
        tr.append(max(c.high - c.low, abs(c.high - pc), abs(c.low - pc)))
    atr = [0.0] * n
    alpha = 1.0 / float(period)
    cur = tr[0]
    for i in range(n):
        cur = tr[i] if i == 0 else (alpha * tr[i] + (1.0 - alpha) * cur)
        atr[i] = cur
    return atr


def compute_rsi_series(candles: Sequence[Candle], period: int = 14) -> List[float]:
    """Menghitung Wilder RSI(14) secara kausal."""
    n = len(candles)
    if n == 0:
        return []
    rsi = [50.0] * n
    alpha = 1.0 / float(period)
    avg_g = 0.0
    avg_l = 0.0
    for i in range(1, n):
        diff = candles[i].close - candles[i - 1].close
        g = max(diff, 0.0)
        l = max(-diff, 0.0)
        avg_g = alpha * g + (1.0 - alpha) * avg_g
        avg_l = alpha * l + (1.0 - alpha) * avg_l
        rs = avg_g / (avg_l + 1e-10)
        rsi[i] = 100.0 - (100.0 / (1.0 + rs))
    return rsi


def compute_ema_series(values: Sequence[float], span: int) -> List[float]:
    """Menghitung EMA standar secara kausal."""
    if not values:
        return []
    alpha = 2.0 / (float(span) + 1.0)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(alpha * float(v) + (1.0 - alpha) * out[-1])
    return out


def compute_adx_and_er(candles: Sequence[Candle], period: int = 14) -> Tuple[float, float]:
    """Menghitung ADX(14) Wilder dan Kaufman Efficiency Ratio(20) terakhir."""
    n = len(candles)
    if n < period + 5:
        return 15.0, 0.20

    alpha = 1.0 / float(period)
    rma_tr = candles[0].range
    rma_pdm = 0.0
    rma_mdm = 0.0
    adx = 15.0
    for i in range(1, n):
        up = candles[i].high - candles[i - 1].high
        dn = candles[i - 1].low - candles[i].low
        pdm = up if (up > dn and up > 0.0) else 0.0
        mdm = dn if (dn > up and dn > 0.0) else 0.0
        pc = candles[i - 1].close
        tr = max(candles[i].high - candles[i].low, abs(candles[i].high - pc), abs(candles[i].low - pc))
        rma_tr = alpha * tr + (1.0 - alpha) * rma_tr
        rma_pdm = alpha * pdm + (1.0 - alpha) * rma_pdm
        rma_mdm = alpha * mdm + (1.0 - alpha) * rma_mdm
        pdi = 100.0 * rma_pdm / (rma_tr + 1e-10)
        mdi = 100.0 * rma_mdm / (rma_tr + 1e-10)
        dx = 100.0 * abs(pdi - mdi) / (pdi + mdi + 1e-10)
        adx = alpha * dx + (1.0 - alpha) * adx

    win = min(20, n - 1)
    net_move = abs(candles[-1].close - candles[-1 - win].close)
    path = sum(abs(candles[j].close - candles[j - 1].close) for j in range(n - win, n))
    er = net_move / (path + 1e-10)
    return round(adx, 2), round(er, 3)


def extract_causal_swings_points(candles: Sequence[Candle], lookback: int = 3) -> List[SwingPoint]:
    """
    Mengekstrak Swing High dan Swing Low secara kausal.
    Sebuah fraktal di indeks `k` hanya sah setelah `k + lookback` candle tertutup.
    """
    n = len(candles)
    points: List[SwingPoint] = []
    for i in range(2 * lookback, n):
        k = i - lookback
        window = candles[k - lookback : k + lookback + 1]
        hi_k = candles[k].high
        lo_k = candles[k].low
        if hi_k == max(c.high for c in window):
            if not points or points[-1].kind != "HIGH" or hi_k > points[-1].price:
                points.append(SwingPoint(index=k, ts=candles[k].ts, price=hi_k, kind="HIGH"))
        if lo_k == min(c.low for c in window):
            if not points or points[-1].kind != "LOW" or lo_k < points[-1].price:
                points.append(SwingPoint(index=k, ts=candles[k].ts, price=lo_k, kind="LOW"))
    points.sort(key=lambda s: s.index)
    return points


# ==============================================================================
# ANALYZER UTAMA 5 LAPIS
# ==============================================================================
class XAUUSDInstitutionalAnalyzer:
    """
    Analyzer objektif 5 lapis untuk XAUUSD pada gaya SCALPING, INTRADAY, SWING.
    """

    def analyze(
        self,
        style: TradingStyle,
        htf_candles: Sequence[Candle],
        ltf_candles: Sequence[Candle],
        spread_pts: float = 0.35,
        now_utc: Optional[datetime] = None,
        news_blackout_active: bool = False,
        news_note: str = "Tidak ada rilis USD High-Impact dalam +/-45 menit",
    ) -> XAUUSDSetupReport:
        if len(htf_candles) < 30 or len(ltf_candles) < 30:
            raise ValueError("Minimal 30 candle HTF dan 30 candle LTF diperlukan untuk analisis objektif.")

        cfg = STYLE_TIMEFRAMES[style]
        cur_px = ltf_candles[-1].close
        ref_dt = now_utc or datetime.now(timezone.utc)

        layer1 = self._layer1_phase_mtf(htf_candles, cfg["swing_lookback_htf"])
        layer2 = self._layer2_watch_zone(htf_candles, layer1, cur_px)
        layer3 = self._layer3_liquidity_session(
            ltf_candles, htf_candles, layer1, cfg, spread_pts, ref_dt, news_blackout_active, news_note
        )
        layer4 = self._layer4_trigger_room(
            ltf_candles, layer1, layer2, cfg["swing_lookback_ltf"]
        )
        layer5 = self._layer5_invalidation_decision(
            style, cfg, cur_px, layer1, layer2, layer3, layer4
        )

        return XAUUSDSetupReport(
            style=style,
            timeframes=dict(cfg),
            current_price=round(cur_px, 2),
            layer1_phase=layer1,
            layer2_zone=layer2,
            layer3_liquidity=layer3,
            layer4_trigger=layer4,
            layer5_decision=layer5,
        )

    def _layer1_phase_mtf(
        self, htf_candles: Sequence[Candle], swing_lb: int
    ) -> PhaseMapResult:
        closes = [c.close for c in htf_candles]
        ema20 = compute_ema_series(closes, 20)[-1]
        ema50 = compute_ema_series(closes, 50)[-1]
        atr_htf = compute_atr_series(htf_candles, 14)[-1]
        adx, er = compute_adx_and_er(htf_candles, 14)
        swings = extract_causal_swings_points(htf_candles, lookback=swing_lb)

        highs = [s for s in swings if s.kind == "HIGH"]
        lows = [s for s in swings if s.kind == "LOW"]

        hh_hl = len(highs) >= 2 and len(lows) >= 2 and highs[-1].price > highs[-2].price and lows[-1].price > lows[-2].price
        lh_ll = len(highs) >= 2 and len(lows) >= 2 and highs[-1].price < highs[-2].price and lows[-1].price < lows[-2].price

        cur_close = closes[-1]
        ema_sep_atr = abs(ema20 - ema50) / max(atr_htf, 1e-9)

        # Penentuan kebersihan struktur (anti-chop / anti-sideways sempit)
        recent_hi = max(c.high for c in htf_candles[-12:])
        recent_lo = min(c.low for c in htf_candles[-12:])
        band_atr = (recent_hi - recent_lo) / max(atr_htf, 1e-9)

        if adx < 17.5 and er < 0.22:
            quality = StructureQuality.CHOPPY
        elif band_atr < 2.2 and ema_sep_atr < 0.25:
            quality = StructureQuality.NARROW_SIDEWAYS
        elif (hh_hl or lh_ll) and (adx >= 20.0 or er >= 0.26):
            quality = StructureQuality.CLEAN
        elif adx >= 26.0 and er >= 0.15 and ema_sep_atr >= 0.35:
            quality = StructureQuality.CLEAN
        elif adx >= 18.0 and ema_sep_atr >= 0.45 and er >= 0.22:
            quality = StructureQuality.CLEAN
        else:
            quality = StructureQuality.CHOPPY

        # Bias HTF
        if (hh_hl or (ema20 > ema50 and cur_close > ema50)) and not lh_ll:
            bias = BiasDirection.BULLISH
        elif (lh_ll or (ema20 < ema50 and cur_close < ema50)) and not hh_hl:
            bias = BiasDirection.BEARISH
        else:
            bias = BiasDirection.NEUTRAL

        # Fase gelombang tanpa memaksakan hitungan Elliott jika struktur kacau
        if quality != StructureQuality.CLEAN or bias == BiasDirection.NEUTRAL or not highs or not lows:
            phase = WavePhase.UNCLEAR
            label = "Sideways / Konsolidasi Choppy (struktur belum bersih)"
        else:
            last_h = highs[-1]
            last_l = lows[-1]
            if bias == BiasDirection.BULLISH:
                if last_h.index > last_l.index and cur_close < last_h.price and cur_close > last_l.price:
                    phase = WavePhase.CORRECTION
                    label = "Koreksi Sehat (Pullback Wave 2/4 pasca leg impuls naik)"
                elif cur_close >= last_h.price:
                    phase = WavePhase.IMPULSE
                    label = "Ekspansi Impuls Bullish (Wave 3/5 lanjutan)"
                else:
                    phase = WavePhase.CORRECTION
                    label = "Retracement Dalam menuju Support Struktural"
            else:
                if last_l.index > last_h.index and cur_close > last_l.price and cur_close < last_h.price:
                    phase = WavePhase.CORRECTION
                    label = "Koreksi Sehat (Pullback Wave 2/4 pasca leg impuls turun)"
                elif cur_close <= last_l.price:
                    phase = WavePhase.IMPULSE
                    label = "Ekspansi Impuls Bearish (Wave 3/5 lanjutan)"
                else:
                    phase = WavePhase.CORRECTION
                    label = "Retracement Naik menuju Supply Struktural"

        rationale = (
            f"EMA20={ema20:.2f} vs EMA50={ema50:.2f} | ADX={adx:.1f} | ER={er:.2f} | "
            f"Rentang 12-bar={band_atr:.2f}xATR | Struktur={'HH/HL' if hh_hl else ('LH/LL' if lh_ll else 'Campuran')}"
        )
        return PhaseMapResult(
            bias=bias,
            wave_phase=phase,
            wave_label=label,
            structure_quality=quality,
            htf_adx=adx,
            htf_er=er,
            htf_swings=tuple(swings[-6:]),
            rationale=rationale,
        )

    def _layer2_watch_zone(
        self, htf_candles: Sequence[Candle], phase_res: PhaseMapResult, cur_px: float
    ) -> WatchZoneResult:
        atr_htf = compute_atr_series(htf_candles, 14)[-1]
        swings = list(phase_res.htf_swings)
        highs = [s for s in swings if s.kind == "HIGH"]
        lows = [s for s in swings if s.kind == "LOW"]

        if phase_res.bias == BiasDirection.BEARISH and highs and lows:
            imp_start = highs[-1].price
            imp_end = lows[-1].price
            if imp_start <= imp_end and len(highs) >= 2:
                imp_start = max(h.price for h in highs)
            leg = max(imp_start - imp_end, atr_htf)
            fib_500 = imp_end + 0.500 * leg
            fib_618 = imp_end + 0.618 * leg
            fib_786 = imp_end + 0.786 * leg
            targets = {
                "swing_ext_1.000": round(imp_end, 2),
                "fib_ext_1.272": round(imp_start - 1.272 * leg, 2),
                "fib_ext_1.618": round(imp_start - 1.618 * leg, 2),
            }
            ob = self._find_relevant_ob(htf_candles, "BEARISH", fib_500, fib_786, atr_htf)
        else:
            imp_start = lows[-1].price if lows else min(c.low for c in htf_candles[-20:])
            imp_end = highs[-1].price if highs else max(c.high for c in htf_candles[-20:])
            if imp_end <= imp_start:
                imp_start = min(c.low for c in htf_candles[-20:])
                imp_end = max(c.high for c in htf_candles[-20:])
            leg = max(imp_end - imp_start, atr_htf)
            fib_500 = imp_end - 0.500 * leg
            fib_618 = imp_end - 0.618 * leg
            fib_786 = imp_end - 0.786 * leg
            targets = {
                "swing_ext_1.000": round(imp_end, 2),
                "fib_ext_1.272": round(imp_start + 1.272 * leg, 2),
                "fib_ext_1.618": round(imp_start + 1.618 * leg, 2),
            }
            ob = self._find_relevant_ob(htf_candles, "BULLISH", fib_786, fib_500, atr_htf)

        z_lo = round(min(fib_500, fib_618, ob.low if ob else fib_618), 2)
        z_hi = round(max(fib_500, fib_618, ob.high if ob else fib_500), 2)
        in_zone = (z_lo - 0.25 * atr_htf) <= cur_px <= (z_hi + 0.25 * atr_htf)

        return WatchZoneResult(
            impulse_start=round(imp_start, 2),
            impulse_end=round(imp_end, 2),
            fib_500=round(fib_500, 2),
            fib_618=round(fib_618, 2),
            fib_786=round(fib_786, 2),
            zone_low=z_lo,
            zone_high=z_hi,
            order_block=ob,
            targets=targets,
            price_in_zone=in_zone,
        )

    def _find_relevant_ob(
        self,
        candles: Sequence[Candle],
        bias_side: str,
        zone_min: float,
        zone_max: float,
        atr_val: float,
    ) -> Optional[OrderBlock]:
        """
        Mencari Order Block valid (candle berlawanan terakhir sebelum impuls/displacement
        >= 1.1x ATR) yang berada di dekat atau di dalam zona Fibonacci 50%-78.6%.
        """
        n = len(candles)
        best: Optional[OrderBlock] = None
        for i in range(max(2, n - 40), n - 2):
            c = candles[i]
            nxt = candles[i + 1]
            nxt2 = candles[i + 2]
            if bias_side == "BULLISH" and c.is_bearish:
                disp = max(nxt.close - c.high, nxt2.close - c.high)
                if disp >= 0.8 * atr_val:
                    ob_lo, ob_hi = c.low, c.high
                    if ob_hi >= zone_min - 0.6 * atr_val and ob_lo <= zone_max + 0.6 * atr_val:
                        mitigated = any(bar.low < ob_lo for bar in candles[i + 2 : -1])
                        best = OrderBlock(
                            kind="BULLISH_OB",
                            low=round(ob_lo, 2),
                            high=round(ob_hi, 2),
                            mid=round(0.5 * (ob_lo + ob_hi), 2),
                            origin_ts=c.ts,
                            displacement_atr=round(disp / max(atr_val, 1e-9), 2),
                            mitigated=mitigated,
                        )
            elif bias_side == "BEARISH" and c.is_bullish:
                disp = max(c.low - nxt.close, c.low - nxt2.close)
                if disp >= 0.8 * atr_val:
                    ob_lo, ob_hi = c.low, c.high
                    if ob_hi >= zone_min - 0.6 * atr_val and ob_lo <= zone_max + 0.6 * atr_val:
                        mitigated = any(bar.high > ob_hi for bar in candles[i + 2 : -1])
                        best = OrderBlock(
                            kind="BEARISH_OB",
                            low=round(ob_lo, 2),
                            high=round(ob_hi, 2),
                            mid=round(0.5 * (ob_lo + ob_hi), 2),
                            origin_ts=c.ts,
                            displacement_atr=round(disp / max(atr_val, 1e-9), 2),
                            mitigated=mitigated,
                        )
        return best

    def _layer3_liquidity_session(
        self,
        ltf_candles: Sequence[Candle],
        htf_candles: Sequence[Candle],
        phase_res: PhaseMapResult,
        cfg: Dict[str, Any],
        spread_pts: float,
        ref_dt: datetime,
        news_blackout_active: bool,
        news_note: str,
    ) -> LiquiditySessionResult:
        atr_ltf = compute_atr_series(ltf_candles, 14)[-1]
        swings_ltf = extract_causal_swings_points(ltf_candles, lookback=cfg["swing_lookback_ltf"])
        tol = float(cfg["eq_tol_atr"]) * atr_ltf

        pools: List[LiquidityPool] = []
        ltf_highs = [s for s in swings_ltf if s.kind == "HIGH"]
        ltf_lows = [s for s in swings_ltf if s.kind == "LOW"]

        # Deteksi Equal Highs (EQH) dan Equal Lows (EQL)
        for i in range(len(ltf_highs) - 1):
            a, b = ltf_highs[i], ltf_highs[i + 1]
            if abs(a.price - b.price) <= tol:
                lvl = round(max(a.price, b.price), 2)
                swept_bar = next((c for c in ltf_candles[b.index + 1 :] if c.high > lvl and c.close <= lvl), None)
                pools.append(LiquidityPool("EQH", lvl, swept_bar is not None, swept_bar.ts if swept_bar else None))
        for i in range(len(ltf_lows) - 1):
            a, b = ltf_lows[i], ltf_lows[i + 1]
            if abs(a.price - b.price) <= tol:
                lvl = round(min(a.price, b.price), 2)
                swept_bar = next((c for c in ltf_candles[b.index + 1 :] if c.low < lvl and c.close >= lvl), None)
                pools.append(LiquidityPool("EQL", lvl, swept_bar is not None, swept_bar.ts if swept_bar else None))

        if ltf_highs:
            sh = ltf_highs[-1]
            swept_bar = next((c for c in ltf_candles[sh.index + 1 :] if c.high > sh.price and c.close <= sh.price), None)
            pools.append(LiquidityPool("BSL", round(sh.price, 2), swept_bar is not None, swept_bar.ts if swept_bar else None))
        if ltf_lows:
            sl = ltf_lows[-1]
            swept_bar = next((c for c in ltf_candles[sl.index + 1 :] if c.low < sl.price and c.close >= sl.price), None)
            pools.append(LiquidityPool("SSL", round(sl.price, 2), swept_bar is not None, swept_bar.ts if swept_bar else None))

        deduped_pools: List[LiquidityPool] = []
        for pool in pools:
            if not any(
                p.label == pool.label and abs(p.price - pool.price) <= max(0.25, 0.2 * atr_ltf)
                for p in deduped_pools
            ):
                deduped_pools.append(pool)
        pools = deduped_pools

        # Evaluasi Sesi London / NY / Overlap
        utc_dt = ref_dt if ref_dt.tzinfo else ref_dt.replace(tzinfo=timezone.utc)
        ldn = utc_dt.astimezone(LDN_TZ)
        ny = utc_dt.astimezone(NY_TZ)
        ny_mins = ny.hour * 60 + ny.minute

        if ny.weekday() >= 5 or (ny.weekday() == 4 and ny.hour >= 17) or (ny.weekday() == 6 and ny.hour < 18):
            sess_name = "Market Tutup (Akhir Pekan)"
            sess_ok = False
        elif (16 * 60 + 55) <= ny_mins <= (18 * 60 + 5):
            sess_name = "Rollover Blackout (Spread Lebar)"
            sess_ok = False
        elif 8 <= ldn.hour < 17 and 8 <= ny.hour < 12:
            sess_name = "London / New York Overlap (Likuiditas Puncak)"
            sess_ok = True
        elif 7 <= ldn.hour < 16:
            sess_name = "Sesi London (Aktif)"
            sess_ok = True
        elif 8 <= ny.hour < 16:
            sess_name = "Sesi New York (Aktif)"
            sess_ok = True
        else:
            sess_name = "Sesi Asia / Off-Peak"
            sess_ok = False

        spread_ok = spread_pts <= float(cfg["max_spread_pts"])
        sweeps = [p for p in pools if p.swept]
        nearest_sweep = sweeps[-1] if sweeps else None

        return LiquiditySessionResult(
            session_name=sess_name,
            session_conducive=sess_ok and not news_blackout_active,
            spread_pts=round(spread_pts, 3),
            spread_ok=spread_ok,
            news_risk=("HIGH_IMPACT_BLACKOUT: " + news_note) if news_blackout_active else news_note,
            pools=tuple(pools[-6:]),
            nearest_sweep=nearest_sweep,
        )

    def _layer4_trigger_room(
        self,
        ltf_candles: Sequence[Candle],
        phase_res: PhaseMapResult,
        zone_res: WatchZoneResult,
        swing_lb_ltf: int,
    ) -> TriggerValidationResult:
        atr_ltf = compute_atr_series(ltf_candles, 14)[-1]
        rsi_ltf = compute_rsi_series(ltf_candles, 14)[-1]
        swings = extract_causal_swings_points(ltf_candles, lookback=swing_lb_ltf)
        last = ltf_candles[-1]
        recent = ltf_candles[-6:]

        # Cek reaksi nyata di dalam zona (bukan sekadar sentuh garis)
        if phase_res.bias == BiasDirection.BULLISH:
            touched_zone = any(c.low <= zone_res.zone_high for c in recent)
            rejected_up = (
                last.is_bullish
                and (last.close - last.low) / last.range >= 0.55
                and last.body / last.range >= 0.35
            )
            ltf_highs = [s for s in swings if s.kind == "HIGH"]
            prior_lh = ltf_highs[-1].price if ltf_highs else max(c.high for c in ltf_candles[-8:-1])
            choch_or_bos = last.close > prior_lh and last.is_bullish
            sig_label = (
                "CHoCH_BULL"
                if (choch_or_bos and len(ltf_highs) >= 2 and ltf_highs[-1].price < ltf_highs[-2].price)
                else ("BOS_BULL" if choch_or_bos else "NONE")
            )
            reaction_ok = touched_zone and (rejected_up or choch_or_bos)
            target_ref = zone_res.targets.get("swing_ext_1.000", last.close)
            room_atr = max(0.0, (target_ref - last.close) / max(atr_ltf, 1e-9))
        elif phase_res.bias == BiasDirection.BEARISH:
            touched_zone = any(c.high >= zone_res.zone_low for c in recent)
            rejected_dn = (
                last.is_bearish
                and (last.high - last.close) / last.range >= 0.55
                and last.body / last.range >= 0.35
            )
            ltf_lows = [s for s in swings if s.kind == "LOW"]
            prior_hl = ltf_lows[-1].price if ltf_lows else min(c.low for c in ltf_candles[-8:-1])
            choch_or_bos = last.close < prior_hl and last.is_bearish
            sig_label = (
                "CHoCH_BEAR"
                if (choch_or_bos and len(ltf_lows) >= 2 and ltf_lows[-1].price > ltf_lows[-2].price)
                else ("BOS_BEAR" if choch_or_bos else "NONE")
            )
            reaction_ok = touched_zone and (rejected_dn or choch_or_bos)
            target_ref = zone_res.targets.get("swing_ext_1.000", last.close)
            room_atr = max(0.0, (last.close - target_ref) / max(atr_ltf, 1e-9))
        else:
            sig_label = "NONE"
            reaction_ok = False
            room_atr = 0.0

        if rsi_ltf >= 72.0:
            rsi_state = "OVERBOUGHT (waspada kejenuhan beli)"
        elif rsi_ltf <= 28.0:
            rsi_state = "OVERSOLD (waspada kejenuhan jual)"
        elif 45.0 <= rsi_ltf <= 65.0:
            rsi_state = "SEHAT_BULLISH_MOMENTUM"
        elif 35.0 <= rsi_ltf < 45.0:
            rsi_state = "SEHAT_BEARISH_MOMENTUM"
        else:
            rsi_state = "NETRAL"

        notes = (
            f"Sinyal LTF={sig_label} | Reaksi zona={'YA' if reaction_ok else 'BELUM'} | "
            f"ATR_LTF={atr_ltf:.2f} | RSI={rsi_ltf:.1f} ({rsi_state}) | Ruang gerak={room_atr:.2f}xATR"
        )
        return TriggerValidationResult(
            structure_signal=sig_label,
            zone_reaction_confirmed=reaction_ok,
            atr_ltf=round(atr_ltf, 2),
            rsi_ltf=round(rsi_ltf, 1),
            rsi_state=rsi_state,
            room_to_target_atr=round(room_atr, 2),
            trigger_price=round(last.close, 2) if sig_label != "NONE" else None,
            notes=notes,
        )

    def _layer5_invalidation_decision(
        self,
        style: TradingStyle,
        cfg: Dict[str, Any],
        cur_px: float,
        l1: PhaseMapResult,
        l2: WatchZoneResult,
        l3: LiquiditySessionResult,
        l4: TriggerValidationResult,
    ) -> InvalidationDecision:
        reasons: List[str] = []

        # Aturan keras: WAJIB LEWATI jika struktur tidak bersih atau kondisi tidak kondusif
        if l1.structure_quality != StructureQuality.CLEAN or l1.bias == BiasDirection.NEUTRAL:
            reasons.append(f"Struktur HTF {l1.structure_quality.value} / bias {l1.bias.value} tidak layak eksekusi.")
            return InvalidationDecision(
                verdict=TradeVerdict.SKIP,
                direction=None,
                entry_plan=None,
                invalidation_sl=None,
                tp1=None,
                tp2=None,
                rr_to_tp1=None,
                rr_to_tp2=None,
                void_scenario="Tidak ada posisi; tunggu breakout bersih HTF membentuk HH/HL atau LH/LL.",
                reasons=tuple(reasons),
            )

        if not l3.spread_ok:
            reasons.append(f"Spread {l3.spread_pts:.2f} > batas {cfg['max_spread_pts']:.2f} ({style.value}).")
        if "HIGH_IMPACT_BLACKOUT" in l3.news_risk:
            reasons.append("Window berita USD High-Impact aktif.")
        if style == TradingStyle.SCALPING and not l3.session_conducive:
            reasons.append(f"Sesi '{l3.session_name}' kurang ideal untuk scalping spread ketat.")
        if reasons:
            return InvalidationDecision(
                verdict=TradeVerdict.SKIP,
                direction=None,
                entry_plan=None,
                invalidation_sl=None,
                tp1=None,
                tp2=None,
                rr_to_tp1=None,
                rr_to_tp2=None,
                void_scenario="Lewati eksekusi karena friksi spread/berita/sesi tidak kondusif.",
                reasons=tuple(reasons),
            )

        direction = "BUY" if l1.bias == BiasDirection.BULLISH else "SELL"
        buf = max(0.35 * l4.atr_ltf, 0.50)

        if direction == "BUY":
            ob_floor = l2.order_block.low if l2.order_block else l2.fib_786
            wave_floor = l2.impulse_start
            sl = round(max(wave_floor - buf, min(ob_floor, l2.fib_618) - buf), 2)
            # Pastikan SL tetap di bawah zona & tidak melanggar wave-1 invalidation
            if sl >= l2.zone_low:
                sl = round(l2.zone_low - buf, 2)
            tp1 = round(l2.targets["swing_ext_1.000"], 2)
            tp2 = round(l2.targets["fib_ext_1.272"], 2)
            entry_ref = round(cur_px if l4.structure_signal.endswith("BULL") else l2.zone_high, 2)
            risk = max(entry_ref - sl, 1e-9)
            rr1 = round((tp1 - entry_ref) / risk, 2)
            rr2 = round((tp2 - entry_ref) / risk, 2)
            overbought_block = l4.rsi_ltf >= 72.0
            void_txt = (
                f"Setup BUY BATAL jika candle H1/M15 tutup di bawah {sl:.2f} "
                f"(menembus batas bawah OB/Wave origin {l2.impulse_start:.2f})."
            )
        else:
            ob_ceil = l2.order_block.high if l2.order_block else l2.fib_786
            wave_ceil = l2.impulse_start
            sl = round(min(wave_ceil + buf, max(ob_ceil, l2.fib_618) + buf), 2)
            if sl <= l2.zone_high:
                sl = round(l2.zone_high + buf, 2)
            tp1 = round(l2.targets["swing_ext_1.000"], 2)
            tp2 = round(l2.targets["fib_ext_1.272"], 2)
            entry_ref = round(cur_px if l4.structure_signal.endswith("BEAR") else l2.zone_low, 2)
            risk = max(sl - entry_ref, 1e-9)
            rr1 = round((entry_ref - tp1) / risk, 2)
            rr2 = round((entry_ref - tp2) / risk, 2)
            overbought_block = l4.rsi_ltf <= 28.0
            void_txt = (
                f"Setup SELL BATAL jika candle H1/M15 tutup di atas {sl:.2f} "
                f"(menembus batas atas OB/Wave origin {l2.impulse_start:.2f})."
            )

        if l4.room_to_target_atr < float(cfg["min_room_atr"]) or rr1 < 1.10:
            reasons.append(
                f"Ruang gerak ({l4.room_to_target_atr:.2f}xATR) atau R:R TP1 ({rr1:.2f}) belum memadai."
            )
            return InvalidationDecision(
                verdict=TradeVerdict.SKIP,
                direction=direction,
                entry_plan=entry_ref,
                invalidation_sl=sl,
                tp1=tp1,
                tp2=tp2,
                rr_to_tp1=rr1,
                rr_to_tp2=rr2,
                void_scenario=void_txt,
                reasons=tuple(reasons),
            )

        if overbought_block:
            reasons.append(f"RSI LTF ekstrem ({l4.rsi_ltf:.1f}); jangan kejar harga tanpa pullback mikro.")
            return InvalidationDecision(
                verdict=TradeVerdict.WAIT_CONFIRMATION,
                direction=direction,
                entry_plan=entry_ref,
                invalidation_sl=sl,
                tp1=tp1,
                tp2=tp2,
                rr_to_tp1=rr1,
                rr_to_tp2=rr2,
                void_scenario=void_txt,
                reasons=tuple(reasons),
            )

        trigger_matches = (
            (direction == "BUY" and l4.structure_signal in ("CHoCH_BULL", "BOS_BULL"))
            or (direction == "SELL" and l4.structure_signal in ("CHoCH_BEAR", "BOS_BEAR"))
        )
        if trigger_matches and l4.zone_reaction_confirmed and l2.price_in_zone:
            reasons.append(
                f"Konfirmasi {l4.structure_signal} setelah reaksi nyata di zona Fib/OB dengan R:R {rr1:.2f}/{rr2:.2f}."
            )
            return InvalidationDecision(
                verdict=TradeVerdict.EXECUTE,
                direction=direction,
                entry_plan=entry_ref,
                invalidation_sl=sl,
                tp1=tp1,
                tp2=tp2,
                rr_to_tp1=rr1,
                rr_to_tp2=rr2,
                void_scenario=void_txt,
                reasons=tuple(reasons),
            )

        reasons.append(
            f"Menunggu harga masuk zona [{l2.zone_low:.2f}-{l2.zone_high:.2f}] dan membentuk CHoCH/BOS LTF searah {direction}."
        )
        return InvalidationDecision(
            verdict=TradeVerdict.WAIT_CONFIRMATION,
            direction=direction,
            entry_plan=round(l2.order_block.mid if l2.order_block else 0.5 * (l2.fib_500 + l2.fib_618), 2),
            invalidation_sl=sl,
            tp1=tp1,
            tp2=tp2,
            rr_to_tp1=rr1,
            rr_to_tp2=rr2,
            void_scenario=void_txt,
            reasons=tuple(reasons),
        )


def format_report_markdown(report: XAUUSDSetupReport) -> str:
    """Merender laporan 5 lapis menjadi ringkasan terstruktur yang objektif."""
    tf = report.timeframes
    l1, l2, l3, l4, l5 = (
        report.layer1_phase,
        report.layer2_zone,
        report.layer3_liquidity,
        report.layer4_trigger,
        report.layer5_decision,
    )
    ob_txt = (
        f"{l2.order_block.kind} [{l2.order_block.low:.2f}-{l2.order_block.high:.2f}] "
        f"(disp {l2.order_block.displacement_atr}xATR)"
        if l2.order_block
        else "Tidak ada OB terpisah; gunakan Fib 50%-61.8% murni"
    )
    return (
        f"### XAUUSD — {report.style.value} "
        f"(HTF {tf['htf_primary']}/{tf['htf_secondary']} -> LTF {tf['ltf_primary']}/{tf['ltf_trigger']})\n"
        f"- **1. Peta Fase & Multi-TF**: Bias `{l1.bias.value}` | Fase `{l1.wave_phase.value}` ({l1.wave_label}) | "
        f"Struktur `{l1.structure_quality.value}` ({l1.rationale})\n"
        f"- **2. Zona Pantau (Fib + OB)**: Leg `{l2.impulse_start:.2f} -> {l2.impulse_end:.2f}` | "
        f"Fib 50% `{l2.fib_500:.2f}` / 61.8% `{l2.fib_618:.2f}` | OB: {ob_txt} | "
        f"Target: TP1 `{l2.targets.get('swing_ext_1.000')}`, TP2 `{l2.targets.get('fib_ext_1.272')}`, TP3 `{l2.targets.get('fib_ext_1.618')}`\n"
        f"- **3. Likuiditas & Sesi**: Sesi `{l3.session_name}` | Spread `{l3.spread_pts:.2f}` "
        f"({'OK' if l3.spread_ok else 'LEBAR'}) | News: {l3.news_risk}\n"
        f"- **4. Pemicu & Ruang Gerak**: {l4.notes}\n"
        f"- **5. Invalidasi & Keputusan**: **{l5.verdict.value}**"
        + (
            f" ({l5.direction} @ `{l5.entry_plan}`, SL `{l5.invalidation_sl}`, TP1 `{l5.tp1}`, TP2 `{l5.tp2}`, R:R `{l5.rr_to_tp1}/{l5.rr_to_tp2}`)"
            if l5.invalidation_sl is not None
            else ""
        )
        + f" | Batal: {l5.void_scenario}"
    )
