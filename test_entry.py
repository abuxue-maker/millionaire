"""エントリー判断（entry.py）のテスト。python -I test_entry.py"""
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
from sample import synth, write_csv  # noqa: E402

COST = 0.003


class TradeTests(unittest.TestCase):
    def test_long_limit(self):
        # 入る値 99.8、損切り 99.3
        self.assertIsNone(E.trade("U", "limit", 99.8, 99.3, H=100.5, L=99.9, C=100.2, cost=COST))     # 届かない
        self.assertAlmostEqual(E.trade("U", "limit", 99.8, 99.3, 100.5, 99.7, 100.2, COST), 0.4 - COST)  # 終値で決済
        self.assertAlmostEqual(E.trade("U", "limit", 99.8, 99.3, 100.5, 99.2, 100.2, COST), -0.5 - COST)  # 損切りが先とみなす

    def test_short_limit_and_market(self):
        self.assertIsNone(E.trade("D", "limit", 100.3, 100.8, H=100.2, L=99.0, C=99.5, cost=COST))
        self.assertAlmostEqual(E.trade("D", "limit", 100.3, 100.8, 100.4, 99.0, 99.5, COST), 0.8 - COST)
        self.assertAlmostEqual(E.trade("D", "limit", 100.3, 100.8, 100.9, 99.0, 99.5, COST), -0.5 - COST)
        self.assertAlmostEqual(E.trade("U", "market", 100.0, 99.4, 100.1, 99.5, 99.8, COST), -0.2 - COST)

    def test_levels(self):
        hi, lo = [100.1, 100.4, 100.9], [99.2, 99.7, 99.95]
        self.assertEqual(E.levels("U", "limit", 100.0, hi, lo), (99.7, 99.2, 100.4, None))
        self.assertEqual(E.levels("U", "market", 100.0, hi, lo), (100.0, 99.2, 100.4, None))
        self.assertEqual(E.levels("D", "limit", 100.0, hi, lo), (100.4, 100.9, 99.7, None))
        self.assertIsNone(E.levels("U", "market", 100.0, hi, [100.1, 100.2, 100.3]))   # 損切りが入る値より上

    def test_side_of(self):
        self.assertEqual(E.side_of(0.53), "U")
        self.assertEqual(E.side_of(0.47), "D")
        self.assertIsNone(E.side_of(0.51))
        self.assertIsNone(E.side_of(None))

    def test_hourly_result(self):
        # 買い・成行: 前日終値ではなく最初の始値で入る
        bars_u = [(0, 100.2, 100.6, 100.1, 100.5)]
        self.assertAlmostEqual(E.hourly_result("U", "market", (100.0, 99.5, 100.5, None), bars_u, COST), 0.3 - COST)
        # 買い・成行: 始値が損切り以下なら None
        self.assertIsNone(E.hourly_result("U", "market", (100.0, 99.5, 100.5, None), [(0, 99.5, 100.0, 99.4, 99.8)], COST))
        self.assertIsNone(E.hourly_result("U", "market", (100.0, 99.5, 100.5, None), [(0, 99.4, 100.0, 99.3, 99.8)], COST))
        # 買い・成行: 始値が利確以上なら None
        self.assertIsNone(E.hourly_result("U", "market", (100.0, 99.5, 100.5, 100.4), [(0, 100.4, 100.6, 100.2, 100.5)], COST))
        self.assertIsNone(E.hourly_result("U", "market", (100.0, 99.5, 100.5, 100.4), [(0, 100.5, 100.6, 100.2, 100.5)], COST))
        # 売り・成行: 最初の始値で入る
        bars_d = [(0, 99.8, 99.9, 99.4, 99.5)]
        self.assertAlmostEqual(E.hourly_result("D", "market", (100.0, 100.5, 99.5, None), bars_d, COST), 0.3 - COST)
        # 売り・成行: 始値が損切り以上なら None
        self.assertIsNone(E.hourly_result("D", "market", (100.0, 100.5, 99.5, None), [(0, 100.5, 100.6, 100.0, 100.2)], COST))
        self.assertIsNone(E.hourly_result("D", "market", (100.0, 100.5, 99.5, None), [(0, 100.6, 100.7, 100.0, 100.2)], COST))
        # 売り・成行: 始値が利確以下なら None
        self.assertIsNone(E.hourly_result("D", "market", (100.0, 100.5, 99.5, 99.6), [(0, 99.6, 99.8, 99.4, 99.5)], COST))
        self.assertIsNone(E.hourly_result("D", "market", (100.0, 100.5, 99.5, 99.6), [(0, 99.5, 99.8, 99.4, 99.5)], COST))
        # 指値: 今までどおり lv の入る値で計算する
        bars_lim = [(0, 100.0, 100.1, 99.6, 99.9), (1, 99.9, 100.3, 99.8, 100.2)]
        self.assertAlmostEqual(E.hourly_result("U", "limit", (99.7, 99.2, 100.4, None), bars_lim, COST), 0.5 - COST)


