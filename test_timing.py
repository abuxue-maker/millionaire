"""時間帯の分析（timing.py）と、1時間足の保存（fetch.py）のテスト。python -I test_timing.py"""
import datetime as dt
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import entry as E  # noqa: E402
import fetch  # noqa: E402
import timing as TM  # noqa: E402
from sample import synth, write_csv  # noqa: E402


def synth_bars(days=400, seed=1, drift_h=None, drift=0.0, vol_h=(22,)):
    """平日だけの1時間足の乱数。drift_h 時台（日本時間）に drift 円の上昇を、vol_h 時台に3倍の値幅を仕込む。"""
    rnd = random.Random(seed)
    p, out = 150.0, []
    t = int(dt.datetime(2024, 1, 1, tzinfo=dt.timezone.utc).timestamp())
    end = t + days * 86400 * 7 // 5
    while t < end:
        d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
        if d.weekday() < 5:
            h = (d.hour + 9) % 24
            s = 0.08 * (3 if h in vol_h else 1)
            r = rnd.gauss(drift if h == drift_h else 0.0, s)
            o, c = p, p + r
            out.append((t, o, max(o, c) + abs(rnd.gauss(0, s / 2)), min(o, c) - abs(rnd.gauss(0, s / 2)), c))
            p = c
        t += 3600
    return out


class TimingTests(unittest.TestCase):
    def test_jst_hour(self):
        t = int(dt.datetime(2026, 1, 5, 0, 0, tzinfo=dt.timezone.utc).timestamp())
        self.assertEqual(TM.jst_hour(t), 9)
        self.assertEqual(TM.jst_hour(t + 15 * 3600), 0)

    def test_start_hour_follows_season(self):
        bars = synth_bars(days=200)
        win = TM.analyze_timing(bars, None, None, now=dt.datetime(2026, 12, 21, 12, tzinfo=dt.timezone.utc))
        summ = TM.analyze_timing(bars, None, None, now=dt.datetime(2026, 7, 21, 12, tzinfo=dt.timezone.utc))
        self.assertEqual((win["start_now"], summ["start_now"]), (9, 8))
        self.assertEqual(win["now_h"], 21)

    def test_short_history_is_not_analyzed(self):
        r = TM.analyze_timing(synth_bars(days=60), "U", "market")
        self.assertFalse(r["available"])
        self.assertIn("日分", r["reason"])

    def test_planted_drift_and_volatility_are_found(self):
        r = TM.analyze_timing(synth_bars(drift_h=10, drift=0.03), "D", "market")
        self.assertTrue(r["available"])
        prof = {p["h"]: p for p in r["profile"]}
        self.assertEqual(prof[10]["edge"], "edge")
        self.assertEqual(prof[10]["lean"], "U")
        self.assertEqual(r["advice"]["danger"][0], 22)
        self.assertAlmostEqual(prof[22]["ratio"], 2.8, delta=0.4)
        self.assertIn("10時台は上がりやすい", r["advice"]["text"])     # 売りたい日には、逆向きの癖を知らせる

    def test_random_bars_rarely_flagged(self):
        flagged = 0
        for seed in range(5):
            r = TM.analyze_timing(synth_bars(seed=seed), "U", "market")
            flagged += sum(p["edge"] == "edge" for p in r["profile"])
            flagged += sum(x.get("edge") == "edge" for sd in ("U", "D") for x in r["entry"][sd])
        self.assertLessEqual(flagged, 3)

    def test_extreme_hours_by_hand(self):
        base = int(dt.datetime(2026, 1, 5, 0, 0, tzinfo=dt.timezone.utc).timestamp())   # ロンドン0時＝日本9時
        bars = []
        for k in range(14):
            lo = 99.0 if k == 13 else 100.0 - 0.01 * k        # 22時台（日本）に安値
            hi = 101.0 if k == 2 else 100.5                    # 11時台に高値
            bars.append((base + k * 3600, 100.0, hi, lo, 100.0))
        ex = TM.extreme_hours(TM.group_days(bars))
        self.assertEqual(ex["n"], 1)
        self.assertEqual(ex["low"][22], 1.0)
        self.assertEqual(ex["high"][11], 1.0)

    def test_entry_hours_hold_to_close(self):
        base = int(dt.datetime(2026, 1, 5, 0, 0, tzinfo=dt.timezone.utc).timestamp())
        bars = [(base + k * 3600, 100.0 + 0.1 * k, 101.0, 99.0, 100.0 + 0.1 * (k + 1)) for k in range(14)]
        ent = TM.entry_hours(TM.group_days(bars), "2099-01-01", 0.0)
        u = {r["h"]: r for r in ent["U"]}
        self.assertAlmostEqual(u[9]["avg"], 140.0)              # 100.0で買い、101.4で決済
        self.assertAlmostEqual(u[21]["avg"], 20.0)              # 12本目（日本21時）の始値101.2
        self.assertEqual(u[22]["n"], 0)                         # 最後のバーは使わない
        self.assertEqual(ent["start_hours"], [9])

    def test_add_timing_inserts_before_indicator_line(self):
        en = {"available": True, "side": "U", "checks": [["ok", "a"], ["info", "指標：…"]]}
        tm = {"available": True, "advice": {"text": "x", "best": 10}, "now_danger": True, "now_h": 22, "now_ratio": 2.9}
        E.add_timing(en, tm, live={"elapsed": 0.5})
        self.assertEqual([c[0] for c in en["checks"]], ["ok", "ok", "warn", "info"])
        self.assertTrue(en["checks"][-1][1].startswith("指標"))


