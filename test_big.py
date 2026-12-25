import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bigmove as B  # noqa: E402
import learn as LN  # noqa: E402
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

    def test_fx_words_and_intervention_denial(self):
        # カタカナ直後のドル・レートや、デジタル通貨・暗号通貨には反応しない
        for text in (
            "<p>答)コーポレートガバナンスを注視しています。</p>",
            "<p>答)高いハードルがあり、強い懸念があります。</p>",
            "<p>答)ミドル層の動向を注視しています。</p>",
            "<p>答)デジタル通貨の動向を注視しています。</p>",
            "<p>答)暗号通貨の投機的な動きに懸念があります。</p>",
        ):
            self.assertEqual(level_of(text)[0], 0, text)
        # 為替に関わる語は今までどおり反応する
        for text, want in (
            ("<p>答)ドル円の動きを注視しています。</p>", 2),
            ("<p>答)米ドルの動向を注視しています。</p>", 2),
            ("<p>答)1ドルの水準を注視しています。</p>", 2),
            ("<p>答)為替レートを注視しています。</p>", 2),
            ("<p>答)レートチェックを実施しました。</p>", 4),
            ("<p>答)通貨の急激な動きを注視しています。</p>", 2),
        ):
            self.assertEqual(level_of(text)[0], want, text)
        # 介入の実施を否定する文では4にしない（為替への言及の1は付いてよい）
        for text in (
            "<p>答)為替介入を行った事実はございません。</p>",
            "<p>答)介入を実施したことはありません。</p>",
            "<p>答)介入を実施しておりません。</p>",
            "<p>答)介入は行っていません。</p>",
        ):
            lv, hits = level_of(text)
            self.assertLessEqual(lv, 1, text)
            self.assertNotIn("介入の実施", hits, text)
        # 実施した文は今までどおり4
        for text in (
            "<p>答)為替介入を実施しました。</p>",
            "<p>答)介入を行いました。</p>",
        ):
            lv, hits = level_of(text)
            self.assertEqual(lv, 4, text)
            self.assertIn("介入の実施", hits, text)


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

    def test_update_log_keeps_first_entry_and_updates_tier_level(self):
        d = ["2026-01-05"]
        c, h, l = [100.0], [None], [None]
        en1 = {"s": "U", "m": "limit", "e": 99.8, "x": 99.3, "t": None, "d": "go"}
        en2 = {"s": "U", "m": "limit", "e": 99.8, "x": 99.3, "t": None, "d": "wait"}
        big1 = {"available": True, "tier": 1, "level": 1, "state": {"vol": "中", "zone": False}, "entry": {"log_row": en1}}
        big2 = {"available": True, "tier": 2, "level": 3, "state": {"vol": "中", "zone": False}, "entry": {"log_row": en2}}
        log = B.update_log([], d, c, h, l, big1)
        log = B.update_log(log, d, c, h, l, big2)
        self.assertEqual(len(log), 1)
        self.assertEqual(log[0]["en"], en1)
        self.assertEqual((log[0]["tier"], log[0]["level"]), (2, 3))

    def test_recheckable_boundaries(self):
        self.assertEqual(B.RECHECK_DAYS, 10)
        n = 15
        self.assertFalse(B.recheckable(3, n))
        self.assertTrue(B.recheckable(4, n))
        self.assertTrue(B.recheckable(13, n))
        self.assertFalse(B.recheckable(14, n))

    def test_update_log_rechecks_recent_and_keeps_old_and_none_hl(self):
        n = B.RECHECK_DAYS + 5
        d = [f"2026-05-{i + 1:02d}" for i in range(n)]
        c1 = [100.0] * n
        h1 = [100.4] * n
        l1 = [99.7] * n
        hl_pred = {"h": [100.2, 100.5, 100.9], "l": [99.1, 99.5, 99.8]}
        en_pred = {"s": "U", "m": "limit", "e": 99.5, "x": 99.0, "t": None, "d": "go"}
        old_i, mid_i, rec_i = 0, 2, n - 4
        # n=15 のとき n - RECHECK_DAYS = 5。old_i=0 は対象外、
        # mid_i=2 は翌日(3)が対象外で3日後(5)だけ C の対象、rec_i=11 はすべて対象。
        log = [
            {"date": d[old_i], "tier": 1, "level": 1, "vol": "中", "zone": False,
             "hd": "U", "hp": 0.55, "hl": dict(hl_pred), "en": dict(en_pred), "A": None, "B": None, "C": None},
            {"date": d[mid_i], "tier": 1, "level": 1, "vol": "中", "zone": False,
             "hd": "U", "hp": 0.55, "hl": dict(hl_pred), "en": dict(en_pred), "A": None, "B": None, "C": None},
            {"date": d[rec_i], "tier": 2, "level": 2, "vol": "高", "zone": True,
             "hd": "U", "hp": 0.56, "hl": dict(hl_pred), "en": dict(en_pred), "A": None, "B": None, "C": None},
        ]
        # 1) 仮の終値・高値・安値で答え合わせ
        B.update_log(log, d, c1, h1, l1, {"available": False})
        for row in log:
            self.assertFalse(row["A"])
            self.assertFalse(row["B"])
            self.assertFalse(row["C"])
            self.assertEqual(row["hdiff"], 0.0)
            self.assertFalse(row["hres"])
            self.assertEqual(row["hlr"], {"H": 100.4, "L": 99.7})

        # 2) 確定した値で呼び直す
        c2, h2, l2 = list(c1), list(h1), list(l1)
        c2[old_i + 1], h2[old_i + 1], l2[old_i + 1] = 102.0, 102.5, 99.0
        c2[old_i + 3], h2[old_i + 3], l2[old_i + 3] = 102.0, 102.5, 99.0
        c2[mid_i + 3] = 102.0
        c2[rec_i + 1], h2[rec_i + 1], l2[rec_i + 1] = 101.5, 101.8, 100.2
        c2[rec_i + 3] = 101.8
        B.update_log(log, d, c2, h2, l2, {"available": False})

        # RECHECK_DAYS より古い記録は変わらない
        self.assertFalse(log[0]["A"])
        self.assertFalse(log[0]["B"])
        self.assertFalse(log[0]["C"])
        self.assertEqual(log[0]["hdiff"], 0.0)
        self.assertFalse(log[0]["hres"])
        self.assertEqual(log[0]["hlr"], {"H": 100.4, "L": 99.7})

        # mid_i は翌日分は変わらないが、3日後が直近の C だけ直る
        self.assertFalse(log[1]["A"])
        self.assertFalse(log[1]["B"])
        self.assertTrue(log[1]["C"])
        self.assertEqual(log[1]["hdiff"], 0.0)
        self.assertFalse(log[1]["hres"])
        self.assertEqual(log[1]["hlr"], {"H": 100.4, "L": 99.7})

        # 直近の記録は答え合わせが直り、予想の側は変わらない
        self.assertTrue(log[2]["A"])
        self.assertTrue(log[2]["B"])
        self.assertTrue(log[2]["C"])
        self.assertEqual(log[2]["hdiff"], 1.5)
        self.assertTrue(log[2]["hres"])
        self.assertEqual(log[2]["hlr"], {"H": 101.8, "L": 100.2})
        self.assertEqual((log[2]["tier"], log[2]["level"], log[2]["hd"], log[2]["hp"]), (2, 2, "U", 0.56))
        self.assertEqual(log[2]["hl"], hl_pred)
        self.assertEqual(log[2]["en"], en_pred)

        # 3) 高値・安値が None で呼び直しても、前の B・hlr は消えない
        h3, l3 = list(h2), list(l2)
        h3[rec_i + 1] = None
        l3[rec_i + 1] = None
        B.update_log(log, d, c2, h3, l3, {"available": False})
        self.assertTrue(log[2]["B"])
        self.assertEqual(log[2]["hlr"], {"H": 101.8, "L": 100.2})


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

