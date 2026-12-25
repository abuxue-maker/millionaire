"""現在値を使う予測（realtime.py）と連携箇所のテスト。python3 -I test_realtime.py"""
import copy
import datetime as dt
import json
import math
import os
import random
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import analyze as A  # noqa: E402
import bigmove as BM  # noqa: E402
import entry as E  # noqa: E402
import learn as LN  # noqa: E402
import realtime as RT  # noqa: E402
import timing as TM  # noqa: E402


def synth_market(n_daily=1100, n_bar_days=320, seed=42):
    """乱数の種を固定した疑似データ（日足と、末尾 n_bar_days 日分の1時間足）。"""
    rnd = random.Random(seed)
    tz = TM._london()
    day = dt.date(2020, 1, 6)
    price = 140.0
    sig2 = 0.36
    r_prev = 0.0
    dates, closes, highs, lows, bars = [], [], [], [], []
    bar_start = n_daily - n_bar_days
    while len(dates) < n_daily:
        if day.weekday() < 5:
            idx = len(dates)
            sig2 = 0.01 + 0.08 * (r_prev ** 2) + 0.88 * sig2
            sd = max(0.2, min(1.5, math.sqrt(sig2)))
            if idx < bar_start:
                r = rnd.gauss(0.0, sd)
                nc = max(80.0, price + r)
                hi = max(price, nc) + abs(rnd.gauss(0.0, sd * 0.3))
                lo = min(price, nc) - abs(rnd.gauss(0.0, sd * 0.3))
            else:
                step_sd = sd / math.sqrt(24.0)
                p = price
                day_bars = []
                for h in range(24):
                    t = int(dt.datetime(day.year, day.month, day.day, h, 0, tzinfo=tz).timestamp())
                    o = p
                    c = max(80.0, o + rnd.gauss(0.0, step_sd))
                    bh = max(o, c) + abs(rnd.gauss(0.0, step_sd * 0.4))
                    bl = min(o, c) - abs(rnd.gauss(0.0, step_sd * 0.4))
                    bar = (t, round(o, 4), round(bh, 4), round(bl, 4), round(c, 4))
                    day_bars.append(bar)
                    p = c
                bars.extend(day_bars)
                nc = day_bars[-1][4]
                hi = max(b[2] for b in day_bars)
                lo = min(b[3] for b in day_bars)
            dates.append(day.isoformat())
            closes.append(round(nc, 4))
            highs.append(round(hi, 4))
            lows.append(round(lo, 4))
            r_prev = nc - price
            price = nc
        day += dt.timedelta(days=1)
    return dates, closes, highs, lows, bars


def make_live(last_date, c0, diff=0.5, elapsed=0.5):
    """live_usable を必ず通る、テスト用の現在値データ。"""
    next_day = (dt.date.fromisoformat(last_date) + dt.timedelta(days=1)).isoformat()
    now_str = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    price = round(c0 + diff, 3)
    return {"ok": True, "date": next_day, "time": now_str,
            "price": price, "high": round(max(c0, price) + 0.15, 3),
            "low": round(min(c0, price) - 0.15, 3), "elapsed": elapsed}


class RealtimeCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dates, cls.closes, cls.highs, cls.lows, cls.bars = synth_market(1100, 320, seed=42)
        r, _ = LN.range_series(cls.closes, cls.highs, cls.lows)
        cls.r = r
        cls.scale = LN.har_scale(r, None)
        cls.rows = RT.collect(cls.dates, cls.closes, cls.highs, cls.lows, cls.bars, cls.scale)
        cls.rows_r = RT.collect(cls.dates, cls.closes, cls.highs, cls.lows, cls.bars, cls.scale, r=r)
        cls.tab = RT.fit(cls.rows)
        cls.tab_adj = RT.fit_adj(cls.rows_r)

    def test_collect_count_and_fit(self):
        self.assertGreaterEqual(len(self.rows), 300)
        self.assertIsNotNone(self.tab)
        self.assertIn(self.tab["k"], RT.K_GRID)
        self.assertIn(0, self.tab["hours"])
        self.assertIn(12, self.tab["hours"])
        self.assertIn(22, self.tab["hours"])

    def test_prob_up_properties(self):
        c0, s = 150.0, 1.0
        # 価格=前日終値・経過0なら p_stat と同じ
        for p_stat in (0.42, 0.50, 0.58):
            self.assertAlmostEqual(RT.prob_up(p_stat, c0, c0, s, 0.0, self.tab), p_stat, places=6)
        # 価格が高いほど上がる
        ps = [RT.prob_up(0.5, c0 + d, c0, s, 12.0, self.tab) for d in (-0.8, -0.3, 0.0, 0.3, 0.8)]
        for a, b in zip(ps, ps[1:]):
            self.assertLess(a, b)
        # 残り時間が少ないほど強くなる（上なら高く、下なら低く）
        self.assertGreater(RT.prob_up(0.5, c0 + 0.4, c0, s, 20.0, self.tab),
                           RT.prob_up(0.5, c0 + 0.4, c0, s, 4.0, self.tab))
        self.assertLess(RT.prob_up(0.5, c0 - 0.4, c0, s, 20.0, self.tab),
                        RT.prob_up(0.5, c0 - 0.4, c0, s, 4.0, self.tab))
        # 0.01〜0.99 に収まる
        p_hi = RT.prob_up(0.95, c0 + 50.0, c0, s, 22.0, self.tab)
        p_lo = RT.prob_up(0.05, c0 - 50.0, c0, s, 22.0, self.tab)
        self.assertGreaterEqual(p_lo, 0.01)
        self.assertLessEqual(p_hi, 0.99)
        # sg*s*k が 0 以下なら p_stat
        self.assertEqual(RT.prob_up(0.57, c0 + 1.0, c0, 0.0, 12.0, self.tab), 0.57)

    def test_ranges_properties(self):
        price, ob_h, ob_l, s = 150.0, 152.5, 147.5, 1.0
        rg = RT.ranges(price, ob_h, ob_l, s, 12.0, self.tab)
        self.assertIsNotNone(rg)
        # ここまでの高値より下・安値より上にならない
        for v in rg["d1"]["hi"]:
            self.assertGreaterEqual(v, ob_h)
        for v in rg["d1"]["lo"]:
            self.assertLessEqual(v, ob_l)
        # 遅い時刻ほど幅が狭い
        early = RT.ranges(price, price, price, s, 2.0, self.tab)["d1"]
        late = RT.ranges(price, price, price, s, 20.0, self.tab)["d1"]
        w_early = early["hi"][2] - early["lo"][0]
        w_late = late["hi"][2] - late["lo"][0]
        self.assertLess(w_late, w_early)
        # 翌日もある
        self.assertIsNotNone(rg["d2"])
        self.assertEqual(len(rg["d2"]["hi"]), 3)
        self.assertEqual(len(rg["d2"]["lo"]), 3)

    def test_params_interpolation(self):
        tab = {"hours": {
            2: {"sg": 1.0, "u": [0.1, 0.4, 0.8], "d": [-0.8, -0.4, -0.1], "u2": [0.2, 0.6, 1.2], "d2": [-1.2, -0.6, -0.2]},
            6: {"sg": 0.6, "u": [0.0, 0.2, 0.4], "d": [-0.4, -0.2, 0.0], "u2": [0.1, 0.4, 0.8], "d2": [-0.8, -0.4, -0.1]},
        }, "k": 0.9}
        # 中点 x=4 は平均
        mid = RT.params(tab, 4.0)
        self.assertAlmostEqual(mid["sg"], 0.8)
        self.assertAlmostEqual(mid["u"][1], 0.3)
        self.assertAlmostEqual(mid["d"][0], -0.6)
        self.assertAlmostEqual(mid["u2"][2], 1.0)
        # 端より外は端の値
        self.assertEqual(RT.params(tab, 0.0)["sg"], 1.0)
        self.assertEqual(RT.params(tab, 23.5)["sg"], 0.6)
        # ちょうど表にある時刻
        self.assertEqual(RT.params(tab, 2.0)["sg"], 1.0)

    def test_collect_no_lookahead(self):
        tz = TM._london()
        # ロンドン時間 12時以降のバーを大きく書き換える
        bars_alt = []
        for t, o, h, l, c in self.bars:
            if dt.datetime.fromtimestamp(t, tz).hour >= 12:
                bars_alt.append((t, o + 5.0, h + 5.0, l + 5.0, c + 5.0))
            else:
                bars_alt.append((t, o, h, l, c))
        rows_alt = RT.collect(self.dates, self.closes, self.highs, self.lows, bars_alt, self.scale)
        self.assertEqual(len(self.rows), len(rows_alt))
        for r1, r2 in zip(self.rows, rows_alt):
            for h in range(13):    # h=0..12 の過去バーは 0..11 時のみ
                self.assertEqual(r1["pts"][h]["price"], r2["pts"][h]["price"])
                self.assertEqual(r1["pts"][h]["ob_h"], r2["pts"][h]["ob_h"])
                self.assertEqual(r1["pts"][h]["ob_l"], r2["pts"][h]["ob_l"])
            # 13時以降は書き換えが反映されている
            self.assertNotEqual(r1["pts"][13]["price"], r2["pts"][13]["price"])

    def test_evaluate_learns_only_from_first_half(self):
        sigma_of = lambda j: 0.6  # noqa: E731
        base1 = {r["j"]: {"hi": [r["c0"] + 0.1, r["c0"] + 0.4, r["c0"] + 1.0],
                          "lo": [r["c0"] - 1.0, r["c0"] - 0.4, r["c0"] - 0.1]} for r in self.rows}
        base2 = {r["j"]: {"hi": [r["c0"] + 0.2, r["c0"] + 0.7, r["c0"] + 1.5],
                          "lo": [r["c0"] - 1.5, r["c0"] - 0.7, r["c0"] - 0.2]} for r in self.rows}
        ev1 = RT.evaluate(self.rows, 0.5, sigma_of, base1, base2)
        # 後半の結果を大きく書き換える
        cut = int(len(self.rows) * RT.TRAIN_RATIO)
        rows_mod = copy.deepcopy(self.rows)
        for r in rows_mod[cut:]:
            r["up"] = not r["up"]
            r["H"] += 10.0
            r["L"] -= 10.0
            for pt in r["pts"].values():
                pt["price"] += 3.0
                pt["rem"] = -pt["rem"] - 2.0
                pt["up"] += 8.0
                pt["dn"] -= 8.0
        ev2 = RT.evaluate(rows_mod, 0.5, sigma_of, base1, base2)
        self.assertEqual(ev1["tab"], ev2["tab"])
        # 後半の初日の高安を collect 前に変えても、前半の表は同じ
        highs_mod = list(self.highs)
        lows_mod = list(self.lows)
        first_test_i = self.rows[cut]["i"]
        highs_mod[first_test_i] += 20.0
        lows_mod[first_test_i] -= 20.0
        rows_mod2 = RT.collect(self.dates, self.closes, highs_mod, lows_mod, self.bars, self.scale)
        ev3 = RT.evaluate(rows_mod2, 0.5, sigma_of, base1, base2)
        self.assertEqual(ev1["tab"], ev3["tab"])

    def test_short_days_unavailable(self):
        # 120日分（MIN_DAYS=200 未満）は使えない
        short_bars = self.bars[:120 * 24]
        res = RT.build(self.dates, self.closes, self.highs, self.lows, short_bars,
                       self.scale, 0.5, lambda j: 0.6, {}, {})
        self.assertFalse(res["available"])
        self.assertLess(res["n_days"], RT.MIN_DAYS)

    def test_adj_no_lookahead(self):
        tz = TM._london()
        bars_alt = []
        for t, o, h, l, c in self.bars:
            if dt.datetime.fromtimestamp(t, tz).hour >= 12:
                bars_alt.append((t, o + 5.0, h + 8.0, l + 2.0, c + 5.0))
            else:
                bars_alt.append((t, o, h, l, c))
        rows_alt = RT.collect(self.dates, self.closes, self.highs, self.lows, bars_alt, self.scale, r=self.r)
        self.assertEqual(len(self.rows_r), len(rows_alt))
        r1, r2 = self.rows_r[-1], rows_alt[-1]
        pt1 = r1["pts"][12]
        for x in (12.0, 12.5):
            for two in (0, 1):
                self.assertEqual(
                    RT._feat(r1["ctx"], self.tab_adj["pf"], x, two),
                    RT._feat(r2["ctx"], self.tab_adj["pf"], x, two),
                )
                self.assertEqual(
                    RT.mult(self.tab_adj, r1["ctx"], x, two),
                    RT.mult(self.tab_adj, r2["ctx"], x, two),
                )
            self.assertEqual(
                RT.prob_up(0.54, pt1["price"], r1["c0"], r1["s"], x, self.tab_adj, r1["ctx"]),
                RT.prob_up(0.54, pt1["price"], r2["c0"], r2["s"], x, self.tab_adj, r2["ctx"]),
            )
            self.assertEqual(
                RT.ranges(pt1["price"], pt1["ob_h"], pt1["ob_l"], r1["s"], x, self.tab_adj, r1["ctx"]),
                RT.ranges(pt1["price"], pt1["ob_h"], pt1["ob_l"], r2["s"], x, self.tab_adj, r2["ctx"]),
            )
        # live_ctx も x 時以降のバーに左右されない
        day = self.dates[-1]
        for x in (12.0, 12.5):
            c1 = RT.live_ctx(self.bars, day, None, x, self.r[-2], r1["s"], None)
            c2 = RT.live_ctx(bars_alt, day, None, x, self.r[-2], r1["s"], None)
            self.assertEqual(c1, c2)

    def test_adj_prob_up_matches_p_stat_at_c0_and_zero(self):
        ctx = self.rows_r[-1]["ctx"]
        for p_stat in (0.42, 0.50, 0.58):
            self.assertAlmostEqual(
                RT.prob_up(p_stat, 150.0, 150.0, 1.0, 0.0, self.tab_adj, ctx),
                p_stat,
                places=6,
            )

    def test_evaluate_learns_adj_only_from_first_half(self):
        sigma_of = lambda j: 0.6  # noqa: E731
        base1 = {r["j"]: {"hi": [r["c0"] + 0.1, r["c0"] + 0.4, r["c0"] + 1.0],
                          "lo": [r["c0"] - 1.0, r["c0"] - 0.4, r["c0"] - 0.1]} for r in self.rows_r}
        base2 = {r["j"]: {"hi": [r["c0"] + 0.2, r["c0"] + 0.7, r["c0"] + 1.5],
                          "lo": [r["c0"] - 1.5, r["c0"] - 0.7, r["c0"] - 0.2]} for r in self.rows_r}
        ev1 = RT.evaluate(self.rows_r, 0.5, sigma_of, base1, base2)
        self.assertIsNotNone(ev1["tab_adj"])
        cut = int(len(self.rows_r) * RT.TRAIN_RATIO)
        rows_mod = copy.deepcopy(self.rows_r)
        for r in rows_mod[cut:]:
            r["up"] = not r["up"]
            r["H"] += 10.0
            r["L"] -= 10.0
            r["ctx"]["r1"] = 1.5
            for h in r["ctx"]["hr"]:
                r["ctx"]["hr"][h] *= 5.0
            for pt in r["pts"].values():
                pt["price"] += 3.0
                pt["rem"] = -pt["rem"] - 2.0
                pt["up"] += 8.0
                pt["dn"] -= 8.0
        ev2 = RT.evaluate(rows_mod, 0.5, sigma_of, base1, base2)
        self.assertEqual(ev1["tab_adj"], ev2["tab_adj"])
        # 後半初日の高安を collect 前に変えても、前半で学んだ補正ありの表は同じ
        highs_mod = list(self.highs)
        lows_mod = list(self.lows)
        first_test_i = self.rows_r[cut]["i"]
        highs_mod[first_test_i] += 20.0
        lows_mod[first_test_i] -= 20.0
        rows_mod2 = RT.collect(self.dates, self.closes, highs_mod, lows_mod, self.bars, self.scale, r=self.r)
        ev3 = RT.evaluate(rows_mod2, 0.5, sigma_of, base1, base2)
        self.assertEqual(ev1["tab_adj"], ev3["tab_adj"])

    def test_major_event_multiplier_before_and_after_release(self):
        rnd = random.Random(123)
        tz = TM._london()
        day = dt.date(2024, 1, 2)
        price = 150.0
        dates, closes, highs, lows, bars = [], [], [], [], []
        maj_tab = {}
        while len(dates) < 280:
            if day.weekday() < 5:
                idx = len(dates)
                d_str = day.isoformat()
                is_ev = (idx >= 5 and idx % 10 == 5)
                if is_ev:
                    maj_tab[d_str] = {"NFP": 13}
                p = price
                day_bars = []
                for h in range(24):
                    t = int(dt.datetime(day.year, day.month, day.day, h, 0, tzinfo=tz).timestamp())
                    o = p
                    if is_ev and h == 13:
                        c = o + (0.6 if idx % 20 == 5 else -0.6)
                        bh = o + 1.8
                        bl = o - 1.8
                    else:
                        c = o + rnd.gauss(0.0, 0.08)
                        bh = max(o, c) + abs(rnd.gauss(0.0, 0.03))
                        bl = min(o, c) - abs(rnd.gauss(0.0, 0.03))
                    day_bars.append((t, round(o, 4), round(bh, 4), round(bl, 4), round(c, 4)))
                    p = c
                bars.extend(day_bars)
                dates.append(d_str)
                closes.append(day_bars[-1][4])
                highs.append(max(b[2] for b in day_bars))
                lows.append(min(b[3] for b in day_bars))
                price = day_bars[-1][4]
            day += dt.timedelta(days=1)
        scale = [1.0] * len(dates)
        rows = RT.collect(dates, closes, highs, lows, bars, scale, majors=maj_tab)
        tab_adj = RT.fit_adj(rows)
        self.assertIsNotNone(tab_adj)
        base_ctx = rows[-1]["ctx"]
        ctx_ev = {**base_ctx, "ev": [13, -1, -1, -1], "ev2": [0.0, 0.0, 0.0, 0.0]}
        ctx_no = {**base_ctx, "ev": [-1, -1, -1, -1], "ev2": [0.0, 0.0, 0.0, 0.0]}
        # 発表前は倍率が 1.2 より大きい
        self.assertGreater(RT.mult(tab_adj, ctx_ev, 10.0, 0) / RT.mult(tab_adj, ctx_no, 10.0, 0), 1.2)
        self.assertGreater(RT.mult(tab_adj, ctx_ev, 12.0, 0) / RT.mult(tab_adj, ctx_no, 12.0, 0), 1.2)
        # 発表後（e+1=14時）は発表なしと同じ
        self.assertAlmostEqual(
            RT.mult(tab_adj, ctx_ev, 14.0, 0),
            RT.mult(tab_adj, ctx_no, 14.0, 0),
            places=6,
        )

    def test_fit_adj_exception_falls_back_to_plain(self):
        with mock.patch.object(RT, "fit_adj", side_effect=RuntimeError("boom")):
            res = RT.build(self.dates, self.closes, self.highs, self.lows, self.bars,
                           self.scale, 0.5, lambda j: 0.6, {}, {}, r=self.r)
        self.assertTrue(res["available"])
        self.assertFalse(res["adj_dir"])
        self.assertFalse(res["adj_range"])
        self.assertIsNone(res["loss_dir_adj"])
        self.assertIsNone(res["loss_r1_adj"])
        self.assertIsNone(res["loss_r2_adj"])
        self.assertEqual(res["tab_dir"], res["tab"])
        self.assertEqual(res["tab_range"], res["tab"])

    def test_params_23h_shrinks_and_preserves_table(self):
        self.assertIn(23, self.tab["hours"])
        orig_23 = copy.deepcopy(self.tab["hours"][23])
        xs = (23.0, 23.5, 23.9, 24.0)
        ps = [RT.params(self.tab, x) for x in xs]
        # sg・u・d（の大きさ）が 23.0 → 23.5 → 23.9 → 24.0 と小さくなり、0 より大きい
        for a, b in zip(ps, ps[1:]):
            self.assertGreater(a["sg"], b["sg"])
            for m in range(3):
                self.assertGreater(a["u"][m], b["u"][m])
                self.assertGreater(abs(a["d"][m]), abs(b["d"][m]))
        self.assertGreater(ps[-1]["sg"], 0.0)
        for m in range(3):
            self.assertGreater(ps[-1]["u"][m], 0.0)
            self.assertGreater(abs(ps[-1]["d"][m]), 0.0)
            self.assertLess(ps[-1]["d"][m], 0.0)
        # u2・d2 は 23時の値のまま
        for p in ps:
            self.assertEqual(p["u2"], orig_23["u2"])
            self.assertEqual(p["d2"], orig_23["d2"])
        # 返り値を書き換えても、もとの表は書き換わっていない
        ps[1]["u"][0] = 999.0
        ps[1]["d"][0] = -999.0
        ps[1]["u2"][0] = 999.0
        ps[1]["d2"][0] = -999.0
        self.assertEqual(self.tab["hours"][23], orig_23)
        # prob_up は、値が前日終値より上のとき 23.9 のほうが 23.0 より大きい
        c0, s = 150.0, 1.0
        self.assertGreater(
            RT.prob_up(0.5, c0 + 0.1, c0, s, 23.9, self.tab),
            RT.prob_up(0.5, c0 + 0.1, c0, s, 23.0, self.tab),
        )

    def test_cur_bar_in_feat_and_mult(self):
        pf = [0.05] * 24
        # 特徴量1（今日全体の値幅比）と特徴量2（直近3時間の値幅比）に正の係数を持つ表
        coef0 = [0.0, 0.3, 0.2] + [0.0] * 9
        tab = {"pf": pf, "b": {(0, bi): list(coef0) for bi in range(6)}}
        base_ctx = {
            "s": 1.0,
            "hr": {h: 0.05 for h in range(13)},
            "r1": 0.0,
            "wd": 1,
            "ev": [-1] * 4,
            "ev2": [0.0] * 4,
        }
        ctx_small = {**base_ctx, "cur": 0.01}
        ctx_mid = {**base_ctx, "cur": 0.05}
        ctx_big = {**base_ctx, "cur": 0.25}
        # cur が大きいほど mult(x=13.5) が大きくなる
        m_small = RT.mult(tab, ctx_small, 13.5, 0)
        m_mid = RT.mult(tab, ctx_mid, 13.5, 0)
        m_big = RT.mult(tab, ctx_big, 13.5, 0)
        self.assertLess(m_small, m_mid)
        self.assertLess(m_mid, m_big)
        # 整数の x=13.0、t < CUR_MIN の x=13.05、x=0.5 では cur の有無で _feat と mult が完全に同じ
        for x in (13.0, 13.05, 0.5):
            self.assertEqual(RT._feat(base_ctx, pf, x, 0), RT._feat(ctx_big, pf, x, 0))
            self.assertEqual(RT.mult(tab, base_ctx, x, 0), RT.mult(tab, ctx_big, x, 0))
        self.assertEqual(
            RT.mult(self.tab_adj, base_ctx, 13.0, 0),
            RT.mult(self.tab_adj, ctx_big, 13.0, 0),
        )
        # live_ctx の cur 引数（0以上のみ入り、None・負・NaN はキーを入れない）
        day = self.dates[-1]
        c_ok = RT.live_ctx(self.bars, day, None, 13.5, self.r[-2], 1.0, None, cur=0.25)
        self.assertEqual(c_ok["cur"], 0.25)
        c_zero = RT.live_ctx(self.bars, day, None, 13.5, self.r[-2], 1.0, None, cur=0.0)
        self.assertEqual(c_zero["cur"], 0.0)
        for bad in (None, -0.1, float("nan")):
            c_bad = RT.live_ctx(self.bars, day, None, 13.5, self.r[-2], 1.0, None, cur=bad)
            self.assertNotIn("cur", c_bad)

    def test_mult_smooth_across_block_boundary(self):
        pf = [0.05] * 24
        # 切片だけの係数（区切り0は 0.0、区切り1は 0.6）
        b = {
            (0, 0): [0.0] + [0.0] * 11,
            (0, 1): [0.6] + [0.0] * 11,
        }
        tab = {"pf": pf, "b": b}
        ctx = {"s": 1.0, "hr": {}, "r1": 0.0, "wd": 1, "ev": [-1] * 4, "ev2": [0.0] * 4}
        self.assertAlmostEqual(RT.mult(tab, ctx, 3.0, 0), math.exp(0.0), places=6)
        self.assertAlmostEqual(RT.mult(tab, ctx, 3.5, 0), math.exp(0.3), places=6)
        self.assertAlmostEqual(RT.mult(tab, ctx, 3.999, 0), RT.mult(tab, ctx, 4.0, 0), places=2)
        self.assertAlmostEqual(RT.mult(tab, ctx, 4.0, 0), math.exp(0.6), places=6)


class RealtimeIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dates, cls.closes, cls.highs, cls.lows, cls.bars = synth_market(1100, 320, seed=7)
        cls.live = make_live(cls.dates[-1], cls.closes[-1], diff=0.55, elapsed=0.55)
        cls.big_no_live = BM.analyze_big(cls.dates, cls.closes, cls.highs, cls.lows, 0, [],
                                         live=None, bars=cls.bars)
        cls.big_live = BM.analyze_big(cls.dates, cls.closes, cls.highs, cls.lows, 0, [],
                                      live=cls.live, bars=cls.bars)

    def test_live_does_not_change_stat_fields(self):
        hl0 = self.big_no_live["headline"]
        hl1 = self.big_live["headline"]
        self.assertTrue(hl0["rt"]["available"], hl0["rt"])
        self.assertTrue(hl1["rt"]["available"], hl1["rt"])
        self.assertIsNotNone(hl1["live"])
        # live が入っても hl1_stat と p_up_stat は同じ
        self.assertEqual(hl1["hl1_stat"], hl0["hl1_stat"])
        self.assertEqual(hl1["p_up_stat"], hl0["p_up_stat"])
        self.assertEqual(hl1["dir_stat"], hl0["dir_stat"])
        self.assertIn("cont", hl1["live"])
        # 新方式が採用された項目は反映されている
        if hl1["rt"]["adopted_dir"]:
            self.assertIn("p_up_old", hl1["live"])
            d2 = hl1["day2"]
            p1 = hl1["p_up"]
            self.assertAlmostEqual(d2["p_up"], p1 * d2["given_up"] + (1 - p1) * d2["given_down"], places=3)
        if hl1["rt"]["adopted_range"]:
            self.assertEqual(hl1["hl1"]["note"], "いまの値と、残り時間のふだんの動きから計算しています")
            self.assertEqual(hl1["hl2"]["note"], "いまの値と、残り時間のふだんの動きから計算しています")
            self.assertGreaterEqual(hl1["hl1"]["high"]["lo"], self.live["high"] - 1e-3)
            self.assertLessEqual(hl1["hl1"]["low"]["hi"], self.live["low"] + 1e-3)

    def test_without_bars_same_as_before(self):
        b_omitted = BM.analyze_big(self.dates, self.closes, self.highs, self.lows, 0, [], live=self.live)
        b_none = BM.analyze_big(self.dates, self.closes, self.highs, self.lows, 0, [], live=self.live, bars=None)
        self.assertEqual(b_omitted, b_none)
        self.assertNotIn("rt", b_omitted["headline"])
        self.assertNotIn("cont", b_omitted["headline"]["live"])

    def test_data_json_has_no_rt_internal_and_serializes(self):
        res = A.analyze(self.dates, self.closes, [], "sample", True, self.big_live)
        dumped = json.dumps(res, ensure_ascii=False)
        self.assertNotIn("_rt", dumped)
        self.assertNotIn('"pf"', dumped)
        self.assertNotIn('"ctx"', dumped)
        self.assertNotIn('"tab_dir"', dumped)
        self.assertNotIn('"tab_range"', dumped)
        parsed = json.loads(dumped)
        rt = parsed["big"]["headline"]["rt"]
        self.assertTrue(rt["available"])
        self.assertNotIn("b", rt)
        self.assertNotIn("tab", rt)

    def test_entry_warns_when_live_opposes_plan_without_changing_code(self):
        big_buy = copy.deepcopy(self.big_live)
        big_buy["headline"]["p_up_stat"] = 0.56
        big_buy["headline"]["p_up"] = 0.56
        en_same = E.build(self.dates, self.closes, self.highs, self.lows, big_buy, 0, "usdjpy", self.live, self.bars)
        big_buy["headline"]["p_up"] = 0.35
        en_opp = E.build(self.dates, self.closes, self.highs, self.lows, big_buy, 0, "usdjpy", self.live, self.bars)
        self.assertEqual(en_opp["code"], en_same["code"])
        warns = [i for i, c in enumerate(en_opp["checks"]) if c[0] == "warn" and c[1].startswith("いまの値動き：")]
        ind = [i for i, c in enumerate(en_opp["checks"]) if c[1].startswith("指標")]
        self.assertEqual(len(warns), 1)
        self.assertIn("35%", en_opp["checks"][warns[0]][1])
        self.assertIn("買い", en_opp["checks"][warns[0]][1])
        self.assertLess(warns[0], ind[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
