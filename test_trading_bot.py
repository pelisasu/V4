import json
import math
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone

import trading_bot as bot


class ForensicHardeningTests(unittest.TestCase):
    def test_scalping_bar_close_expiry_not_immediately_stale(self) -> None:
        # 15m bar opened at 10:00Z closes at 10:15Z -> expires at 10:27Z (not 10:12Z!).
        close_ts, exp_iso, lim = bot.compute_signal_expiry(
            {"mode": "SCALPING", "bar_ts": "2026-12-12T10:00:00Z"}
        )
        self.assertEqual(close_ts, "2026-12-12T10:15:00Z")
        self.assertEqual(exp_iso, "2026-12-12T10:27:00Z")
        self.assertEqual(lim, 12)

    def test_swing_bar_close_expiry_gives_full_90m_after_close(self) -> None:
        close_ts, exp_iso, lim = bot.compute_signal_expiry(
            {"mode": "SWING", "bar_ts": "2026-12-12T13:00:00Z"}
        )
        self.assertEqual(close_ts, "2026-12-12T14:00:00Z")
        self.assertEqual(exp_iso, "2026-12-12T15:30:00Z")
        self.assertEqual(lim, 90)

    def test_forexfactory_mm_dd_yyyy_and_xxe_guard(self) -> None:
        dt = bot._parse_ff_datetime("12-12-2026", "1:30pm")
        self.assertIsNotNone(dt)
        assert dt is not None
        self.assertEqual(dt, datetime(2026, 12, 12, 13, 30, tzinfo=timezone.utc))

        xml_valid = b"""<?xml version="1.0" encoding="UTF-8"?>
        <weeklyevents>
          <event>
            <title>Non-Farm Employment Change</title>
            <country>USD</country>
            <date>12-12-2026</date>
            <time>1:30pm</time>
            <impact>High</impact>
          </event>
          <event>
            <title>Bank Holiday</title>
            <country>USD</country>
            <date>12-13-2026</date>
            <time>All Day</time>
            <impact>High</impact>
          </event>
        </weeklyevents>"""
        ok, events = bot._parse_ff_xml(xml_valid)
        self.assertTrue(ok)
        self.assertEqual(events, [("2026-12-12T13:30:00Z", "Non-Farm Employment Change")])

        xml_unsafe = b"<!DOCTYPE foo [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]><weeklyevents/>"
        ok_unsafe, events_unsafe = bot._parse_ff_xml(xml_unsafe)
        self.assertFalse(ok_unsafe)
        self.assertEqual(events_unsafe, [])

    def test_weekend_gap_blackout_windows(self) -> None:
        sun_open = datetime(2026, 12, 13, 18, 30, tzinfo=bot.NY_TZ)
        sun_late = datetime(2026, 12, 13, 21, 0, tzinfo=bot.NY_TZ)
        mon_asia = datetime(2026, 12, 14, 0, 30, tzinfo=bot.NY_TZ)
        fri_close = datetime(2026, 12, 11, 16, 50, tzinfo=bot.NY_TZ)

        self.assertTrue(bot.weekend_gap_blackout("XAUUSD", sun_open))
        self.assertFalse(bot.weekend_gap_blackout("XAUUSD", sun_late))
        self.assertFalse(bot.weekend_gap_blackout("XAUUSD", mon_asia))
        self.assertTrue(bot.weekend_gap_blackout("XAUUSD", fri_close))
        self.assertFalse(bot.weekend_gap_blackout("BTCUSD", sun_open))

    def test_calc_lot_and_overshoot_guard(self) -> None:
        lot, risk_u, warn, reject = bot.calc_lot(
            10000.0, 0.75, 15.0, bot.INSTRUMENTS["XAUUSD"]["contract"]
        )
        self.assertEqual(lot, 0.05)
        self.assertEqual(risk_u, 75.0)
        self.assertFalse(warn)
        self.assertFalse(reject)

        # Tiny balance where 0.01 lot exceeds max_risk_overshoot (1.5x of $3.75 = $5.625)
        lot2, risk_u2, warn2, reject2 = bot.calc_lot(
            500.0, 0.75, 20.0, bot.INSTRUMENTS["XAUUSD"]["contract"]
        )
        self.assertEqual(lot2, 0.01)
        self.assertEqual(risk_u2, 20.0)
        self.assertTrue(warn2)
        self.assertTrue(reject2)

    def test_basis_group_isolation_for_xauusd_monitoring(self) -> None:
        groups = bot.INSTRUMENTS["XAUUSD"]["source_groups"]
        spot_groups = [g["name"] for g in groups if g.get("basis_group") == "spot_xau"]
        fut_groups = [g["name"] for g in groups if g.get("basis_group") == "comex_gcf"]
        self.assertIn("binance_paxg", spot_groups)
        self.assertIn("twelvedata_xau", spot_groups)
        self.assertNotIn("yahoo_gcf", spot_groups)
        self.assertEqual(fut_groups, ["yahoo_gcf"])

    def test_weighted_exit_parity_manual_and_staged(self) -> None:
        r_man = bot.compute_weighted_exit_r(
            "SELL", 2650.0, 2665.0, 2635.0, 2620.0, 2620.0, False, False, 1.0, 0.0, manual_exit=True
        )
        self.assertTrue(math.isclose(r_man, 2.0, rel_tol=1e-6))

        r_stg = bot.compute_weighted_exit_r(
            "BUY", 2650.0, 2635.0, 2665.0, 2680.0, 2700.0, True, True, 1.0, 0.0, manual_exit=False
        )
        expected = 0.50 * 1.0 + 0.25 * 2.0 + 0.25 * (50.0 / 15.0)
        self.assertTrue(math.isclose(r_stg, expected, rel_tol=1e-4))

    def test_corrupt_calibrated_params_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = os.path.join(tmp, "bad_params.json")
            with open(bad_path, "w", encoding="utf-8") as f:
                f.write("{broken json")
            orig = bot.PARAMS_PATH
            try:
                bot.PARAMS_PATH = bad_path
                loaded = bot.load_calibrated_params()
                self.assertFalse(loaded["XAUUSD:SWING"]["enabled"])
                self.assertEqual(loaded["XAUUSD:SWING"]["reason"], "corrupt_calibrated_params")
            finally:
                bot.PARAMS_PATH = orig

    def test_db_init_and_cooldown_portfolio_caps(self) -> None:
        conn = sqlite3.connect(":memory:")
        bot.db_init(conn)
        conn.execute(
            "INSERT INTO open_trades(opened_ts,instrument,mode,direction,entry,initial_sl,sl,tp1,tp2,tp3,lot,risk_usd,status) "
            "VALUES('2026-12-12T00:00:00Z','BTCUSD','SWING','BUY',90000,88000,88000,92000,94000,96000,0.04,80.0,'OPEN')"
        )
        conn.commit()
        # CRYPTO_BETA bucket cap is 1.00% of $10,000 = $100; 80 + 50 > 100 -> rejected as portfolio.
        ok, reason = bot.cooldown_ok(conn, "ETHUSD", "SWING", "BUY", "2026-12-12T01:00:00Z", 50.0)
        self.assertFalse(ok)
        self.assertEqual(reason, "portfolio")
        conn.close()

    def test_fetch_pair_locked_prefers_deep_history_over_short_feed(self) -> None:
        class FakeDf:
            def __init__(self, n: int) -> None:
                self._n = n

            def __len__(self) -> int:
                return self._n

        orig_fetch = bot._fetch_from_src
        try:
            def fake_fetch(src, instrument, mode, history, min_bars_override=None):
                if src["name"] == "twelvedata_xau":
                    return FakeDf(450), FakeDf(1799)
                if src["name"] == "binance_paxg":
                    return FakeDf(1250), FakeDf(5000)
                return None, None

            bot._fetch_from_src = fake_fetch  # type: ignore[assignment]
            _, df_ent_hist, src_hist = bot.fetch_pair_locked("XAUUSD", "SWING", history=True)
            self.assertEqual(src_hist, "binance_paxg:PAXGUSDT")
            self.assertEqual(len(df_ent_hist), 5000)

            _, df_ent_live, src_live = bot.fetch_pair_locked("XAUUSD", "SWING", history=False)
            self.assertEqual(src_live, "twelvedata_xau:XAU/USD")
            self.assertEqual(len(df_ent_live), 1799)
        finally:
            bot._fetch_from_src = orig_fetch  # type: ignore[assignment]

    def test_min_oos_trades_allows_high_quality_19_trade_setup(self) -> None:
        self.assertLessEqual(bot.GLOBAL["bt_min_oos_trades"], 12)

    def test_zero_volume_score_normalization_and_chunking(self) -> None:
        # 66/90 on zero-volume spot XAU/USD scales fairly to 73/100; full-volume stays 66.
        self.assertEqual(bot.normalize_signal_score(66, False, False), 73)
        self.assertEqual(bot.normalize_signal_score(90, False, False), 100)
        self.assertEqual(bot.normalize_signal_score(66, True, True), 66)
        self.assertEqual(bot.normalize_signal_score(0, False, False), 0)

        chunks = bot._chunk_lines("\n".join(f"line-{i}" for i in range(40)), 50)
        self.assertGreater(len(chunks), 3)
        self.assertTrue(all(len(c) <= 50 for c in chunks))

    def test_export_machine_signals_idempotent_when_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sig_path = os.path.join(tmp, "latest_signals.json")
            conn = sqlite3.connect(":memory:")
            bot.db_init(conn)
            orig = bot.LATEST_SIGNALS_PATH
            try:
                bot.LATEST_SIGNALS_PATH = sig_path
                bot.export_machine_signals(conn)
                self.assertTrue(os.path.exists(sig_path))
                first_mtime = os.path.getmtime(sig_path)
                # Ensure identical payload skips rewriting timestamp-only diffs
                bot.export_machine_signals(conn)
                self.assertEqual(os.path.getmtime(sig_path), first_mtime)
            finally:
                bot.LATEST_SIGNALS_PATH = orig
                conn.close()

    def test_circuit_breaker_deterministic_same_second_tiebreak(self) -> None:
        conn = sqlite3.connect(":memory:")
        bot.db_init(conn)
        ts_same = "2026-12-12T10:00:00Z"
        # Older losing trade, then newer winning trade closed in the exact same second (higher id wins).
        conn.execute(
            "INSERT INTO open_trades(opened_ts,instrument,mode,direction,entry,initial_sl,sl,tp1,tp2,tp3,lot,risk_usd,status,closed_ts,r_result) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts_same, "XAUUSD", "SWING", "BUY", 2650, 2635, 2635, 2665, 2680, 2700, 0.05, 75.0, "CLOSED_SL", ts_same, -1.0),
        )
        conn.execute(
            "INSERT INTO open_trades(opened_ts,instrument,mode,direction,entry,initial_sl,sl,tp1,tp2,tp3,lot,risk_usd,status,closed_ts,r_result) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts_same, "BTCUSD", "SWING", "BUY", 90000, 88000, 88000, 92000, 94000, 96000, 0.04, 75.0, "CLOSED_SL", ts_same, -1.0),
        )
        conn.execute(
            "INSERT INTO open_trades(opened_ts,instrument,mode,direction,entry,initial_sl,sl,tp1,tp2,tp3,lot,risk_usd,status,closed_ts,r_result) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts_same, "ETHUSD", "SWING", "BUY", 3000, 2900, 2900, 3100, 3200, 3300, 0.5, 75.0, "CLOSED_TP2", ts_same, 2.0),
        )
        conn.commit()
        bot.check_circuit_breaker(conn)
        self.assertFalse(bot.hibernation_active(conn))
        conn.close()


if __name__ == "__main__":
    unittest.main()