class TwoDayAndLiveTests(unittest.TestCase):
    def test_live_probability(self):
        self.assertAlmostEqual(B.live_probability(0.49, 150.8, 150.0, 0.0, 0.6), 0.49)    # 時間が経っていなければ、統計のまま
        a = B.live_probability(0.49, 150.3, 150.0, 0.5, 0.6)
        b = B.live_probability(0.49, 150.6, 150.0, 0.5, 0.6)
        self.assertTrue(0.49 < a < b < 1)                                                 # 上がっているほど、上で終わる確率が高い
        self.assertGreater(B.live_probability(0.49, 150.5, 150.0, 0.9, 0.6), a)           # 残り時間が少ないほど、確定に近い
        self.assertLessEqual(B.live_probability(0.5, 160.0, 150.0, 1.0, 0.6), 0.98)       # 100%にはしない
        self.assertLess(B.live_probability(0.5, 140.0, 150.0, 1.0, 0.6), 0.5)
        self.assertEqual(B.live_probability(0.47, 151.0, 150.0, 0.5, 0.0), 0.47)          # 値動きの大きさが分からなければ、統計のまま

    def test_two_day_paths(self):
        cnts = {1: {"U": [60, 40]}, 2: {}, 3: {}, 4: {}}
        r = B.two_day(cnts, 0.5, ["D", "U"], 0.55)
        self.assertAlmostEqual(sum(x["p"] for x in r["paths"]), 1.0, delta=0.001)
        self.assertAlmostEqual(r["p_up"], 0.55 * r["given_up"] + 0.45 * r["given_down"], places=3)
        self.assertGreater(r["given_up"], r["given_down"])     # 「上」の後に上が多い履歴を入れてあるので

    def test_hl_offsets_and_block(self):
        c = [100.0] * 60
        h = [None] + [100.0 + 0.01 * i for i in range(1, 60)]     # 高値の差: 0.01〜0.59
        l = [None] + [100.0 - 0.01 * i for i in range(1, 60)]
        pr = B.hl_offsets(c, h, l, list(range(0, 59)), 1)
        self.assertEqual(len(pr), 59)
        self.assertAlmostEqual(pr[0][0], 0.01)
        blk = B.hl_block(pr, 150.0)
        self.assertAlmostEqual(blk["high"]["mid"], 150.0 + 0.30, delta=0.011)
        self.assertTrue(blk["high"]["lo"] < blk["high"]["mid"] < blk["high"]["hi"])
        self.assertLess(blk["low"]["lo"], blk["low"]["hi"])
        self.assertIsNone(B.hl_block(pr[:10], 150.0))                       # 件数が少なければ出さない

    def test_hl_block_with_live_extremes(self):
        c0 = 150.0
        pr = [(0.1 * k, -0.1 * k) for k in range(1, 61)]                    # 高値+0.1〜+6.0、安値-0.1〜-6.0
        blk = B.hl_block(pr, c0, (c0 + 3.0, c0 - 0.5))                      # ここまでで、すでに+3.0円まで上がった
        self.assertGreaterEqual(blk["high"]["lo"], c0 + 3.0 - 1e-9)         # 高値の予想は、ここまでの高値より下にならない
        self.assertLessEqual(blk["low"]["hi"], c0 - 0.5 + 1e-9)
        self.assertEqual(blk["n"], 31)                                      # +3.0以上の31件だけを条件にした

    def test_hl_coverage_is_calibrated_for_stationary_data(self):
        rnd = random.Random(9)
        c = [100.0]
        for _ in range(4000):
            c.append(c[-1] + rnd.gauss(0, 0.5))
        h = [None] + [max(c[i - 1], c[i]) + abs(rnd.gauss(0, 0.2)) for i in range(1, len(c))]
        l = [None] + [min(c[i - 1], c[i]) - abs(rnd.gauss(0, 0.2)) for i in range(1, len(c))]
        v5, _, zone = B.features(c)
        valid = [i for i in range(len(c)) if v5[i] is not None and zone[i] is not None]
        split = valid[int(len(valid) * 0.7)]
        cuts = B.cuts_from(v5, valid[0], split)
        idx = [i for i in valid if B.cell_of(i, v5, zone, cuts) is not None]
        cov = B.hl_coverage(c, h, l, idx, v5, zone, cuts, split, 1)
        self.assertIsNotNone(cov)
        for k in ("high_in80", "low_in80"):
            self.assertTrue(0.72 <= cov[k] <= 0.88, (k, cov[k]))
        for k in ("high_above_mid", "low_below_mid"):
            self.assertTrue(0.42 <= cov[k] <= 0.58, (k, cov[k]))

    def test_live_usable(self):
        import datetime as dt
        now = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
        ok = {"ok": True, "date": "2026-12-14", "time": "2026-12-14T07:10:00Z", "price": 150}
        self.assertEqual(B.live_usable(ok, "2026-12-11", now), ok)
        self.assertIsNone(B.live_usable(ok, "2026-12-14", now))                              # すでに確定した日は使わない
        self.assertIsNone(B.live_usable(dict(ok, time="2026-12-14T00:00:00Z"), "2026-12-11", now))   # 古すぎる
        self.assertIsNone(B.live_usable({"ok": False}, "2026-12-11", now))
        self.assertIsNone(B.live_usable(None, "2026-12-11", now))

    def test_log_uses_stat_prediction_not_live(self):
        d = [f"2026-03-{i:02d}" for i in range(1, 4)]
        c = [100, 100, 101]
        big = {"available": True, "tier": 0, "level": 0, "state": {"vol": "低", "zone": False},
               "headline": {"dir": "U", "p_up": 0.9, "dir_stat": "D", "p_up_stat": 0.48}}
        log = B.update_log([], d[:2], c[:2], [None] * 2, [None] * 2, big)
        self.assertEqual((log[0]["hd"], log[0]["hp"]), ("D", 0.48))      # 記録は、現在値を使わない統計の予想


