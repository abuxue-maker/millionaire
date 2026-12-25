"""経済指標の予定（events.py）と、利確（entry.py）のテスト。python -I test_events.py"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import entry as E  # noqa: E402
import events as EV  # noqa: E402
import majors as MJ  # noqa: E402

RAW = [
    {"title": "Core Retail Sales m/m", "country": "USD", "date": "2026-12-22T08:30:00-05:00", "impact": "High", "forecast": "-0.1%", "previous": "0.6%"},
    {"title": "Capacity Utilization Rate", "country": "USD", "date": "2026-12-22T09:15:00-05:00", "impact": "Medium", "forecast": "76.7%", "previous": "76.4%"},
    {"title": "German ifo Business Climate", "country": "EUR", "date": "2026-12-22T04:00:00-05:00", "impact": "High", "forecast": "", "previous": ""},
    {"title": "BOJ Policy Rate", "country": "JPY", "date": "2026-12-23T12:00:00+09:00", "impact": "High", "forecast": "0.75%", "previous": "0.50%"},
    {"title": "Bank Holiday", "country": "JPY", "date": "2026-12-24T00:00:00+09:00", "impact": "Holiday"},
    {"title": "broken", "country": "USD", "date": "not a date", "impact": "High"},
]
T0 = dt.datetime(2026, 12, 22, 1, 0, tzinfo=dt.timezone.utc)


def stored(tmp, now=T0):
    path = os.path.join(tmp, "events.json")
    EV.main(now=now, path=path, getter=lambda u: json.dumps(RAW))
    return path


class ParseTests(unittest.TestCase):
    def test_parse(self):
        items = EV.parse(RAW)
        self.assertEqual(len(items), 5)                         # 日付の壊れた行は除く
        self.assertEqual(items[0]["t"], "2026-12-22T13:30:00Z")
        self.assertEqual(items[0]["impact"], 3)
        self.assertEqual(items[0]["ja"], "小売売上高（自動車除くコア） 前月比")
        self.assertEqual(items[3]["t"], "2026-12-23T03:00:00Z")
        self.assertEqual(items[4]["impact"], 0)

    def test_title_ja(self):
        self.assertEqual(EV.title_ja("Non-Farm Employment Change"), "雇用統計（非農業部門雇用者数）")
        self.assertEqual(EV.title_ja("ADP Non-Farm Employment Change"), "ADP雇用統計")
        self.assertEqual(EV.title_ja("Tokyo Core CPI y/y"), "東京都区部CPI（コア） 前年比")
        self.assertEqual(EV.title_ja("National Core CPI y/y"), "全国消費者物価指数（コア） 前年比")
        self.assertEqual(EV.title_ja("BOJ Core CPI y/y"), "日銀版の消費者物価指数（コア） 前年比")
        self.assertEqual(EV.title_ja("GDP Price Index q/q"), "GDPデフレーター 前期比")
        self.assertEqual(EV.title_ja("Advance GDP Price Index q/q"), "GDPデフレーター 前期比")
        self.assertEqual(EV.title_ja("Core CPI m/m"), "消費者物価指数（コア） 前月比")
        self.assertEqual(EV.title_ja("CPI y/y"), "消費者物価指数 前年比")
        self.assertEqual(EV.title_ja("Final GDP q/q"), "GDP（確定） 前期比")
        self.assertEqual(EV.title_ja("Something New"), "Something New")

    def test_merge_and_refresh(self):
        with tempfile.TemporaryDirectory() as d:
            path = stored(d)
            ev = EV.load(path)
            self.assertTrue(ev["ok"])
            self.assertEqual(len(ev["items"]), 5)
            calls = []
            EV.main(now=T0 + dt.timedelta(hours=1), path=path, getter=lambda u: calls.append(u) or "[]")
            self.assertEqual(calls, [])                         # 3時間以内は取りに行かない
            EV.main(now=T0 + dt.timedelta(hours=4), path=path, getter=lambda u: (_ for _ in ()).throw(OSError("down")))
            ev = EV.load(path)
            self.assertFalse(ev["ok"])
            self.assertEqual(len(ev["items"]), 5)               # 取れなくても、前回の予定は残す
            self.assertEqual(ev["fetched"], "2026-12-22T01:00:00Z")

    def test_major_accumulates_survives_keep_days_and_failure(self):
        batch1 = RAW + [
            {"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-12-22T08:30:00-05:00", "impact": "High"},
            {"title": "ADP Non-Farm Employment Change", "country": "USD", "date": "2026-12-22T08:15:00-05:00", "impact": "High"},
            {"title": "CPI m/m", "country": "USD", "date": "2026-12-22T08:30:00-05:00", "impact": "Medium"},
        ]
        batch2 = [
            {"title": "Federal Funds Rate", "country": "USD", "date": "2027-03-17T14:00:00-04:00", "impact": "High"},
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "events.json")
            EV.main(now=T0, path=path, getter=lambda u: json.dumps(batch1))
            ev1 = EV.load(path)
            self.assertEqual(ev1["major"], [
                {"k": "NFP", "d": "2026-12-22"},
                {"k": "BOJ", "d": "2026-12-23"},
            ])
            # KEEP_DAYS より後でも major は消えず、新しい発表が足される
            t_later = T0 + dt.timedelta(days=EV.KEEP_DAYS + 20)
            EV.main(now=t_later, path=path, getter=lambda u: json.dumps(batch2))
            ev2 = EV.load(path)
            self.assertEqual(len(ev2["items"]), 1)
            self.assertEqual(ev2["major"], [
                {"k": "NFP", "d": "2026-12-22"},
                {"k": "BOJ", "d": "2026-12-23"},
                {"k": "FOMC", "d": "2027-03-17"},
            ])
            # 取得に失敗しても前回の major を残す
            t_fail = t_later + dt.timedelta(hours=EV.REFRESH_H + 1)
            EV.main(now=t_fail, path=path, getter=lambda u: (_ for _ in ()).throw(OSError("down")))
            ev3 = EV.load(path)
            self.assertFalse(ev3["ok"])
            self.assertEqual(ev3["major"], ev2["major"])


class MajorsTests(unittest.TestCase):
    def test_table_london_hours_and_jst_label(self):
        tab = MJ.table()
        self.assertEqual(tab["2026-07-02"]["NFP"], 13)
        self.assertEqual(tab["2026-03-11"]["CPI"], 12)          # 米国だけ夏時間
        self.assertEqual(tab["2026-12-09"]["FOMC"], 19)
        self.assertEqual(tab["2026-01-23"]["BOJ"], 3)           # 冬時間
        self.assertEqual(tab["2026-07-31"]["BOJ"], 4)           # 夏時間
        self.assertEqual(MJ.jst_label("FOMC", "2026-12-09"), "4:00")
        self.assertEqual(MJ.jst_label("BOJ", "2026-07-31"), "正午ごろ")

    def test_table_dedup_and_broken_extra(self):
        extra = [
            None,
            "broken",
            {},
            {"k": "UNKNOWN", "d": "2028-01-05"},
            {"k": "NFP", "d": "bad-date"},
            {"k": "NFP", "d": 12345},
            {"k": "NFP", "d": "2026-07-02"},                    # 既存と重複
            {"k": "NFP", "d": "2028-07-07"},
            {"k": "NFP", "d": "2028-07-07"},                    # extra 内で重複
        ]
        tab = MJ.table(extra)
        self.assertEqual(tab["2026-07-02"]["NFP"], 13)
        self.assertEqual(tab["2028-07-07"]["NFP"], 13)
        self.assertNotIn("2028-01-05", tab)

    def test_kind_of(self):
        self.assertEqual(MJ.kind_of("USD", "Non-Farm Employment Change"), "NFP")
        self.assertIsNone(MJ.kind_of("USD", "ADP Non-Farm Employment Change"))
        self.assertIsNone(MJ.kind_of("JPY", "Non-Farm Employment Change"))
        self.assertEqual(MJ.kind_of("USD", "CPI m/m"), "CPI")
        self.assertEqual(MJ.kind_of("USD", "Core CPI m/m"), "CPI")
        self.assertEqual(MJ.kind_of("USD", "CPI y/y"), "CPI")
        self.assertIsNone(MJ.kind_of("USD", "CPI q/q"))
        self.assertEqual(MJ.kind_of("USD", "Federal Funds Rate"), "FOMC")
        self.assertEqual(MJ.kind_of("JPY", "BOJ Policy Rate"), "BOJ")
        self.assertIsNone(MJ.kind_of("USD", "BOJ Policy Rate"))


class DayCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ev = EV.load(stored(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_window_is_london_day(self):
        a, b = EV.london_window("2026-12-22")
        self.assertEqual((a.hour, b.hour), (0, 0))
        a, _ = EV.london_window("2026-07-22")
        self.assertEqual(a.hour, 23)                            # 夏時間は前日23時（UTC）から

    def test_states(self):
        r = EV.day_check(self.ev, "usdjpy", "2026-12-22", now=T0)
        self.assertEqual(r["state"], "ahead")
        self.assertEqual([e["cur"] for e in r["items"]], ["USD", "USD"])   # ユーロの指標は入らない
        r = EV.day_check(self.ev, "usdjpy", "2026-12-22", now=dt.datetime(2026, 12, 22, 13, 10, tzinfo=dt.timezone.utc), live=True)
        self.assertEqual(r["state"], "blackout")
        r = EV.day_check(self.ev, "usdjpy", "2026-12-22", now=dt.datetime(2026, 12, 22, 14, 0, tzinfo=dt.timezone.utc), live=True)
        self.assertEqual(r["state"], "clear")
        self.assertEqual(EV.day_check(self.ev, "eurjpy", "2026-12-22", now=T0)["state"], "ahead")
        self.assertEqual(EV.day_check(self.ev, "gbpjpy", "2026-12-22", now=T0)["state"], "clear")
        self.assertEqual(EV.day_check(self.ev, "gbpjpy", "2026-12-23", now=T0)["state"], "ahead")     # 日銀

    def test_unknown_when_missing_or_stale(self):
        self.assertEqual(EV.day_check({}, "usdjpy", "2026-12-22", now=T0)["state"], "unknown")
        late = T0 + dt.timedelta(days=5)
        self.assertEqual(EV.day_check(self.ev, "usdjpy", "2026-12-22", now=late)["state"], "unknown")
        self.assertEqual(EV.day_check(self.ev, "usdjpy", "2027-01-05", now=T0)["state"], "unknown")  # その日の予定がまだない

    def test_next_business_day(self):
        self.assertEqual(EV.next_business_day("2026-12-18"), "2026-12-21")


class HolidayTests(unittest.TestCase):
    def test_holidays_christmas_order_and_ignored_currencies(self):
        items = [
            {"t": "2026-12-25T07:00:00Z", "cur": "CHF", "title": "Bank Holiday", "impact": 0},
            {"t": "2026-12-25T07:01:00Z", "cur": "EUR", "title": "French Bank Holiday", "impact": 0},
            {"t": "2026-12-25T07:02:00Z", "cur": "EUR", "title": "German Bank Holiday", "impact": 0},
            {"t": "2026-12-25T07:03:00Z", "cur": "EUR", "title": "Italian Bank Holiday", "impact": 0},
            {"t": "2026-12-25T08:00:00Z", "cur": "GBP", "title": "Bank Holiday", "impact": 0},
            {"t": "2026-12-25T13:00:00Z", "cur": "USD", "title": "Bank Holiday", "impact": 0},
            {"t": "2026-12-25T00:00:00Z", "cur": "AUD", "title": "Bank Holiday", "impact": 0},
            {"t": "2026-12-24T07:02:00Z", "cur": "EUR", "title": "German Bank Holiday", "impact": 0},
            None,
            "broken",
            {"t": "not-a-date", "cur": "USD", "title": "Bank Holiday"},
            {"cur": "USD", "title": "Bank Holiday"},
        ]
        self.assertEqual(EV.holidays(items, "usdjpy", "2026-12-25"), ["米国", "英国"])
        self.assertEqual(EV.holidays(items, "eurjpy", "2026-12-25"), ["米国", "英国", "ドイツ", "フランス", "イタリア"])
        self.assertEqual(EV.holidays(items, "gbpjpy", "2026-12-25"), ["米国", "英国"])
        extra = [
            {"t": "2026-12-25T07:04:00Z", "cur": "EUR", "title": "Bank Holiday"},
            {"t": "2026-12-25T07:05:00Z", "cur": "EUR", "title": "Spanish Bank Holiday"},
            {"t": "2026-12-25T07:06:00Z", "cur": "EUR", "title": "German Bank Holiday"},   # 重複
        ]
        self.assertEqual(
            EV.holidays(items + extra, "eurjpy", "2026-12-25"),
            ["米国", "英国", "ドイツ", "フランス", "イタリア", "スペイン", "ユーロ圏"],
        )

    def test_holidays_japan_previous_utc_day(self):
        jp_items = [
            {"t": "2026-12-31T15:00:00Z", "cur": "JPY", "title": "Bank Holiday"},
            {"t": "2026-12-31T23:00:00Z", "cur": "JPY", "title": "Bank Holiday"},
            {"t": "2026-12-31T21:00:00Z", "cur": "AUD", "title": "Bank Holiday"},
            {"t": "2027-01-01T07:00:00Z", "cur": "CHF", "title": "Bank Holiday"},
        ]
        self.assertEqual(EV.holidays(jp_items, "usdjpy", "2027-01-01"), ["日本"])
        self.assertEqual(EV.holidays(jp_items, "usdjpy", "2026-12-31"), [])

    def test_day_check_holidays_and_unknown(self):
        ev = {
            "fetched": "2026-12-25T01:00:00Z",
            "items": [
                {"t": "2026-12-25T07:02:00Z", "cur": "EUR", "title": "German Bank Holiday", "ja": "German Bank Holiday", "impact": 0},
                {"t": "2026-12-25T08:00:00Z", "cur": "GBP", "title": "Bank Holiday", "ja": "Bank Holiday", "impact": 0},
                {"t": "2026-12-25T13:00:00Z", "cur": "USD", "title": "Bank Holiday", "ja": "Bank Holiday", "impact": 0},
            ],
        }
        now = dt.datetime(2026, 12, 25, 2, 0, tzinfo=dt.timezone.utc)
        r = EV.day_check(ev, "usdjpy", "2026-12-25", now=now)
        self.assertEqual((r["state"], r["items"], r["holidays"]), ("clear", [], ["米国", "英国"]))
        r_eu = EV.day_check(ev, "eurjpy", "2026-12-25", now=now)
        self.assertEqual((r_eu["state"], r_eu["items"], r_eu["holidays"]), ("clear", [], ["米国", "英国", "ドイツ"]))
        r_unk = EV.day_check({}, "usdjpy", "2026-12-25", now=now)
        self.assertEqual((r_unk["state"], r_unk["holidays"]), ("unknown", []))


class AddEventsTests(unittest.TestCase):
    def en(self, code="go"):
        return {"available": True, "code": code, "label": E.DECISION_LABEL[code], "summary": "s。", "side": "U",
                "checks": [["ok", "a"], ["info", "指標：手入力"]], "log_row": {"d": code}}

    def test_blackout_ahead_clear_unknown(self):
        base = {"currencies": ["USD", "JPY"], "start": "2026-12-22T00:00:00Z", "end": "2026-12-23T00:00:00Z"}
        item = {"t": "2026-12-22T13:30:00Z", "cur": "USD", "ja": "小売売上高", "impact": 3, "jst": "12/22 22:30"}
        en = E.add_events(self.en(), {**base, "state": "blackout", "items": [{**item, "state": "now"}]})
        self.assertEqual((en["code"], en["log_row"]["d"]), ("wait", "small"))
        self.assertEqual(en["checks"][-1][0], "ng")
        self.assertFalse(any(c[1] == "指標：手入力" for c in en["checks"]))
        en = E.add_events(self.en(), {**base, "state": "ahead", "items": [{**item, "state": "ahead"}]})
        self.assertEqual(en["code"], "small")
        self.assertTrue(en["half"])
        self.assertIn("22:30", en["checks"][-1][1])
        en = E.add_events(self.en(), {**base, "state": "clear", "items": []})
        self.assertEqual((en["code"], en["checks"][-1][0]), ("go", "ok"))
        en = E.add_events(self.en(), {**base, "state": "unknown", "items": [], "reason": "x"})
        self.assertEqual((en["code"], en["checks"][-1][0]), ("go", "info"))

    def test_log_row_done_high_impact_and_unknown(self):
        base = {"currencies": ["USD", "JPY"], "start": "2026-12-22T00:00:00Z", "end": "2026-12-23T00:00:00Z"}
        item = {"t": "2026-12-22T13:30:00Z", "cur": "USD", "ja": "小売売上高", "impact": 3, "jst": "12/22 22:30"}
        en = E.add_events({**self.en(), "base": {"code": "go", "summary": "s。"}},
                          {**base, "state": "clear", "items": [{**item, "state": "done"}]})
        self.assertEqual((en["code"], en["log_row"]["d"], en["base"]["code"]), ("go", "small", "go"))
        en_u = E.add_events(self.en(), {**base, "state": "unknown", "items": [{**item, "state": "done"}], "reason": "x"})
        self.assertEqual((en_u["code"], en_u["log_row"]["d"]), ("go", "go"))

    def test_holiday_warning_does_not_change_decision(self):
        base = {"currencies": ["USD", "JPY"], "start": "2026-12-25T00:00:00Z", "end": "2026-12-26T00:00:00Z",
                "state": "clear", "items": []}
        en_plain = E.add_events(self.en(), {**base, "holidays": []})
        en_hol = E.add_events(self.en(), {**base, "holidays": ["米国", "英国"]})
        self.assertFalse(any(len(c) == 3 and c[2] == "holiday" for c in en_plain["checks"]))
        self.assertEqual(len(en_hol["checks"]), len(en_plain["checks"]) + 1)
        self.assertEqual(
            en_hol["checks"][-2],
            ["warn", "休場：この日は米国・英国が休みです。取引が薄く、値が飛んだりスプレッドが広がったりしやすいので、入るなら数量を減らしてください。", "holiday"],
        )
        self.assertEqual(en_hol["checks"][-1][2], "event")
        self.assertEqual(en_hol["code"], en_plain["code"])
        self.assertEqual(en_hol.get("half"), en_plain.get("half"))
        self.assertEqual(en_hol["log_row"], en_plain["log_row"])

        item = {"t": "2026-12-25T13:30:00Z", "cur": "USD", "ja": "小売売上高", "impact": 3, "jst": "12/25 22:30", "state": "ahead"}
        en_a0 = E.add_events(self.en(), {**base, "state": "ahead", "items": [item], "holidays": []})
        en_a1 = E.add_events(self.en(), {**base, "state": "ahead", "items": [item], "holidays": ["日本"]})
        self.assertEqual(len(en_a1["checks"]), len(en_a0["checks"]) + 1)
        self.assertEqual(en_a1["checks"][-2][0], "warn")
        self.assertEqual(en_a1["checks"][-2][2], "holiday")
        self.assertIn("日本が休みです", en_a1["checks"][-2][1])
        self.assertEqual((en_a1["code"], en_a1.get("half"), en_a1["log_row"]),
                         (en_a0["code"], en_a0.get("half"), en_a0["log_row"]))


class TakeProfitTests(unittest.TestCase):
    def test_levels_with_target(self):
        hi, lo = [100.1, 100.4, 100.9], [99.2, 99.7, 99.95]
        self.assertEqual(E.levels("U", "market", 100.0, hi, lo, "mid")[3], 100.4)
        self.assertEqual(E.levels("U", "market", 100.0, hi, lo, "near")[3], 100.1)
        self.assertIsNone(E.levels("U", "market", 100.0, hi, lo, "close")[3])
        self.assertEqual(E.levels("D", "limit", 100.0, hi, lo, "mid")[3], 99.7)
        self.assertIsNone(E.levels("U", "market", 100.0, [99.9, 100.4, 100.9], lo, "near"))   # 利確が入る値より下

    def test_trade_with_target_daily(self):
        # 成行: 利確に届けば利確。損切りにも届いた日は損切り
        self.assertAlmostEqual(E.trade("U", "market", 100.0, 99.0, 100.6, 99.5, 100.1, 0.0, 100.4), 0.4)
        self.assertAlmostEqual(E.trade("U", "market", 100.0, 99.0, 100.6, 98.9, 100.1, 0.0, 100.4), -1.0)
        # 指値: 利確と終値の不利なほう
        self.assertAlmostEqual(E.trade("U", "limit", 99.7, 99.0, 100.6, 99.5, 100.1, 0.0, 100.4), 0.4)
        self.assertAlmostEqual(E.trade("U", "limit", 99.7, 99.0, 100.6, 99.5, 99.9, 0.0, 100.4), 0.2)
        self.assertAlmostEqual(E.trade("D", "market", 100.0, 101.0, 100.2, 99.5, 99.9, 0.0, 99.6), 0.4)

    def test_trade_hourly_order(self):
        # (t, o, h, l, c)
        up_first = [(0, 100.0, 100.5, 99.9, 100.4), (1, 100.4, 100.4, 98.8, 99.0), (2, 99.0, 99.2, 98.9, 99.1)]
        self.assertAlmostEqual(E.trade_hourly("U", "market", 100.0, 99.0, up_first, 0.0, 100.4), 0.4)   # 利確が先
        self.assertAlmostEqual(E.trade_hourly("U", "market", 100.0, 99.0, up_first, 0.0, None), -1.0)   # 利確なしなら損切り
        same_bar = [(0, 100.0, 100.5, 98.9, 100.0)]
        self.assertAlmostEqual(E.trade_hourly("U", "market", 100.0, 99.0, same_bar, 0.0, 100.4), -1.0)  # 同じ1時間は損切り
        # 指値: 約定する前の高値では利確しない
        lim = [(0, 100.0, 100.6, 99.9, 100.2), (1, 100.2, 100.2, 99.6, 99.8), (2, 99.8, 100.1, 99.7, 100.0)]
        self.assertAlmostEqual(E.trade_hourly("U", "limit", 99.7, 99.0, lim, 0.0, 100.4), 0.3)          # 終値100.0
        self.assertIsNone(E.trade_hourly("U", "limit", 99.0, 98.5, lim, 0.0, 100.4))
        self.assertAlmostEqual(E.trade_hourly("D", "market", 100.0, 101.0, [(0, 100, 100.2, 99.5, 99.6)], 0.0, 99.6), 0.4)

    def test_best_rule_prefers_close_unless_target_is_better(self):
        def st(avg):
            return {"n": 500, "avg": avg}
        bt = {"rules": {E.rule_key(m, tp): {"U": st(a), "D": {"n": 0}} for (m, tp), a in
                        zip(E.RULES, [-2.0, -1.0, -3.0, 4.0, -1.0, -4.0])}}
        self.assertEqual(E.best_rule(bt, "U"), ("market", "close"))
        bt["rules"]["market_mid"]["U"] = st(5.0)
        self.assertEqual(E.best_rule(bt, "U"), ("market", "mid"))
        self.assertEqual(E.best_rule(bt, "D"), ("limit", "close"))      # 件数不足


if __name__ == "__main__":
    unittest.main(verbosity=2)