class GradeTests(unittest.TestCase):
    def test_grade_rules(self):
        self.assertEqual(E.grade({"n": 50, "avg": 9, "z": 5}), "short")
        self.assertEqual(E.grade({"n": 500, "avg": -1, "z": -1}), "negative")
        self.assertEqual(E.grade({"n": 500, "avg": 1, "z": 1.0}), "positive")
        self.assertEqual(E.grade({"n": 500, "avg": 4, "z": 2.0}), "trend")                 # 比べる相手がない
        self.assertEqual(E.grade({"n": 500, "avg": 4, "z": 2.0, "z_diff": 0.5}), "trend")  # 毎日入るのと差がない
        self.assertEqual(E.grade({"n": 500, "avg": 4, "z": 2.0, "z_diff": 2.0}), "verified")


def walk(n, seed, edge=0.0):
    """乱数の相場と、日ごとの予想。edge>0 なら、上の確率55%の日に、翌日が edge 円だけ上がりやすい。"""
    rnd = random.Random(seed)
    c, h, l, probs, rows = [100.0], [None], [None], {}, []
    for i in range(n):
        p = rnd.choice((0.45, 0.5, 0.55))
        probs[i] = p
        d = rnd.gauss(0, 0.5) + (edge if p == 0.55 else 0.0)
        nc = c[-1] + d
        c.append(nc)
        h.append(max(c[-2], nc) + abs(rnd.gauss(0, 0.2)))
        l.append(min(c[-2], nc) - abs(rnd.gauss(0, 0.2)))
        cc = c[-2]
        rows.append({"i": i, "hi": [cc + 0.1, cc + 0.4, cc + 1.0], "lo": [cc - 1.0, cc - 0.4, cc - 0.1]})
    return c, h, l, probs, rows


class BacktestTests(unittest.TestCase):
    def test_random_signals_are_not_verified(self):
        verified = 0
        for seed in range(8):
            c, h, l, probs, rows = walk(3000, seed)
            bt = E.backtest(c, h, l, probs, rows, COST)
            for k in bt["rules"]:
                for sd in ("U", "D"):
                    verified += E.grade(bt["rules"][k][sd]) == "verified"
        self.assertLessEqual(verified, 4)

    def test_planted_timing_edge_is_verified(self):
        c, h, l, probs, rows = walk(3000, 1, edge=0.15)
        bt = E.backtest(c, h, l, probs, rows, COST)
        self.assertEqual(E.grade(bt["rules"]["market_close"]["U"]), "verified")
        self.assertGreater(bt["rules"]["market_close"]["U"]["avg"], bt["rules"]["market_close"]["U"]["avg_rest"])

    def test_trend_without_timing_is_not_verified(self):
        """毎日上がりやすいだけ（合図と無関係）なら、プラスでも「流れの恩恵」にとどまる。"""
        rnd = random.Random(5)
        c, h, l, probs, rows = [100.0], [None], [None], {}, []
        for i in range(4000):
            probs[i] = 0.55 if rnd.random() < 0.7 else 0.5
            nc = c[-1] + rnd.gauss(0.08, 0.5)
            c.append(nc)
            h.append(max(c[-2], nc) + 0.1)
            l.append(min(c[-2], nc) - 0.1)
            cc = c[-2]
            rows.append({"i": i, "hi": [cc + 0.1, cc + 0.4, cc + 1.5], "lo": [cc - 1.5, cc - 0.4, cc - 0.1]})
        bt = E.backtest(c, h, l, probs, rows, COST)
        self.assertGreater(bt["rules"]["market_close"]["U"]["avg"], 0)
        self.assertIn(E.grade(bt["rules"]["market_close"]["U"]), ("trend", "positive"))

    def test_counts_are_consistent(self):
        c, h, l, probs, rows = walk(1000, 2)
        bt = E.backtest(c, h, l, probs, rows, COST)
        for sd in ("U", "D"):
            for k, r in bt["rules"].items():
                self.assertEqual(r[sd]["n"] + r[sd]["n_rest"], r["every"][sd]["n"])
                self.assertLessEqual(r[sd]["n"], r[sd]["n_sig"])


