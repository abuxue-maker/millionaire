"""時間帯の分析（1時間足）。標準ライブラリのみ。

保存した1時間足（bars1h_ペア.json）から、日本時間の何時台に、
  1. どのくらい動くか（荒れやすさ）と、上がりやすいか下がりやすいか
  2. 何時台に入って、その日の終値（ロンドンの1日の終わり）まで持つと、損益がどうだったか（買い・売り）
  3. その日の安値・高値が、何時台につきやすいか
を数える。偏りは、前半で見つけたものが後半でも再現するかを確かめ、時間帯の数（24）で多重検定を補正する。
"""
import datetime as dt
import json
import math

try:
    from zoneinfo import ZoneInfo
except ImportError:  # noqa: 古いPython
    ZoneInfo = None

HOURS = 24
MIN_DAYS = 120          # これ未満の日数では、分析しない
MIN_BARS_DAY = 12       # 1日のバーがこれ未満の日は使わない
TRAIN = 0.5             # 前半50%で偏りを探し、後半50%で再現を確認
Z_TE = 1.28
N_DANGER = 3


def load_bars(path):
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return []
    out = []
    for b in raw if isinstance(raw, list) else []:
        try:
            out.append((int(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4])))
        except (TypeError, ValueError, IndexError):
            continue
    out.sort()
    return out


