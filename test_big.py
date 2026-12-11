import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bigmove as B  # noqa: E402
import statements as S  # noqa: E402
from sample import synth  # noqa: E402


def level_of(text):
    return S.score(S.minister_sentences(S.html_to_text(text)))


class StatementTests(unittest.TestCase):
    def test_reporter_questions_are_ignored(self):
        t = "<p>問)為替介入について、断固たる措置を取るべきではないですか。</p><p>答)為替は水準ではなく、安定が重要です。</p>"
        lv, hits = level_of(t)
        self.assertEqual(lv, 1)
        self.assertEqual(hits, [])

    def test_levels(self):
        cases = [
            ("<p>答)為替について、あらゆる選択肢を排除せず適切に対応します。</p>", 3),
            ("<p>答)為替の過度な変動は望ましくありません。</p>", 3),
            ("<p>答)為替の動きは高い緊張感を持って注視しています。</p>", 2),
            ("<p>答)為替について断固たる措置を取ります。</p>", 4),
            ("<p>答)為替介入の有無についてはコメントを差し控えます。</p>", 1),
            ("<p>答)為替は市場で決まるものです。</p>", 1),
            ("<p>答)来年度予算について、あらゆる選択肢を排除しません。</p>", 0),   # 為替の話題ではない
            ("<p>答)本日は特にありません。</p>", 0),
        ]
        for text, want in cases:
            self.assertEqual(level_of(text)[0], want, text)

    def test_opening_statement_counts_and_multiline_answers(self):
        t = ("<h2>【冒頭発言】</h2><p>為替市場の過度な変動を注視しています。</p>"
             "<h2>【質疑応答】</h2><p>問)ドル円が上がっていますが。</p>"
             "<p>答)為替について</p><p>投機的な動きには、あらゆる選択肢を排除せず対応します。</p>")
        lv, hits = level_of(t)
        self.assertEqual(lv, 3)
        self.assertIn("過度な変動", hits)

    def test_reporter_lines_after_answer_are_not_scored(self):
        t = "<p>答)ご質問の件は承知しました。</p><p>問)為替で断固たる措置は。</p><p>答)コメントしません。</p>"
        self.assertEqual(level_of(t)[0], 0)

    def test_list_links(self):
        # 実際の一覧と同じ形: リンクの文字は日付だけで、タイトルはその後ろ。空文字のリンクや副大臣は除く
        h = ('<h2>大臣</h2><a href="https://www.mof.go.jp/public_relations/conference/my20250522.html"></a>'
             '<ul><li><a href="https://www.mof.go.jp/public_relations/conference/my20261030.html">10月30日</a> 片山財務大臣兼内閣府特命担当大臣閣議後記者会見の概要</li>'
             '<li><a href="https://www.mof.go.jp/public_relations/conference/my20261027.html">10月27日</a><span>片山財務大臣兼内閣府特命担当大臣記者会見の概要</span></li>'
             '<li><a href="/public_relations/conference/my20250912a.html">9月12日</a>加藤財務大臣兼内閣府特命担当大臣記者会見の概要</li></ul>'
             '<h2>副大臣</h2><ul><li><a href="my20261023.html">10月23日</a> 中谷副大臣、舞立副大臣就任記者会見の概要</li></ul>')
        got = S.list_links(h)
        self.assertEqual([d for d, _, _ in got], ["2026-10-30", "2026-10-27", "2025-09-12"])
        self.assertTrue(got[0][2].endswith("my20261030.html"))
        self.assertTrue(got[2][2].startswith("https://www.mof.go.jp/public_relations/conference/my20250912a"))

    def test_months_back(self):
        import datetime as dt
        self.assertEqual(S.months_back(dt.date(2027, 1, 5), 2), ["202701", "202612"])


