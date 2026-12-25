import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import analyze as A  # noqa: E402
from sample import synth  # noqa: E402


def closes_of(rows):
    return [r[0] for r in rows], [r[1] for r in rows]


class Basics(unittest.TestCase):
    def test_classify_boundaries(self):
        self.assertEqual(A.classify(0.5, 0.5), "U")
        self.assertEqual(A.classify(0.4999, 0.5), "S")
        self.assertEqual(A.classify(-0.5, 0.5), "D")
        self.assertEqual(A.classify(0.0, 0.5), "S")
        self.assertEqual(A.classify(0.3000000001, 0.3), "U")

    def test_count_patterns_by_hand(self):
        s = list("UUDUUSUU")
        # k=2: 並び→翌日。UU→D, UD→U, DU→U, UU→S, US→U, SU→U
        c, base = A.count_patterns(s, 2, 0, len(s))
        self.assertEqual(c["UU"], [0, 1, 1])      # U:0, S:1, D:1
        self.assertEqual(c["UD"], [1, 0, 0])
        self.assertEqual(c["DU"], [1, 0, 0])
        self.assertEqual(c["US"], [1, 0, 0])
        self.assertEqual(c["SU"], [1, 0, 0])
        self.assertEqual(base, [4, 1, 1])

    def test_wilson_known(self):
        lo, hi = A.wilson(50, 100)
        self.assertAlmostEqual(lo, 0.4038, places=3)
        self.assertAlmostEqual(hi, 0.5962, places=3)


class Statistics(unittest.TestCase):
    def test_random_walk_rarely_flagged(self):
        flagged = {"dir": 0, "vol": 0}
        total = 0
        for seed in range(12):
            _, cl = closes_of(synth(5000, seed))
            for thr in A.THRESHOLDS:
                s = A.make_states(cl, thr)
                split = int(len(s) * A.TRAIN_RATIO)
                for k in range(1, A.KMAX + 1):
                    total += 1
                    for kind in A.KINDS:
                        v = A.verdict(s, k, split, "".join(s[-k:]), kind)
                        flagged[kind] += v["code"] == "edge"
        self.assertEqual(total, 144)
        # 方向の偏りは、乱数ではほぼ出ない
        self.assertLessEqual(flagged["dir"], 3, f"方向: 乱数で{flagged['dir']}/{total}件が優位性あり")
        # 荒れ度（小さい日のあとは小さい日が続く）は、変動の集中を仕込んだ乱数では実在する
        self.assertGreaterEqual(flagged["vol"], 20, f"荒れ度: {flagged['vol']}/{total}")

    def test_planted_effect_is_detected(self):
        found = 0
        for seed in range(5):
            rows = synth(7000, seed, planted=True)
            _, cl = closes_of(rows)
            # 最後の2日を「+0.5円以上の上昇」にそろえる（現在の並び=UU）
            cl[-1] = cl[-2] + 0.8
            cl[-2] = cl[-3] + 0.8
            s = A.make_states(cl, 0.5)
            split = int(len(s) * A.TRAIN_RATIO)
            v = A.verdict(s, 2, split, "UU", "dir")
            if v["code"] == "edge" and v["lean"] == "上寄り":
                found += 1
        self.assertGreaterEqual(found, 4, f"仕込んだ偏りの検出 {found}/5")

    def test_no_lookahead_in_walkforward(self):
        _, cl = closes_of(synth(4000, 3))
        s = A.make_states(cl, 0.5)
        split = int(len(s) * 0.7)
        base = A.walk_preds(s, 2, split)
        s2 = s[:-200] + list(reversed(s[-200:]))     # 末尾200日を書き換える
        alt = A.walk_preds(s2, 2, split)
        n_same = len(s) - 200 - split
        self.assertGreater(n_same, 100)
        for a, b in zip(base[:n_same], alt[:n_same]):
            for key in ("dir_pred", "dir_conf", "dir_base", "vol_pred", "vol_conf", "vol_base"):
                self.assertEqual(a[key], b[key])

    def test_walk_summary_consistent(self):
        _, cl = closes_of(synth(4000, 4))
        s = A.make_states(cl, 0.5)
        preds = A.walk_preds(s, 3, int(len(s) * 0.7))
        w = A.walk_summary(preds)
        d, v = w["dir"], w["vol"]
        self.assertEqual(d["n"], sum(p["actual"] != "S" for p in preds))
        self.assertEqual(v["n"], len(preds))
        for blk in (d, v):
            self.assertTrue(0 <= blk["model"] <= 1 and 0 <= blk["base"] <= 1)
        # 乱数の方向は、基準を大きく上回れない
        self.assertLess(d["model"] - d["base"], 0.03)