class FetchLiveTests(unittest.TestCase):
    def test_live_range_uses_london_day_bars(self):
        import datetime as dt
        import fetch

        def ts(d, h, m=0):
            return int(dt.datetime(2026, 12, d, h, m, tzinfo=dt.timezone.utc).timestamp())

        def data(bars):
            return {"timestamp": [b[0] for b in bars],
                    "indicators": {"quote": [{"high": [b[1] for b in bars], "low": [b[2] for b in bars]}]}}

        def live(time, price, high, low):
            return {"ok": True, "date": "2026-12-22", "price": price, "high": high, "low": low, "time": time}
        bars = [(ts(21, 23), 162.5, 160.0),                # 前日の最後の1時間は使わない
                (ts(22, 0), 161.80, 161.60), (ts(22, 9), 161.70, 161.36), (ts(22, 12), None, None),
                (ts(22, 13), 190.0, 161.0),                # ありえない幅は使わない
                (ts(22, 22), 161.66, 161.60), (ts(22, 23, 20), 161.65, 161.58)]
        lv = live("2026-12-22T23:20:32Z", 161.62, 161.655, 161.577)       # 数え直されて狭くなった値
        fetch.fix_live_range(lv, data(bars), 15.0)
        self.assertEqual((lv["high"], lv["low"]), (161.80, 161.36))
        lv = live("2026-12-22T00:10:00Z", 161.85, 162.5, 160.0)           # 前日の値が混ざった高値・安値
        fetch.fix_live_range(lv, data(bars[:2]), 15.0)
        self.assertEqual((lv["high"], lv["low"]), (161.85, 161.60))       # 現在値は必ず範囲に入る
        for old in ([], bars[:3]):                                        # 1時間足がない・古いときは、元のまま
            lv = live("2026-12-22T23:20:32Z", 161.62, 161.655, 161.577)
            fetch.fix_live_range(lv, data(old), 15.0)
            self.assertEqual((lv["high"], lv["low"]), (161.655, 161.577))
        empty = {}
        fetch.fix_live_range(empty, data(bars), 15.0)
        self.assertEqual(empty, {})

    def test_fix_live_range_sets_hour_range(self):
        import datetime as dt
        import fetch

        def ts(d, h, m=0):
            return int(dt.datetime(2026, 12, d, h, m, tzinfo=dt.timezone.utc).timestamp())

        def data(bars):
            return {"timestamp": [b[0] for b in bars],
                    "indicators": {"quote": [{"high": [b[1] for b in bars], "low": [b[2] for b in bars]}]}}

        def live(time, price, high=162.0, low=161.0):
            return {"ok": True, "date": "2026-12-22", "price": price, "high": high, "low": low, "time": time}

        # 1時間足: 現在時刻と同じ1時間（13時台）の足と現在値から hour_range を入れる
        bars_1h = [(ts(22, 12, 0), 162.20, 161.10), (ts(22, 13, 0), 161.75, 161.40)]
        lv = live("2026-12-22T13:25:00Z", 161.80)
        fetch.fix_live_range(lv, data(bars_1h), 15.0)
        self.assertEqual(lv["hour_range"], 0.4)            # max(161.75, 161.80) - min(161.40, 161.80)

        # 5分足: 同じ1時間（13時台）の複数の足をまとめて hour_range を入れる（12時台は混ぜない）
        bars_5m = [
            (ts(22, 12, 55), 162.50, 161.00),
            (ts(22, 13, 0), 161.50, 161.30),
            (ts(22, 13, 5), 161.65, 161.40),
            (ts(22, 13, 10), 161.55, 161.20),
            (ts(22, 13, 20), 161.45, 161.35),
        ]
        lv5 = live("2026-12-22T13:25:00Z", 161.70)
        fetch.fix_live_range(lv5, data(bars_5m), 15.0)
        self.assertEqual(lv5["hour_range"], 0.5)           # max(161.65, 161.70) - min(161.20, 161.70)

        # 該当する1時間の足がないとき（直前の12時台の足だけ）は hour_range を入れない
        bars_prev = [(ts(22, 12, 0), 161.70, 161.30)]
        lv_none = live("2026-12-22T13:05:00Z", 161.50)
        fetch.fix_live_range(lv_none, data(bars_prev), 15.0)
        self.assertEqual((lv_none["high"], lv_none["low"]), (161.70, 161.30))
        self.assertNotIn("hour_range", lv_none)

        # 足がない・古いときは途中で戻るので hour_range を入れない
        for old in ([], [(ts(22, 10, 0), 161.70, 161.30)]):
            lv_old = live("2026-12-22T13:25:00Z", 161.50)
            fetch.fix_live_range(lv_old, data(old), 15.0)
            self.assertNotIn("hour_range", lv_old)

    def test_hourly_days_borrows_next_day_open_when_late_bars_missing(self):
        import datetime as dt
        import fetch

        def ts(y, mo, d, h, m=0):
            return int(dt.datetime(y, mo, d, h, m, tzinfo=dt.timezone.utc).timestamp())

        def data(bars):
            return {"timestamp": [b[0] for b in bars],
                    "indicators": {"quote": [{
                        "open": [b[1] for b in bars],
                        "high": [b[2] for b in bars],
                        "low": [b[3] for b in bars],
                        "close": [b[4] for b in bars],
                    }]}}

        # 22時・23時台が欠けた木曜(2026-12-10)で、次の日(today=2026-12-11)の0時台の始値が終値になる
        thu_missing = [(ts(2026, 12, 10, h), 207.0, 207.2, 206.9, 207.067) for h in range(22)]
        fri_open_low = [(ts(2026, 12, 11, 0), 206.741, 206.9, 206.7, 206.8)]
        out = fetch.hourly_days(data(thu_missing + fri_open_low), today="2026-12-11")
        self.assertEqual(out, {"2026-12-10": [206.741, 207.2, 206.741]})

        # 置き換えた終値が高値より高いときは、高値も広がる
        fri_open_high = [(ts(2026, 12, 11, 0), 207.5, 207.6, 207.4, 207.55)]
        out_hi = fetch.hourly_days(data(thu_missing + fri_open_high), today="2026-12-11")
        self.assertEqual(out_hi, {"2026-12-10": [207.5, 207.5, 206.9]})

    def test_hourly_days_keeps_close_with_23h_or_friday_or_no_0h(self):
        import datetime as dt
        import fetch

        def ts(y, mo, d, h, m=0):
            return int(dt.datetime(y, mo, d, h, m, tzinfo=dt.timezone.utc).timestamp())

        def data(bars):
            return {"timestamp": [b[0] for b in bars],
                    "indicators": {"quote": [{
                        "open": [b[1] for b in bars],
                        "high": [b[2] for b in bars],
                        "low": [b[3] for b in bars],
                        "close": [b[4] for b in bars],
                    }]}}

        # 23時台がある日は、次の日の始値に関係なく、今と同じ
        thu_full = [(ts(2026, 12, 10, h), 207.0, 207.2, 206.9, 207.05) for h in range(24)]
        fri_open = [(ts(2026, 12, 11, 0), 209.0, 209.1, 208.9, 209.0)]
        out = fetch.hourly_days(data(thu_full + fri_open), today="2026-12-11")
        self.assertEqual(out, {"2026-12-10": [207.05, 207.2, 206.9]})

        # 金曜日は23時台がなくても置き換えない
        fri_bars = [(ts(2026, 12, 11, h), 207.0, 207.2, 206.9, 207.0) for h in range(22)]
        sat_open = [(ts(2026, 12, 12, 0), 209.0, 209.1, 208.9, 209.0)]
        out_fri = fetch.hourly_days(data(fri_bars + sat_open), today="2026-12-14")
        self.assertEqual(out_fri, {"2026-12-11": [207.0, 207.2, 206.9]})

        # 次の日の0時台の足がない、または始値がないときは、今と同じ
        thu_missing = [(ts(2026, 12, 10, h), 207.0, 207.2, 206.9, 207.067) for h in range(22)]
        fri_1h = [(ts(2026, 12, 11, 1), 206.741, 206.9, 206.7, 206.8)]
        self.assertEqual(
            fetch.hourly_days(data(thu_missing + fri_1h), today="2026-12-11"),
            {"2026-12-10": [207.067, 207.2, 206.9]},
        )
        fri_0h_no_open = [(ts(2026, 12, 11, 0), None, 206.9, 206.7, 206.8)]
        self.assertEqual(
            fetch.hourly_days(data(thu_missing + fri_0h_no_open), today="2026-12-11"),
            {"2026-12-10": [207.067, 207.2, 206.9]},
        )

    def test_hourly_days_uses_london_time_in_summer(self):
        import datetime as dt
        import fetch

        def ts(y, mo, d, h, m=0):
            return int(dt.datetime(y, mo, d, h, m, tzinfo=dt.timezone.utc).timestamp())

        def data(bars):
            return {"timestamp": [b[0] for b in bars],
                    "indicators": {"quote": [{
                        "open": [b[1] for b in bars],
                        "high": [b[2] for b in bars],
                        "low": [b[3] for b in bars],
                        "close": [b[4] for b in bars],
                    }]}}

        # 夏時間（BST = UTC+1）:
        # 水曜(2026-07-08)は UTC 22:00 がロンドン23時台 → 次の日の始値（UTC 23:00 = ロンドン7/9 0時台）で置き換えない
        wed_full = [(ts(2026, 7, 8, h), 157.4, 157.8, 157.1, 157.5) for h in range(23)]
        # 木曜(2026-07-09)はロンドン0時〜21時台まで（UTC 7/8 23:00 と 7/9 0:00〜20:00）で22時・23時台が欠けている
        thu_missing = [(ts(2026, 7, 8, 23), 159.0, 159.1, 158.8, 159.0)] + [
            (ts(2026, 7, 9, h), 159.0, 159.1, 158.8, 159.0) for h in range(21)
        ]
        # 次の日（today=2026-07-10）のロンドン0時台は UTC 2026-07-09 23:00
        fri_0h = [(ts(2026, 7, 9, 23), 159.5, 159.6, 159.4, 159.5)]
        out = fetch.hourly_days(data(wed_full + thu_missing + fri_0h), today="2026-07-10")
        self.assertEqual(out, {
            "2026-07-08": [157.5, 157.8, 157.1],
            "2026-07-09": [159.5, 159.5, 158.8],
        })

    def test_yahoo_live_parsing(self):
        import datetime as dt
        import json
        import fetch
        now = int(dt.datetime(2026, 12, 14, 6, 0, tzinfo=dt.timezone.utc).timestamp())
        fake = {"chart": {"result": [{"meta": {"gmtoffset": 0, "regularMarketTime": now, "regularMarketPrice": 156.42,
                                               "regularMarketDayHigh": 156.62, "regularMarketDayLow": 155.95},
                                      "timestamp": [now - 86400, now - 7200],
                                      "indicators": {"quote": [{"close": [156.1, 156.42], "high": [156.4, 156.62],
                                                                "low": [155.8, 155.95]}]}}]}}
        orig = fetch.http_get
        fetch.http_get = lambda url, timeout=30, tries=2: json.dumps(fake)
        try:
            fetch._yahoo_one("x")
            self.assertEqual(fetch.LIVE["price"], 156.42)
            self.assertEqual(fetch.LIVE["date"], "2026-12-14")
            self.assertAlmostEqual(fetch.LIVE["elapsed"], 0.25)
            fake["chart"]["result"][0]["meta"]["regularMarketPrice"] = 999      # 異常値は捨てる
            fetch._yahoo_one("x")
            self.assertEqual(fetch.LIVE, {})
        finally:
            fetch.http_get = orig