class BigMoveTests(unittest.TestCase):
    def test_events_by_hand(self):
        c = [100.0, 100.4, 101.5, 101.6, 100.0, 100.0]
        h = [None, 100.9, 101.9, 101.7, 101.6, 100.1]
        l = [None, 100.0, 100.8, 100.9, 99.9, 99.9]
        ev = B.events(c, h, l)
        self.assertEqual(ev["A"][:5], [False, True, False, True, False])   # 翌日の終値が±1円以上
        self.assertIsNone(ev["A"][5])
        self.assertEqual(ev["B"][0], False)        # 日中値幅 0.9
        self.assertEqual(ev["B"][1], True)         # 日中値幅 1.1
        self.assertEqual(ev["B"][3], True)         # 日中値幅 1.7
        self.assertEqual(ev["C"][0], True)         # 3日後 101.6 - 100.0
        self.assertEqual(ev["C"][1], False)        # |100.0-100.4| = 0.4 → 4日目は100.0
        self.assertIsNone(ev["C"][3])

    def test_tier_rules(self):
        self.assertEqual(B.tier_of(False, 4, True, 2, True)[0], 0)      # 検証がなければ、発言が強くても通常
        self.assertEqual(B.tier_of(True, 0, False, 2, True)[0], 1)
        self.assertEqual(B.tier_of(True, 3, False, 1, False)[0], 2)
        self.assertEqual(B.tier_of(True, 0, True, 1, True)[0], 2)
        self.assertEqual(B.tier_of(True, 3, True, 2, True)[0], 3)
        self.assertEqual(B.tier_of(True, 3, True, 2, False)[0], 2)      # ボラが上昇中でなければ、ビッグチャンスにしない

    def test_features_no_lookahead(self):
        rnd = random.Random(3)
        c = [100 + sum(rnd.gauss(0, 0.5) for _ in range(i)) * 0.05 for i in range(600)]
        v5, v20, zone = B.features(c)
        c2 = c[:400] + [x + 50 for x in c[400:]]      # 400日目以降を書き換える
        w5, w20, wz = B.features(c2)
        for i in range(400):
            self.assertEqual((v5[i], v20[i], zone[i]), (w5[i], w20[i], wz[i]))

    def test_iid_data_rarely_flagged(self):
        """変動の集中がない乱数では、状態による偏りはほとんど「優位性あり」にならない。"""
        flagged = total = 0
        for seed in range(6):
            rnd = random.Random(seed)
            c, h, l, p = [], [], [], 110.0
            for _ in range(5000):
                p += rnd.gauss(0, 0.6)
                c.append(p)
                h.append(p + 0.3)
                l.append(p - 0.3)
            v5, v20, zone = B.features(c)
            ev = B.events(c, h, l)
            valid = [i for i in range(len(c)) if v5[i] is not None and zone[i] is not None]
            split = valid[int(len(valid) * 0.7)]
            cuts = B.cuts_from(v5, valid[0], split)
            idx = [i for i in valid if B.cell_of(i, v5, zone, cuts) is not None]
            for vc in range(3):
                for z in (False, True):
                    for k in B.DEFS:
                        v = B.verdict_cell(idx, (vc, z), k, v5, zone, ev, cuts, split)
                        total += 1
                        flagged += v["code"] == "edge"
        self.assertEqual(total, 108)
        self.assertLessEqual(flagged, 3, f"{flagged}/{total}")

    def test_clustered_vol_is_detected(self):
        rows = synth(5600, 7)
        c = [r[1] for r in rows]
        h = [x + 0.2 for x in c]
        l = [x - 0.2 for x in c]
        d = [r[0] for r in rows]
        big = B.analyze_big(d, c, h, l, 0, [])
        self.assertTrue(big["available"])
        # 変動の集中があるので、ボラが高い状態では大きく動きやすいと判定される
        v5, _, zone = B.features(c)
        valid = [i for i in range(len(c)) if v5[i] is not None and zone[i] is not None]
        split = valid[int(len(valid) * 0.7)]
        cuts = B.cuts_from(v5, valid[0], split)
        idx = [i for i in valid if B.cell_of(i, v5, zone, cuts) is not None]
        ev = B.events(c, h, l)
        v = B.verdict_cell(idx, (2, False), "A", v5, zone, ev, cuts, split)
        self.assertEqual(v["code"], "edge")
        self.assertGreater(v["ratio"], 1.3)

    def test_log_resolution_and_refresh(self):
        d = [f"2026-01-{i:02d}" for i in range(1, 11)]
        c = [100, 100, 100, 100, 101.2, 101.2, 101.2, 101.2, 101.2, 101.2]
        h = l = [None] * 10
        big = {"available": True, "tier": 2, "level": 3, "state": {"vol": "高", "zone": True}}
        log = B.update_log([], d[:4], c[:4], h[:4], l[:4], big)            # 4日目まで
        self.assertEqual(len(log), 1)
        self.assertIsNone(log[0]["A"])
        big2 = dict(big, tier=3, level=4)
        log = B.update_log(log, d[:4], c[:4], h[:4], l[:4], big2)          # 同じ日に、新しい発言を反映
        self.assertEqual((len(log), log[0]["tier"], log[0]["level"]), (1, 3, 4))
        log = B.update_log(log, d[:5], c[:5], h[:5], l[:5], big)           # 翌日の結果が出る
        self.assertTrue(log[0]["A"])                                       # 100 → 101.2
        self.assertEqual(log[0]["tier"], 3)                                # 結果が出たあとは書き換えない
        self.assertIsNone(log[0]["B"])                                     # 高安なし
        self.assertEqual(len(log), 2)
        log = B.update_log(log, d, c, h, l, big)
        self.assertTrue(log[0]["C"])                                       # 3日後 101.2
        s = B.record_summary(log, {"A": 0.1, "B": None, "C": 0.3})
        self.assertEqual(s["tiers"]["3"]["days"], 1)