def jst_hour(t):
    return (t // 3600 + 9) % 24


def _london():
    if ZoneInfo is not None:
        try:
            return ZoneInfo("Europe/London")
        except Exception:  # noqa: BLE001
            pass
    return dt.timezone.utc


def london_date(t, tz=None):
    return dt.datetime.fromtimestamp(t, tz or _london()).date().isoformat()


def group_days(bars):
    """ロンドンの1日ごとに、バーをまとめる（バーが少ない日は除く）。[(日付, [バー…])]"""
    tz = _london()
    days = {}
    for b in bars:
        days.setdefault(london_date(b[0], tz), []).append(b)
    return [(d, days[d]) for d in sorted(days) if len(days[d]) >= MIN_BARS_DAY]


def p_one(z):
    return 0.5 * math.erfc(z / math.sqrt(2))


def mean_z(v):
    n = len(v)
    if n < 2:
        return (sum(v) / n if n else 0.0), 0.0
    m = sum(v) / n
    var = sum((x - m) ** 2 for x in v) / (n - 1)
    return m, (m / math.sqrt(var / n) if var > 0 else 0.0)


def check_edge(train, test, two_sided=True):
    """前半で平均がゼロと違い（補正後5%）、後半でも同じ向きに再現したら edge。向き（+1/-1）も返す。"""
    if len(train) < 30 or len(test) < 30:
        return {"code": "short"}
    _, z = mean_z(train)
    _, z_te = mean_z(test)
    p = (2 if two_sided else 1) * p_one(abs(z) if two_sided else z) * HOURS
    sign = 1 if z > 0 else -1
    ok = min(1.0, p) < 0.05 and sign * z_te >= Z_TE and (two_sided or z > 0)
    return {"code": "edge" if ok else "chance", "sign": sign, "p_adj": round(min(1.0, p), 4),
            "z_train": round(z, 2), "z_test": round(z_te, 2)}


def pip(x):
    return round(x * 100, 1)


def hour_profile(bars, split_t):
    """時間帯ごとの、値幅（荒れやすさ）と、上がりやすさ。"""
    rng = [[] for _ in range(HOURS)]
    ret = [[] for _ in range(HOURS)]
    tr = [[] for _ in range(HOURS)]
    te = [[] for _ in range(HOURS)]
    for t, o, h, l, c in bars:
        k = jst_hour(t)
        rng[k].append(h - l)
        ret[k].append(c - o)
        (tr if t < split_t else te)[k].append(c - o)
    allr = [x for r in rng for x in r]
    mean_all = sum(allr) / len(allr) if allr else 0.0
    out = []
    for k in range(HOURS):
        n = len(rng[k])
        if n == 0:
            out.append({"h": k, "n": 0})
            continue
        m, z = mean_z(ret[k])
        v = check_edge(tr[k], te[k])
        out.append({"h": k, "n": n, "rng": pip(sum(rng[k]) / n), "ratio": round(sum(rng[k]) / n / mean_all, 2) if mean_all else None,
                    "up": round(sum(1 for x in ret[k] if x > 0) / n, 4), "ret": pip(m), "z": round(z, 2),
                    "edge": v["code"], "lean": ("U" if v.get("sign", 0) > 0 else "D") if v["code"] == "edge" else None})
    return out


def entry_hours(days, split_d, cost):
    """何時台に入り、その日の終値まで持ったときの損益（買い・売り）。"""
    res = {"U": [[] for _ in range(HOURS)], "D": [[] for _ in range(HOURS)]}
    tr = {"U": [[] for _ in range(HOURS)], "D": [[] for _ in range(HOURS)]}
    te = {"U": [[] for _ in range(HOURS)], "D": [[] for _ in range(HOURS)]}
    start_hours = {}
    for d, bs in days:
        close = bs[-1][4]
        start_hours[jst_hour(bs[0][0])] = start_hours.get(jst_hour(bs[0][0]), 0) + 1
        for t, o, *_ in bs[:-1]:              # 最後のバーは、入ってすぐ終わるので除く
            k = jst_hour(t)
            for sd, sg in (("U", 1), ("D", -1)):
                x = sg * (close - o) - cost
                res[sd][k].append(x)
                (tr if d < split_d else te)[sd][k].append(x)
    out = {}
    for sd in ("U", "D"):
        rows = []
        for k in range(HOURS):
            v = res[sd][k]
            if not v:
                rows.append({"h": k, "n": 0})
                continue
            m, z = mean_z(v)
            # 損益がプラスであることの検証（片側）。コストを引いた値で行う
            e = check_edge(tr[sd][k], te[sd][k], two_sided=False)
            rows.append({"h": k, "n": len(v), "avg": pip(m), "win": round(sum(1 for x in v if x > 0) / len(v), 4),
                         "z": round(z, 2), "edge": e["code"]})
        out[sd] = rows
    out["start_hours"] = sorted(start_hours, key=lambda h: -start_hours[h])
    return out


def extreme_hours(days):
    """その日の安値・高値が、何時台についたかの割合。"""
    lo = [0] * HOURS
    hi = [0] * HOURS
    for _, bs in days:
        lo[jst_hour(min(bs, key=lambda b: b[3])[0])] += 1
        hi[jst_hour(max(bs, key=lambda b: b[2])[0])] += 1
    n = len(days)
    return {"n": n, "low": [round(x / n, 4) for x in lo], "high": [round(x / n, 4) for x in hi]}


def top(vals, k=3):
    return sorted(range(len(vals)), key=lambda i: -vals[i])[:k]


def advice(side, prof, ent, ext, method):
    """向き（U/D/None）ごとの、時間帯の助言（文章）と、勧める時間帯。"""
    danger = [p["h"] for p in sorted([p for p in prof if p.get("n")], key=lambda p: -p["rng"])[:N_DANGER]]
    habits = [{"h": p["h"], "lean": p["lean"], "ret": p["ret"]} for p in prof if p.get("edge") == "edge"]
    if side is None:
        return {"text": "向きの合図がないため、時間帯の助言はありません。", "best": None, "danger": danger, "habits": habits}
    rows = [r for r in ent[side] if r.get("n")]
    good = sorted([r for r in rows if r["edge"] == "edge"], key=lambda r: -r["avg"])
    word = "買う" if side == "U" else "売る"
    if good:
        b = good[0]
        text = (f"{word}なら {b['h']}時台が、検証で有利でした（その日の終値まで持って、1回平均 {b['avg']:+.1f}pip・"
                f"勝率 {b['win'] * 100:.0f}%、前半で見つけた差が後半でも再現）。")
        best = b["h"]
    else:
        text = f"何時台に{word}かによる差は、検証では偶然の範囲でした（どの時間帯も、はっきり有利とは言えません）。"
        best = None
    if method == "limit":
        ex = ext["low"] if side == "U" else ext["high"]
        hs = top(ex, 2)
        text += (f"その日の{'安値' if side == 'U' else '高値'}がつきやすいのは {hs[0]}時台（{ex[hs[0]] * 100:.0f}%）と"
                 f" {hs[1]}時台（{ex[hs[1]] * 100:.0f}%）です。指値はその前に置いておきます。")
    against = [x["h"] for x in habits if x["lean"] != side]
    if against:
        hs = "・".join(f"{h}時台" for h in against)
        text += (f"{hs}は{'下がり' if side == 'U' else '上がり'}やすい癖が検証で再現しているので、"
                 f"{word}なら、その時間が過ぎてからのほうが不利になりにくいです。")
    return {"text": text, "best": best, "danger": danger, "habits": habits}


def analyze_timing(bars, side=None, method=None, cost=0.003, now=None):
    days = group_days(bars)
    if len(days) < MIN_DAYS:
        return {"available": False, "n_days": len(days),
                "reason": f"1時間足がまだ足りません（{len(days)}日分。{MIN_DAYS}日分から分析します）。"}
    split_i = int(len(days) * TRAIN)
    split_d = days[split_i][0]
    split_t = days[split_i][1][0][0]
    used = [b for _, bs in days for b in bs]
    prof = hour_profile(used, split_t)
    ent = entry_hours(days, split_d, cost)
    ext = extreme_hours(days)
    adv = advice(side, prof, ent, ext, method)
    now = now or dt.datetime.now(dt.timezone.utc)
    now_h = (now.hour + 9) % 24
    off = now.astimezone(_london()).utcoffset() or dt.timedelta(0)
    start_now = (9 - int(off.total_seconds() // 3600)) % 24      # いまの季節の、1日の始まり（日本時間）
    cur = prof[now_h] if prof[now_h].get("n") else None
    return {"available": True, "n_days": len(days), "first": days[0][0], "last": days[-1][0], "split": split_d,
            "profile": prof, "entry": ent, "extreme": ext, "advice": adv, "side": side, "method": method,
            "now_h": now_h, "start_now": start_now, "now_danger": now_h in adv["danger"], "now_ratio": cur["ratio"] if cur else None,
            "cost_pips": pip(cost)}