class FetchCleanTests(unittest.TestCase):
    def test_local_day_handles_summer_time(self):
        import datetime as dt
        import fetch
        summer = int(dt.datetime(2024, 7, 7, 23, 0, tzinfo=dt.timezone.utc).timestamp())   # ロンドン 7/8(月) 0:00
        winter = int(dt.datetime(2024, 12, 9, 0, 0, tzinfo=dt.timezone.utc).timestamp())
        self.assertEqual(fetch.local_day(summer).isoformat(), "2024-07-08")
        self.assertEqual(fetch.local_day(winter).isoformat(), "2024-12-09")

    def test_london_today(self):
        import datetime as dt
        import fetch
        self.assertEqual(fetch.london_today(dt.datetime(2026, 7, 7, 23, 5, tzinfo=dt.timezone.utc)), "2026-07-08")
        self.assertEqual(fetch.london_today(dt.datetime(2026, 12, 7, 23, 5, tzinfo=dt.timezone.utc)), "2026-12-07")

    def test_close_timing_shifts_start_of_day_values(self):
        import fetch
        # 本当の終値 100,101,...。「終値」欄に、その日の始まり（前日の終値）が入っている形
        true = [100.0 + i for i in range(12)]
        closes = [true[0] - 1] + true[:-1]
        highs = [t + 0.3 for t in true]
        lows = [t - 1.3 for t in true]
        days = [f"2025-01-{i + 1:02d}" for i in range(12)]
        opens = closes[:]
        out = fetch.fix_close_timing(days, opens, closes, highs, lows, today="2025-01-12")
        self.assertEqual(out[3:10], true[3:10])
        self.assertEqual(out[10], opens[11])          # 翌日が進行中なら、その始値
        # 終わりの値が入っているときは、変えない
        out2 = fetch.fix_close_timing(days, opens, true, highs, lows)
        self.assertEqual(out2, true)

    def test_drop_bad_removes_spikes_broken_ranges_and_holidays(self):
        import fetch
        rows = {}
        for i in range(30):
            d = f"2008-12-{i + 1:02d}"
            rows[d] = (92.0 + 0.1 * (i % 3), 92.6, 91.5)
        rows["2008-12-08"] = (109.24, 110.35, 109.11)        # 1日だけ跳ねて戻る
        rows["2008-12-20"] = (92.1, 92.6, 81.0)              # 安値だけが飛び出す
        rows["2008-12-25"] = (92.1, 92.1, 92.1)              # 休場日の板
        out = fetch.drop_bad(rows)
        self.assertNotIn("2008-12-08", out)
        self.assertEqual(out["2008-12-20"], (92.1, None, None))
        self.assertNotIn("2008-12-25", out)
        self.assertEqual(out["2008-12-09"], rows["2008-12-09"])

    def test_clean_drops_weekends(self):
        import fetch
        rows = {"2024-07-07": (160.6, 161.1, 160.3), "2024-07-08": (160.9, 161.5, 160.7)}
        self.assertEqual(list(fetch.clean(rows, today="2024-07-10")), ["2024-07-08"])

    def test_clean_uses_ref_for_hl_validation(self):
        import fetch
        rows = {
            "2024-07-08": (160.8, 160.5, 159.8, 160.1),  # 補正後終値は範囲外だが、基準値(raw)は範囲内 → 高値・安値を残す
            "2024-07-09": (160.2, 160.5, 159.8, 161.2),  # 基準値(raw)は範囲外だが、補正後終値は範囲内 → 高値・安値を残す
            "2024-07-10": (160.8, 160.5, 159.8),         # 3要素: 終値が範囲外 → 従来どおり捨てる
            "2024-07-11": (160.2, 160.5, 159.8),         # 3要素: 終値が範囲内 → 残す
            "2024-07-12": (160.8, 160.5, 159.8, None),   # 4要素で基準値がNone → 終値で判定して捨てる
            "2024-07-15": (40.0, 160.5, 159.8, 160.1),   # 補正後終値が異常値 → 基準値が正常でも行ごと除く
            "2024-07-16": (160.8, 160.5, 159.8, 161.2),  # 補正後終値も基準値(raw)も範囲外 → 高値・安値を捨てる
        }
        out = fetch.clean(rows, today="2024-07-17")
        self.assertEqual(out["2024-07-08"], (160.8, 160.5, 159.8))
        self.assertEqual(out["2024-07-09"], (160.2, 160.5, 159.8))
        self.assertEqual(out["2024-07-10"], (160.8, None, None))
        self.assertEqual(out["2024-07-11"], (160.2, 160.5, 159.8))
        self.assertEqual(out["2024-07-12"], (160.8, None, None))
        self.assertNotIn("2024-07-15", out)
        self.assertEqual(out["2024-07-16"], (160.8, None, None))

    def test_yahoo_one_returns_raw_close_and_live(self):
        import datetime as dt
        import json
        import fetch
        now = int(dt.datetime(2026, 12, 14, 6, 0, tzinfo=dt.timezone.utc).timestamp())
        t0 = int(dt.datetime(2026, 12, 3, 0, 0, tzinfo=dt.timezone.utc).timestamp())
        ts = [t0 + i * 86400 for i in range(12)]
        true = [150.0 + i for i in range(12)]
        raw_cl = [149.0] + true[:-1]
        hi = [t + 0.25 for t in true]
        lo = [t - 1.25 for t in true]
        hi[5] = 154.75  # 12/08: 補正後終値(155.0)は高値(154.75)の外だが、生の終値(154.0)は範囲内
        fake = {"chart": {"result": [{"meta": {"gmtoffset": 0, "regularMarketTime": now, "regularMarketPrice": 160.5,
                                               "regularMarketDayHigh": 161.25, "regularMarketDayLow": 159.75},
                                      "timestamp": ts,
                                      "indicators": {"quote": [{"open": raw_cl, "close": raw_cl,
                                                                "high": hi, "low": lo}]}}]}}
        fake_live_from_row = {"chart": {"result": [{"meta": {"gmtoffset": 0, "regularMarketTime": now,
                                                             "regularMarketPrice": 156.42},
                                                    "timestamp": [now - 86400, now - 7200],
                                                    "indicators": {"quote": [{"close": [156.1, 156.42],
                                                                              "high": [156.4, 156.62],
                                                                              "low": [155.8, 155.95]}]}}]}}
        orig = fetch.http_get
        try:
            fetch.http_get = lambda url, timeout=30, tries=2: json.dumps(fake)
            rows, _ = fetch._yahoo_one("x")
            self.assertEqual(rows["2026-12-08"], (155.0, 154.75, 153.75, 154.0))
            self.assertEqual(fetch.LIVE["price"], 160.5)
            self.assertEqual((fetch.LIVE["high"], fetch.LIVE["low"]), (161.25, 159.75))
            cleaned = fetch.clean(rows, today="2026-12-14")
            self.assertEqual(cleaned["2026-12-08"], (155.0, 154.75, 153.75))
            # 当日の行が存在し、metaに高値・安値がない場合も4要素タプルから正しく取得できる
            fetch.http_get = lambda url, timeout=30, tries=2: json.dumps(fake_live_from_row)
            rows2, _ = fetch._yahoo_one("x")
            self.assertEqual(rows2["2026-12-14"], (156.42, 156.62, 155.95, 156.42))
            self.assertEqual((fetch.LIVE["high"], fetch.LIVE["low"]), (156.62, 155.95))
        finally:
            fetch.http_get = orig