class HeadlineTests(unittest.TestCase):
    def test_sign_states_and_counts(self):
        c = [100, 101, 102, 101, 102, 103]
        s = B.sign_states(c)
        self.assertEqual(s, ["U", "U", "D", "U", "U"])
        cnt, up, tot = B.count_sign(s, 2, 0, len(s))
        self.assertEqual(cnt, {"UU": [0, 1], "UD": [1, 0], "DU": [1, 0]})   # UU→D, UD→U, DU→U
        self.assertEqual((up, tot), (2, 3))

    def test_ensemble_shrinks_toward_base(self):
        cnts = {1: {"U": [10, 0]}, 2: {}, 3: {}, 4: {}}
        p, comps = B.ensemble(cnts, 0.5, ["D", "D", "D", "U"])
        self.assertAlmostEqual(comps[0]["p"], (10 + 50) / 110, places=4)    # 10回中10回上がっても、54.5%
        self.assertAlmostEqual(p, ((10 + 50) / 110 + 1.5) / 4, places=4)

    def test_planted_direction_is_detected_and_iid_is_not(self):
        rnd = random.Random(1)
        s = []
        for _ in range(6000):
            pu = 0.65 if s[-2:] == ["U", "U"] else 0.5
            s.append("U" if rnd.random() < pu else "D")
        split = int(len(s) * 0.7)
        v = B.head_verdict(s, 2, "UU", split)
        self.assertEqual((v["code"], v["lean"]), ("edge", "U"))
        flagged = total = 0
        for seed in range(6):
            r = random.Random(100 + seed)
            s = ["U" if r.random() < 0.5 else "D" for _ in range(5000)]
            split = int(len(s) * 0.7)
            for k in B.HEAD_K:
                for i in range(2 ** k):
                    pat = format(i, f"0{k}b").replace("0", "U").replace("1", "D")
                    total += 1
                    flagged += B.head_verdict(s, k, pat, split)["code"] == "edge"
        self.assertEqual(total, 180)
        self.assertLessEqual(flagged, 3, f"{flagged}/{total}")

    def test_walk_has_no_lookahead(self):
        r = random.Random(5)
        s = ["U" if r.random() < 0.5 else "D" for _ in range(1500)]
        s2 = s[:1400] + ["U" if x == "D" else "D" for x in s[1400:]]      # 最後の100日だけ反転
        a = B.head_walk(s, 1000)
        b = B.head_walk(s2, 1000)
        self.assertEqual(len(a), len(b))
        self.assertEqual(a[:395], b[:395])                                  # 1400日目より前の予測は、変わらない
        self.assertNotEqual(a[-1], b[-1])

    def test_walk_summary(self):
        rows = [(0.55, True), (0.55, False), (0.50, True), (0.45, False), (0.45, False)]
        w = B.head_walk_summary(rows)
        self.assertEqual(w["n"], 5)
        self.assertAlmostEqual(w["hit"], 4 / 5)          # 0.55→上(○)、0.55→上(×)、0.50→上(○)、0.45→下(○)、0.45→下(○)
        self.assertEqual(w["lean_up"], {"n": 2, "up": 0.5})
        self.assertEqual(w["flat"]["n"], 1)
        self.assertEqual(w["lean_down"], {"n": 2, "up": 0.0})

    def test_magnitude_by_hand(self):
        c = [100.0 + 0.1 * i for i in range(200)]       # 毎日+0.1円、3日で+0.3円
        m = B.magnitude(c, list(range(0, 150)))
        self.assertAlmostEqual(m["next"]["median"], 0.1, places=3)
        self.assertAlmostEqual(m["d3"]["median"], 0.3, places=3)
        self.assertIsNone(B.magnitude(c, [1, 2, 3])["next"])      # 件数が少ないときは出さない

    def test_headline_log_resolution(self):
        d = [f"2026-02-{i:02d}" for i in range(1, 8)]
        c = [100, 100, 101, 100, 100, 100, 100]
        big = {"available": True, "tier": 0, "level": 0, "state": {"vol": "低", "zone": False},
               "headline": {"dir": "U", "p_up": 0.53}}
        n = lambda m: [None] * m  # noqa: E731
        log = B.update_log([], d[:2], c[:2], n(2), n(2), big)                  # 2/2 の予想: 上
        log = B.update_log(log, d[:3], c[:3], n(3), n(3), big)                 # 2/3 に 100→101 で上昇 → 的中
        self.assertTrue(log[0]["hres"])
        self.assertEqual(log[0]["hdiff"], 1.0)
        big_d = dict(big, headline={"dir": "D", "p_up": 0.47})
        log = B.update_log(log, d[:4], c[:4], n(4), n(4), big_d)               # 2/4 に 101→100 で下落 → 2/3 の「上」は外れ
        self.assertFalse(log[1]["hres"])
        self.assertEqual(log[2]["hd"], "D")
        log = B.update_log(log, d[:5], c[:5], n(5), n(5), big)                 # 2/5 は横ばい → 「下」は的中扱い
        self.assertTrue(log[2]["hres"])
        r = B.record_head(log)
        self.assertEqual((r["all"]["n"], r["all"]["hit"]), (3, 2))
        self.assertEqual(r["all"]["always_up"], 1)

if __name__ == "__main__":
    unittest.main(verbosity=2)