class FetchBarsTests(unittest.TestCase):
    def chart(self, bars):
        return {"timestamp": [b[0] for b in bars],
                "indicators": {"quote": [{"open": [b[1] for b in bars], "high": [b[2] for b in bars],
                                          "low": [b[3] for b in bars], "close": [b[4] for b in bars]}]}}

    def test_hourly_bars_filters(self):
        mon = int(dt.datetime(2024, 7, 8, 10, 0, tzinfo=dt.timezone.utc).timestamp())
        sat = int(dt.datetime(2024, 7, 13, 10, 0, tzinfo=dt.timezone.utc).timestamp())
        bars = [(mon, 160.0, 160.2, 159.9, 160.1),
                (mon + 3600, 160.1, 160.0, 159.9, 160.0),        # 高値が始値より下（壊れた値）
                (mon + 7200, None, 160.2, 159.9, 160.1),
                (sat, 160.0, 160.2, 159.9, 160.1),               # 週末
                (mon + 10800, 160.0, 160.2, 159.9, 160.1)]       # 進行中
        out = fetch.hourly_bars(self.chart(bars), now_ts=mon + 10800 + 1800, max_range=15.0)
        self.assertEqual(out, [[mon, 160.0, 160.2, 159.9, 160.1]])

    def test_merge_and_save(self):
        old = [[100, 1.0, 1.0, 1.0, 1.0], [200, 2.0, 2.0, 2.0, 2.0]]
        new = [[200, 3.0, 3.0, 3.0, 3.0], [300, 4.0, 4.0, 4.0, 4.0]]
        got = fetch.merge_bars(old, new)
        self.assertEqual([b[0] for b in got], [100, 200, 300])
        self.assertEqual(got[1][1], 3.0)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "b.json")
            fetch.save_bars(path, got)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f), got)
            self.assertEqual(TM.load_bars(path)[0], (100, 1.0, 1.0, 1.0, 1.0))
        self.assertEqual(TM.load_bars("/nonexistent/x.json"), [])


class IntegrationTests(unittest.TestCase):
    def test_analyze_writes_timing(self):
        with tempfile.TemporaryDirectory() as d:
            csv_path = os.path.join(d, "usdjpy.csv")
            write_csv(csv_path, synth(3200, 4), with_hl=True)
            fetch.save_bars(os.path.join(d, "bars1h_usdjpy.json"), [list(b) for b in synth_bars(days=200)])
            out = os.path.join(d, "data.json")
            args = [sys.executable, "-I", os.path.join(HERE, "analyze.py"), "--data", csv_path,
                    "--source", os.path.join(d, "s.txt"), "--pred", os.path.join(d, "p.json"), "--out", out,
                    "--stmt", os.path.join(d, "st.json"), "--big-log", os.path.join(d, "b.json"),
                    "--live", os.path.join(d, "l.json")]
            r = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out, encoding="utf-8") as f:
                big = json.load(f)["big"]
            self.assertTrue(big["timing"]["available"], big["timing"])
            self.assertEqual(len(big["timing"]["profile"]), 24)
            self.assertTrue(any(c[1].startswith("時間帯") for c in big["entry"]["checks"]) or big["entry"]["side"] is None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
