import datetime as dt
import os
import sys
import unittest
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fetch  # noqa: E402


def _make_chart(bars):
    return {
        "timestamp": [b[0] for b in bars],
        "indicators": {
            "quote": [{
                "close": [b[1] for b in bars],
                "high": [b[2] for b in bars],
                "low": [b[3] for b in bars],
            }]
        },
    }


class PairTests(unittest.TestCase):
    def test_pairs_config(self):
        self.assertEqual(set(fetch.PAIRS), {"usdjpy", "eurjpy", "gbpjpy"})
        required = {"label", "yahoo", "stooq", "fred", "csv", "src", "live", "max_range", "neighbor_check"}
        for key, cfg in fetch.PAIRS.items():
            self.assertTrue(required.issubset(cfg), key)
        self.assertEqual(fetch.PAIRS["usdjpy"]["yahoo"], "JPY=X")
        self.assertEqual(fetch.PAIRS["eurjpy"]["yahoo"], "EURJPY=X")
        self.assertEqual(fetch.PAIRS["gbpjpy"]["yahoo"], "GBPJPY=X")
        self.assertIsNone(fetch.PAIRS["eurjpy"]["fred"])
        self.assertIsNone(fetch.PAIRS["gbpjpy"]["fred"])
        self.assertTrue(fetch.PAIRS["usdjpy"]["neighbor_check"])
        self.assertTrue(fetch.PAIRS["eurjpy"]["neighbor_check"])
        self.assertTrue(fetch.PAIRS["gbpjpy"]["neighbor_check"])

    def test_drop_bad_neighbor_check_removes_isolated_spike(self):
        # (a) 前後が 150 円台で、ある日だけ 153.5 円（前後の高値・安値から外れている）→ 消える
        rows = {
            "2024-07-08": (150.0, 150.5, 149.5),
            "2024-07-09": (153.5, 153.6, 153.4),
            "2024-07-10": (150.1, 150.5, 149.6),
        }
        out = fetch.drop_bad(rows, neighbor_check=True)
        self.assertNotIn("2024-07-09", out)
        self.assertIn("2024-07-08", out)
        self.assertIn("2024-07-10", out)

        # 前日・翌日の高値・安値が None の場合は範囲外とみなす
        rows_none = {
            "2024-07-08": (150.0, None, None),
            "2024-07-09": (147.0, 150.2, 146.8),
            "2024-07-10": (149.8, None, None),
        }
        self.assertNotIn("2024-07-09", fetch.drop_bad(rows_none, neighbor_check=True))

    def test_drop_bad_neighbor_check_keeps_real_move(self):
        # (b) 当日の終値 147.0 は翌日の安値 146.9〜高値 150.1 の範囲内なので残る
        rows = {
            "2024-07-08": (150.0, 150.5, 149.5),
            "2024-07-09": (147.0, 150.2, 146.8),
            "2024-07-10": (149.8, 150.1, 146.9),
        }
        out_keep = fetch.drop_bad(rows, neighbor_check=True)
        self.assertIn("2024-07-09", out_keep)
        self.assertEqual(out_keep["2024-07-09"], (147.0, 150.2, 146.8))
        # neighbor_check=False（今までの動作）では消える
        out_drop = fetch.drop_bad(rows, neighbor_check=False)
        self.assertNotIn("2024-07-09", out_drop)

    def test_clean_max_range(self):
        rows = {"2024-07-08": (200.0, 210.0, 185.0)}
        out30 = fetch.clean(rows, today="2024-07-15", max_range=30)
        self.assertEqual(out30["2024-07-08"], (200.0, 210.0, 185.0))
        out15 = fetch.clean(rows, today="2024-07-15")
        self.assertEqual(out15["2024-07-08"], (200.0, None, None))

    def test_yahoo_urls_by_pair(self):
        eur = fetch.yahoo_urls(pair="eurjpy")
        self.assertTrue(eur)
        for url in eur:
            self.assertIn("EURJPY=X", url)
        usd = fetch.yahoo_urls()
        self.assertTrue(usd)
        for url in usd:
            self.assertIn("JPY=X", url)
            self.assertNotIn("EURJPY=X", url)

    def test_hourly_days_monday_24_bars(self):
        # (a) 月曜（ロンドン）に 24 本のバー → close は最後のバー、high/low は最大/最小
        tz = ZoneInfo("Europe/London")
        bars = []
        for h in range(24):
            t = int(dt.datetime(2024, 7, 8, h, 0, tzinfo=tz).timestamp())
            c = 160.0 + h * 0.01
            hi = 162.5 if h == 10 else c + 0.1
            lo = 158.25 if h == 5 else c - 0.1
            bars.append((t, c, hi, lo))
        out = fetch.hourly_days(_make_chart(bars), today="2024-07-15")
        self.assertEqual(out, {"2024-07-08": [160.23, 162.5, 158.25]})

    def test_hourly_days_friday_ignores_after_ny_close(self):
        # (b) 金曜：NY 17:00 より後のバー（異常値 999）が入っていても、close・high・low に使われない
        tz = ZoneInfo("Europe/London")
        bars = []
        for h in range(22):  # 0:00〜21:00 ロンドン = 木19:00〜金16:00 NY
            t = int(dt.datetime(2024, 7, 12, h, 0, tzinfo=tz).timestamp())
            c = 158.0 + h * 0.01
            bars.append((t, c, c + 0.1, c - 0.1))
        for h in (22, 23):  # 金17:00・18:00 NY（取引時間外）
            t = int(dt.datetime(2024, 7, 12, h, 0, tzinfo=tz).timestamp())
            bars.append((t, 999.0, 999.0, 1.0))
        out = fetch.hourly_days(_make_chart(bars), today="2024-07-15")
        self.assertEqual(out, {"2024-07-12": [158.21, 158.31, 157.9]})

    def test_hourly_days_skips_fewer_than_min_bars(self):
        # (c) 11 本しかない日は入らない
        tz = ZoneInfo("Europe/London")
        bars = [
            (int(dt.datetime(2024, 7, 9, h, 0, tzinfo=tz).timestamp()), 160.0, 160.5, 159.5)
            for h in range(11)
        ]
        out = fetch.hourly_days(_make_chart(bars), today="2024-07-15")
        self.assertNotIn("2024-07-09", out)
        self.assertEqual(out, {})

    def test_hourly_days_skips_today_and_weekend(self):
        # (d) today と同じ日は入らない。土曜・日曜の日付のバーは入らない
        tz = ZoneInfo("Europe/London")
        bars = []
        for day in (13, 14, 15):  # 土曜・日曜・月曜（today）
            for h in range(24):
                t = int(dt.datetime(2024, 7, day, h, 0, tzinfo=tz).timestamp())
                bars.append((t, 160.0, 160.5, 159.5))
        out = fetch.hourly_days(_make_chart(bars), today="2024-07-15")
        self.assertEqual(out, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