class YahooFallbackTests(unittest.TestCase):
    def test_falls_back_to_dated_range_and_chunks(self):
        import datetime as dt
        import json
        import fetch

        def fake_json(t0, t1, step_days):
            ts, cl = [], []
            t = t0
            while t < t1:
                ts.append(t)
                cl.append(110.0 + (t - t0) / 86400 % 7)
                t += step_days * 86400
            return json.dumps({"chart": {"result": [{"meta": {"gmtoffset": 0}, "timestamp": ts,
                                                       "indicators": {"quote": [{"close": cl, "high": cl, "low": cl}]}}]}})
        now = int(dt.datetime(2026, 12, 14, 6, 0, tzinfo=dt.timezone.utc).timestamp())
        orig_get, orig_urls, orig_ch = fetch.http_get, fetch.yahoo_urls, fetch.yahoo_chunks
        fetch.yahoo_urls = lambda n=None: orig_urls(now)
        fetch.yahoo_chunks = lambda n=None: orig_ch(now)
        try:
            # 1) 日付指定が全期間の日足を返す場合は、それを使う
            def get1(url, timeout=30, tries=2):
                if "period1=1072915200&" in url:
                    return fake_json(1072915200, now, 1)
                return fake_json(now - 363 * 86400, now, 1)
            fetch.http_get = get1
            rows, _ = fetch.from_yahoo()
            self.assertGreater(len(rows), 5000)
            # 2) 全期間指定が粗い（363件）でも、4年ずつの分割取得で足りれば、結合して使う
            def get2(url, timeout=30, tries=2):
                import re
                m = re.search(r"period1=(\d+)&period2=(\d+)", url)
                if m and m.group(1) != "1072915200":
                    return fake_json(int(m.group(1)), int(m.group(2)), 1)
                return fake_json(now - 363 * 86400, now, 1)
            fetch.http_get = get2
            rows, name = fetch.from_yahoo()
            self.assertGreater(len(rows), 5000)
            self.assertIn("分割", name)
            # 3) どれも足りなければ、いちばん多いものを返す（main が件数不足として扱う）
            fetch.http_get = lambda url, timeout=30, tries=2: fake_json(now - 363 * 86400, now, 1)
            rows, _ = fetch.from_yahoo()
            self.assertLess(len(rows), 1000)
        finally:
            fetch.http_get, fetch.yahoo_urls, fetch.yahoo_chunks = orig_get, orig_urls, orig_ch