class DecideTests(unittest.TestCase):
    def bt(self, avg=5.0, z=2.5, z_diff=2.5, side="U"):
        st = {"n": 500, "n_sig": 500, "win": 0.55, "avg": avg, "z": z, "z_diff": z_diff, "avg_rest": 0.5}
        empty = {"n": 0, "n_sig": 0}
        return {"rules": {E.rule_key(m, tp): {side: dict(st), ("D" if side == "U" else "U"): empty} for m, tp in E.RULES}}

    def test_even_odds_is_wait(self):
        code, *_ = E.decide(None, 0.505, 0, self.bt(), 0, False, 0, None)
        self.assertEqual(code, "wait")

    def test_verified_is_go_and_blockers_stop_it(self):
        self.assertEqual(E.decide("U", 0.56, 1, self.bt(), 0, False, 0, None)[0], "go")
        self.assertEqual(E.decide("U", 0.56, 1, self.bt(), 3, True, 0, None)[0], "wait")        # 介入リスク
        self.assertEqual(E.decide("D", 0.44, 1, self.bt(side="D"), 3, True, 0, None)[0], "go")   # 売りは止めない
        late = {"elapsed": 0.9, "price": 100, "high": 100, "low": 100}
        self.assertEqual(E.decide("U", 0.56, 1, self.bt(), 0, False, 0, late)[0], "wait")       # 残り時間が少ない

    def test_trend_is_small_and_negative_is_wait(self):
        self.assertEqual(E.decide("U", 0.56, 1, self.bt(z_diff=0.3), 0, False, 0, None)[0], "small")
        self.assertEqual(E.decide("U", 0.56, 1, self.bt(avg=-2, z=-1), 0, False, 0, None)[0], "wait")
        self.assertEqual(E.decide("U", 0.56, 1, self.bt(avg=1, z=0.5), 0, False, 0, None)[0], "wait")
        self.assertEqual(E.decide("U", 0.56, 2, self.bt(avg=1, z=0.5), 0, False, 0, None)[0], "small")

    def test_live_position(self):
        plan = {"entry": 99.8, "stop": 99.3}
        lv = lambda p, hi, lo: {"price": p, "high": hi, "low": lo}  # noqa: E731
        self.assertEqual(E.live_position("U", "limit", plan, lv(100.1, 100.3, 99.9))["code"], "wait")
        self.assertEqual(E.live_position("U", "limit", plan, lv(99.75, 100.3, 99.7))["code"], "inside")
        self.assertEqual(E.live_position("U", "limit", plan, lv(100.0, 100.3, 99.7))["code"], "filled")
        self.assertEqual(E.live_position("U", "limit", plan, lv(99.5, 100.3, 99.2))["code"], "broken")
        self.assertEqual(E.live_position("D", "limit", {"entry": 100.3, "stop": 100.8}, lv(100.0, 100.9, 99.9))["code"], "broken")

    def test_decide_base_vs_live_and_check_tags(self):
        late = {"elapsed": 0.9, "price": 100, "high": 100, "low": 100}
        c_live, _, _, _, ch_live, _ = E.decide("U", 0.56, 1, self.bt(), 0, False, 0, late)
        c_base, _, _, _, ch_base, _ = E.decide("U", 0.56, 1, self.bt(), 0, False, 0, None)
        self.assertEqual((c_live, c_base), ("wait", "go"))
        self.assertEqual([c[2] for c in ch_live if len(c) == 3], ["time", "event"])
        self.assertEqual([c[2] for c in ch_base if len(c) == 3], ["event"])
        en = {"available": True, "side": "U", "checks": list(ch_live)}
        tm = {"available": True, "advice": {"text": "x", "best": 10}, "now_danger": True, "now_h": 22, "now_ratio": 2.9}
        E.add_timing(en, tm, live=late)
        self.assertEqual([c[2] for c in en["checks"] if len(c) == 3], ["time", "hour", "event"])