class Log(unittest.TestCase):
    def test_log_resolution(self):
        dates, cl = closes_of(synth(1000, 5))
        log = A.add_today([], dates[:-1], cl[:-1])
        self.assertEqual(len(log), len(A.THRESHOLDS) * A.KMAX)
        self.assertTrue(all(e["actual"] is None for e in log))
        log = A.resolve_log(log, dates, cl)          # 1日進んだデータで答え合わせ
        for e in log:
            real = A.classify(cl[-1] - cl[-2], e["thr"])
            self.assertEqual(e["actual"], real)
            if real == "S":
                self.assertIsNone(e["dir_hit"])          # 動かなかった日は方向の採点対象外
            else:
                self.assertEqual(e["dir_hit"], e["dir_pred"] == real)
            self.assertEqual(e["vol_hit"], e["vol_pred"] == ("S" if real == "S" else "M"))
            self.assertEqual(e["target_date"], dates[-1])
        n0 = len(log)
        log = A.add_today(log, dates, cl)
        log = A.add_today(log, dates, cl)            # 二重に追加されない
        self.assertEqual(len(log), n0 + len(A.THRESHOLDS) * A.KMAX)

    def test_resolve_log_rechecks_recent_and_keeps_old(self):
        import bigmove as B
        n = B.RECHECK_DAYS + 5
        dates = [f"2026-05-{i + 1:02d}" for i in range(n)]
        c1 = [100.0] * n
        log = [
            {"date": dates[0], "thr": 0.5, "k": 1, "actual": None,
             "dir_pred": "U", "dir_base": "U", "vol_pred": "M", "vol_base": "S"},
            {"date": dates[n - 2], "thr": 0.5, "k": 1, "actual": None,
             "dir_pred": "U", "dir_base": "D", "vol_pred": "M", "vol_base": "S"},
        ]
        A.resolve_log(log, dates, c1)
        self.assertEqual((log[0]["actual"], log[0]["diff"], log[0]["dir_hit"], log[0]["vol_hit"]), ("S", 0.0, None, False))
        self.assertEqual((log[1]["actual"], log[1]["diff"], log[1]["dir_hit"], log[1]["vol_hit"]), ("S", 0.0, None, False))

        c2 = list(c1)
        c2[1] = 100.8
        c2[n - 1] = 100.8
        A.resolve_log(log, dates, c2)
        # RECHECK_DAYS より古い記録は変わらない
        self.assertEqual((log[0]["actual"], log[0]["target_date"], log[0]["diff"]), ("S", dates[1], 0.0))
        self.assertIsNone(log[0]["dir_hit"])
        self.assertFalse(log[0]["vol_hit"])
        # 直近の記録は確定した終値で直る
        self.assertEqual((log[1]["actual"], log[1]["target_date"], log[1]["diff"]), ("U", dates[n - 1], 0.8))
        self.assertTrue(log[1]["dir_hit"])
        self.assertFalse(log[1]["dir_base_hit"])
        self.assertTrue(log[1]["vol_hit"])
        self.assertFalse(log[1]["vol_base_hit"])
        self.assertEqual((log[1]["dir_pred"], log[1]["vol_pred"]), ("U", "M"))

    def test_analyze_output_shape(self):
        dates, cl = closes_of(synth(3000, 6))
        res = A.analyze(dates, cl, [], "sample", True)
        self.assertEqual(res["meta"]["n_days"], 3000)
        for t in res["meta"]["thresholds"]:
            blk = res["thr"][t]
            for k in "1234":
                now = blk["now"][k]
                self.assertEqual(len(now["pattern"]), int(k))
                tot = sum(now["all"][o]["p"] for o in "USD")
                self.assertAlmostEqual(tot, 1.0, delta=0.001)
                for kind in A.KINDS:
                    self.assertIn(now[kind]["verdict"]["code"], ("edge", "chance", "short"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