def _hl_data(n=3200, seed=4):
    rows = synth(n, seed)
    c = [r[1] for r in rows]
    d = [r[0] for r in rows]
    h = [None] + [max(c[i - 1], c[i]) + 0.1 + 0.2 * abs(c[i] - c[i - 1]) for i in range(1, n)]
    l = [None] + [min(c[i - 1], c[i]) - 0.1 - 0.2 * abs(c[i] - c[i - 1]) for i in range(1, n)]
    return d, c, h, l


class LearnTests(unittest.TestCase):
    def test_solve_and_wquant(self):
        x = LN.solve([[2.0, 1.0], [1.0, 3.0]], [5.0, 10.0])
        self.assertAlmostEqual(x[0], 1.0)
        self.assertAlmostEqual(x[1], 3.0)
        self.assertIsNone(LN.solve([[1.0, 2.0], [2.0, 4.0]], [1.0, 2.0]))
        self.assertEqual(LN.wquant([(1, 1), (2, 1), (3, 1), (4, 1)], (0.5,)), [2])
        self.assertEqual(LN.wquant([(1, 1), (2, 1), (3, 8)], (0.5,)), [3])       # 重みの大きい値に寄る

    def test_har_scale_no_lookahead_and_useful(self):
        rnd = random.Random(2)
        r, lv = [0.5], 0.5
        for _ in range(1500):                                     # 値幅が、ゆっくり変わる系列
            lv = 0.9 * lv + 0.1 * 0.5 + 0.05 * rnd.gauss(0, 1)
            lv = max(lv, 0.05)
            r.append(lv * abs(rnd.gauss(1, 0.3)) + 0.01)
        s = LN.har_scale(r, None)
        r2 = r[:900] + [x * 3 for x in r[900:]]                   # 900日目以降を書き換える
        s2 = LN.har_scale(r2, None)
        for i in range(900):
            self.assertEqual(s[i], s2[i])
        ok = [(s[i], r[i + 1]) for i in range(400, 1499)]
        ms, mr = sum(a for a, _ in ok) / len(ok), sum(b for _, b in ok) / len(ok)
        cov = sum((a - ms) * (b - mr) for a, b in ok)
        self.assertGreater(cov, 0)                                 # 予想が高い日ほど、実際の値幅も大きい

    def test_decay_adapts_to_regime_change(self):
        rnd = random.Random(8)
        s = []
        for i in range(3000):
            pu = (0.70 if i < 2400 else 0.30) if s[-2:] == ["U", "U"] else 0.5
            s.append("U" if rnd.random() < pu else "D")
        s = s + ["U", "U"]
        _, p_eq, _ = LN.dir_run(s, None, 2900, B.ensemble, B.HEAD_K)
        _, p_dc, _ = LN.dir_run(s, 315, 2900, B.ensemble, B.HEAD_K)
        self.assertLess(p_dc, p_eq)                                # 直近重視のほうが、変化後の実態（上が出にくい）に寄る

    def test_fit_lambda(self):
        rnd = random.Random(3)
        noise = [(0.5 + rnd.uniform(-0.05, 0.05), 0.5, 1.0 if rnd.random() < 0.5 else 0.0) for _ in range(40000)]
        self.assertLess(LN.fit_lambda(noise), 0.3)                 # 当たっていない予想は、自信を下げる
        good = []
        for _ in range(4000):
            p = 0.5 + rnd.uniform(-0.1, 0.1)
            good.append((p, 0.5, 1.0 if rnd.random() < p else 0.0))
        self.assertGreater(LN.fit_lambda(good), 0.6)               # 当たっている予想は、自信を保つ
        self.assertLessEqual(LN.fit_lambda(good), 1.0)

    def test_side_mults_widen_and_shrink(self):
        rnd = random.Random(6)
        def rows(spread):
            out = []
            for _ in range(300):
                z = rnd.gauss(0, 1)
                out.append({"hi": [99.0, 100.0, 101.0], "lo": [99.0, 100.0, 101.0],
                            "H": 100.0 + spread * z, "L": 100.0 + spread * z})
            return out
        wide = LN.side_mults(rows(2.0))
        self.assertGreater(wide["hi"][0], 1.2)                     # 実際のばらつきが大きいなら、広げる
        narrow = LN.side_mults(rows(0.3))
        self.assertLess(narrow["hi"][0], 0.9)                      # 小さいなら、狭める
        self.assertEqual(LN.side_mults(rows(1.0)[:50])["hi"], (1.0, 1.0))   # 件数が少なければ、補正しない
        app = LN.apply_mults([{"hi": [99.0, 100.0, 101.0], "lo": [99.0, 100.0, 101.0]}],
                             {"hi": (2.0, 0.5), "lo": (1.0, 1.0)})[0]
        self.assertEqual(app["hi"], [99.5, 100.0, 102.0])

    def test_learn_direction_iid_gives_low_lambda(self):
        rnd = random.Random(12)
        s = ["U" if rnd.random() < 0.5 else "D" for _ in range(4000)]
        r = LN.learn_direction(s, B.ensemble, B.HEAD_K, 0.5)
        self.assertLessEqual(r["lambda"], 0.35)
        self.assertLess(abs(r["p_new"] - 0.5), 0.05)

    def test_learn_range_structure_and_adoption_rule(self):
        d, c, h, l = _hl_data()
        v5, _, zone = B.features(c)
        valid = [i for i in range(len(c)) if v5[i] is not None and zone[i] is not None]
        split = valid[int(len(valid) * 0.7)]
        cuts = B.cuts_from(v5, valid[0], split)
        r = LN.learn_range(c, h, l, lambda i: B.cell_of(i, v5, zone, cuts))
        self.assertIn(r["half_life"], LN.HALF_LIVES)
        self.assertEqual(r["adopted"], r["loss_new"] < r["loss_old"] * 0.999)       # 採用ルール
        for hh in (1, 2):
            f = r["finals"][hh]
            self.assertTrue(f["hi"][0] <= f["hi"][1] <= f["hi"][2])
            self.assertTrue(f["lo"][0] <= f["lo"][1] <= f["lo"][2])
            self.assertTrue(f["hi"][1] > closes_last(c) - 5)
        for key in ("high", "low"):
            self.assertTrue(0.6 < r["cov_after"][key] < 0.95)       # 補正後の範囲は、8割の前後に収まる

    def test_headline_has_learning_report(self):
        d, c, h, l = _hl_data(3000, 6)
        big = B.analyze_big(d, c, h, l, 0, [], None)
        lr = big["headline"]["learn"]
        self.assertIn("dir", lr)
        self.assertIn("range", lr)
        self.assertNotIn("dir_error", lr)
        self.assertNotIn("range_error", lr)
        hl = big["headline"]["hl1"]
        self.assertTrue(hl["high"]["lo"] <= hl["high"]["mid"] <= hl["high"]["hi"])

    def test_hl_log_and_record(self):
        d = [f"2026-04-{i:02d}" for i in range(1, 6)]
        c = [100, 100, 100, 100, 100]
        h = [100.5, 100.8, 100.4, 100.6, 100.5]
        l = [99.5, 99.7, 99.6, 99.4, 99.5]
        big = {"available": True, "tier": 0, "level": 0, "state": {"vol": "低", "zone": False},
               "headline": {"dir_stat": "U", "p_up_stat": 0.5,
                            "hl1_stat": {"high": {"lo": 100.2, "mid": 100.5, "hi": 100.9},
                                         "low": {"lo": 99.1, "mid": 99.5, "hi": 99.8}}}}
        log = B.update_log([], d[:1], c[:1], h[:1], l[:1], big)
        log = B.update_log(log, d[:2], c[:2], h[:2], l[:2], big)
        self.assertEqual(log[0]["hlr"], {"H": 100.8, "L": 99.7})
        r = B.record_hl(log)["all"]
        self.assertEqual(r["n"], 1)
        self.assertEqual((r["high_in"], r["low_in"]), (1, 1))      # 100.8 は 100.2〜100.9 に入り、99.7 は 99.1〜99.8 に入る
        self.assertAlmostEqual(r["high_err"], 0.3)


def closes_last(c):
    return c[-1]


if __name__ == "__main__":
    unittest.main(verbosity=2)