class WhyTests(unittest.TestCase):
    def bt(self, u=None, d=None, days=1766):
        empty = {"n": 0, "n_sig": 0}
        su = dict(u) if u is not None else dict(empty)
        sd = dict(d) if d is not None else dict(empty)
        return {
            "days": days,
            "rules": {E.rule_key(m, tp): {"U": dict(su), "D": dict(sd)} for m, tp in E.RULES},
        }

    def test_usdjpy_like_positive_and_strength(self):
        st = {"n": 1273, "n_sig": 1273, "win": 0.52, "avg": 3.4, "z": 1.47, "z_diff": 0.37, "avg_rest": 1.0}
        bt = self.bt(u=st, days=1766)
        w1 = E.why(0.568, 1, bt)
        self.assertEqual(w1["days"], 1766)
        self.assertEqual(w1["sig"], {"U": 1273, "D": 0})
        self.assertFalse(w1["rare"])
        self.assertEqual(w1["side"], "U")
        self.assertTrue(w1["has_signal"])
        self.assertFalse(w1["perf_ok"])
        self.assertFalse(w1["strong"])
        self.assertEqual([c["key"] for c in w1["conds"]], ["p", "n", "avg", "z", "zd"])
        self.assertEqual([c["ok"] for c in w1["conds"]], [True, True, True, False, False])
        self.assertEqual(w1["conds"][0]["now"], "56.8%")
        self.assertEqual(w1["conds"][0]["need"], "52%以上")
        self.assertEqual(w1["conds"][1]["now"], "1,273回")
        self.assertEqual(w1["conds"][2]["now"], "+3.4pip")
        self.assertEqual(w1["conds"][3]["now"], "1.47")
        self.assertEqual(w1["conds"][4]["now"], "0.37")
        self.assertEqual(len(w1["lack"]), 2)
        self.assertIn("1.47", w1["lack"][0])
        self.assertIn("0.37", w1["lack"][1])

        w2 = E.why(0.568, 2, bt)
        self.assertTrue(w2["perf_ok"])
        self.assertTrue(w2["strong"])
        self.assertEqual(len(w2["lack"]), 2)

    def test_even_odds_zero_signals_rare(self):
        bt = self.bt(days=1766)
        w = E.why(0.5168, 0, bt)
        self.assertFalse(w["has_signal"])
        self.assertEqual(w["side"], "U")
        self.assertTrue(w["rare"])
        self.assertFalse(w["perf_ok"])
        self.assertEqual([c["ok"] for c in w["conds"]], [False, False, None, None, None])
        self.assertEqual([c["now"] for c in w["conds"][2:]], ["—", "—", "—"])
        self.assertEqual(len(w["lack"]), 2)
        self.assertIn("あと0.3ポイント", w["lack"][0])
        self.assertIn("51.7%", w["lack"][0])
        self.assertIn("検証の回数が足りない", w["lack"][1])
        self.assertIn("0回", w["lack"][1])

    def test_short_side_and_boundary_rounding(self):
        bt = self.bt(days=1000)
        wd = E.why(0.4850, 0, bt)
        self.assertEqual(wd["side"], "D")
        self.assertFalse(wd["has_signal"])
        self.assertEqual(wd["conds"][0]["label"], "下の確率")
        self.assertEqual(wd["conds"][0]["now"], "51.5%")
        self.assertIn("売りの合図まで", wd["lack"][0])
        self.assertIn("あと0.5ポイント", wd["lack"][0])

        w97 = E.why(0.5197, 0, bt)
        self.assertFalse(w97["has_signal"])
        self.assertEqual(w97["conds"][0]["now"], "51.97%")
        self.assertIn("あと0.1ポイント", w97["lack"][0])

        w99 = E.why(0.51999, 0, bt)
        self.assertFalse(w99["has_signal"])
        self.assertEqual(w99["conds"][0]["now"], "52%未満")

        w52 = E.why(0.52, 0, bt)
        self.assertTrue(w52["has_signal"])
        self.assertEqual(w52["side"], "U")
        self.assertEqual(w52["conds"][0]["now"], "52.0%")
        self.assertTrue(w52["conds"][0]["ok"])

    def test_negative_trend_verified_and_none(self):
        neg = E.why(0.56, 1, self.bt(u={"n": 300, "n_sig": 300, "win": 0.45, "avg": -1.2, "z": -0.8, "z_diff": -0.5}))
        self.assertFalse(neg["perf_ok"])
        self.assertEqual([c["ok"] for c in neg["conds"]], [True, True, False, False, False])
        self.assertEqual(neg["conds"][2]["now"], "-1.2pip")
        self.assertEqual(len(neg["lack"]), 3)
        self.assertIn("プラスでない", neg["lack"][0])

        trd = E.why(0.56, 1, self.bt(u={"n": 300, "n_sig": 300, "win": 0.55, "avg": 3.0, "z": 2.1, "z_diff": 0.5}))
        self.assertTrue(trd["perf_ok"])
        self.assertEqual([c["ok"] for c in trd["conds"]], [True, True, True, True, False])
        self.assertEqual(len(trd["lack"]), 1)

        trd_no_zd = E.why(0.56, 1, self.bt(u={"n": 300, "n_sig": 300, "win": 0.55, "avg": 3.0, "z": 2.1}))
        self.assertTrue(trd_no_zd["perf_ok"])
        self.assertEqual(trd_no_zd["conds"][4]["now"], "—")
        self.assertIsNone(trd_no_zd["conds"][4]["ok"])
        self.assertEqual(trd_no_zd["lack"], [])

        ver = E.why(0.56, 1, self.bt(u={"n": 300, "n_sig": 300, "win": 0.58, "avg": 4.5, "z": 2.3, "z_diff": 1.9}))
        self.assertTrue(ver["perf_ok"])
        self.assertEqual([c["ok"] for c in ver["conds"]], [True, True, True, True, True])
        self.assertEqual(ver["lack"], [])

        self.assertIsNone(E.why(None, 0, self.bt()))

    def test_perf_ok_matches_decide(self):
        cases = [
            {"n": 50, "n_sig": 50, "win": 0.6, "avg": 5.0, "z": 3.0, "z_diff": 3.0},
            {"n": 300, "n_sig": 300, "win": 0.45, "avg": -1.5, "z": -1.2, "z_diff": -0.5},
            {"n": 300, "n_sig": 300, "win": 0.52, "avg": 1.2, "z": 1.1, "z_diff": 0.4},
            {"n": 300, "n_sig": 300, "win": 0.55, "avg": 3.5, "z": 2.2, "z_diff": 0.5},
            {"n": 300, "n_sig": 300, "win": 0.55, "avg": 3.5, "z": 2.2},
            {"n": 300, "n_sig": 300, "win": 0.57, "avg": 4.2, "z": 2.5, "z_diff": 2.0},
        ]
        for st in cases:
            bt = self.bt(u=st, d=st)
            for p in (0.51, 0.56, 0.44):
                side = E.side_of(p)
                for strength in (0, 1, 2):
                    code, *_ = E.decide(side, p, strength, bt, 0, False, 0, None)
                    w = E.why(p, strength, bt)
                    self.assertEqual(w["perf_ok"], code != "wait", (st, p, strength, code))


class LogTests(unittest.TestCase):
    def test_resolve_and_record(self):
        dates = ["2026-01-05", "2026-01-06", "2026-01-07"]
        closes, highs, lows = [100.0, 100.4, 100.0], [None, 100.6, 100.5], [None, 99.6, 99.0]
        log = [{"date": "2026-01-05", "en": {"s": "U", "m": "limit", "e": 99.8, "x": 99.3, "d": "go"}},
               {"date": "2026-01-06", "en": {"s": "U", "m": "limit", "e": 98.95, "x": 98.5, "d": "wait"}},
               {"date": "2026-01-07", "en": {"s": "D", "m": "market", "e": 100.0, "x": 100.6, "d": "small"}}]
        E.resolve_log(log, dates, closes, highs, lows, COST)
        self.assertEqual(log[0]["enr"], {"f": True, "p": 59.7})       # 99.8で買い、100.4で決済
        self.assertEqual(log[1]["enr"], {"f": False, "p": None})      # 安値99.0は、指値98.95に届かない
        self.assertIsNone(log[2].get("enr"))                          # 翌日がまだない
        rec = E.record(log)
        self.assertEqual(rec["by"]["go"], {"label": "エントリー候補", "days": 1, "filled": 1, "win": 1, "total": 59.7})
        self.assertEqual(len(rec["recent"]), 2)

    def test_resolve_log_with_hourly(self):
        dates = ["2026-01-05", "2026-01-06"]
        closes, highs, lows = [100.0, 100.6], [None, 100.7], [None, 100.1]
        log = [{"date": "2026-01-05", "en": {"s": "U", "m": "market", "e": 100.0, "x": 99.3, "d": "go"}}]
        hourly = {"2026-01-06": [(0, 100.2, 100.7, 100.1, 100.6)]}
        E.resolve_log(log, dates, closes, highs, lows, COST, hourly=hourly)
        self.assertEqual(log[0]["enr"], {"f": True, "p": 39.7})       # 始値100.2で買い、100.6で決済

    def test_resolve_log_rechecks_recent_keeps_old_and_none_hl(self):
        import bigmove as B
        n = B.RECHECK_DAYS + 5
        dates = [f"2026-05-{i + 1:02d}" for i in range(n)]
        c1, h1, l1 = [100.0] * n, [100.5] * n, [99.6] * n
        en_old = {"s": "U", "m": "limit", "e": 99.8, "x": 99.3, "d": "go"}
        en_rec = {"s": "U", "m": "limit", "e": 99.8, "x": 99.3, "d": "go"}
        log = [
            {"date": dates[0], "en": dict(en_old)},
            {"date": dates[n - 2], "en": dict(en_rec)},
        ]
        # 1) 仮の終値で答え合わせ
        E.resolve_log(log, dates, c1, h1, l1, COST)
        self.assertEqual(log[0]["enr"], {"f": True, "p": 19.7})
        self.assertEqual(log[1]["enr"], {"f": True, "p": 19.7})
        # 2) 確定した終値で呼び直す: 直近は直り、古い記録と en は変わらない
        c2 = list(c1)
        c2[1] = 100.4
        c2[n - 1] = 100.4
        E.resolve_log(log, dates, c2, h1, l1, COST)
        self.assertEqual(log[0]["enr"], {"f": True, "p": 19.7})
        self.assertEqual(log[1]["enr"], {"f": True, "p": 59.7})
        self.assertEqual(log[0]["en"], en_old)
        self.assertEqual(log[1]["en"], en_rec)
        # 3) 高値・安値が None で呼び直しても、前の enr は消えない
        h2, l2 = list(h1), list(l1)
        h2[n - 1] = None
        l2[n - 1] = None
        E.resolve_log(log, dates, c2, h2, l2, COST)
        self.assertEqual(log[1]["enr"], {"f": True, "p": 59.7})


class IntegrationTests(unittest.TestCase):
    def test_analyze_writes_entry(self):
        with tempfile.TemporaryDirectory() as d:
            csv_path = os.path.join(d, "usdjpy.csv")
            write_csv(csv_path, synth(3200, 4), with_hl=True)
            out, blog = os.path.join(d, "data.json"), os.path.join(d, "bigmoves.json")
            args = [sys.executable, "-I", os.path.join(HERE, "analyze.py"), "--data", csv_path,
                    "--source", os.path.join(d, "s.txt"), "--pred", os.path.join(d, "p.json"), "--out", out,
                    "--stmt", os.path.join(d, "st.json"), "--big-log", blog, "--live", os.path.join(d, "l.json")]
            r = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out, encoding="utf-8") as f:
                en = json.load(f)["big"]["entry"]
            self.assertTrue(en["available"], en)
            self.assertIn(en["code"], ("go", "small", "wait"))
            self.assertIn("record", en)
            self.assertIn("why", en)
            self.assertIsNotNone(en["why"])
            self.assertEqual(len(en["why"]["conds"]), 5)
            self.assertEqual(en["pair"], "usdjpy")
            for k in en["backtest"]["rules"]:
                self.assertIn("every", en["backtest"]["rules"][k])
            with open(blog, encoding="utf-8") as f:
                rows = json.load(f)
            if en["plan"]:
                self.assertEqual(rows[-1]["en"]["e"], en["plan"]["entry"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
