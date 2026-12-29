"""エントリー判断（入るか・どこで入るか・どこで切るか）。標準ライブラリのみ。

画面の予想（上下の確率と、当日の高値・安値の範囲）を、そのまま売買のルールにして、
過去の後半30%で「その日より前のデータだけ」を使って試し（ウォークフォワード）、
スプレッドなどのコストを引いても勝ち越していたかを確かめてから、判定を出す。

ルール（1日で完結。日足の始まり＝日本時間 9時（夏時間は8時）に注文、翌日の同じ時刻に決済）:
  向き    : 上の確率が 52%以上なら買い、48%以下なら売り、その間は見送り
  押し目待ち: 買いは「安値の予想の中央」に指値、売りは「高値の予想の中央」に指値
  成行    : 日の始まり（前日の終値）で入る
  損切り  : 買いは「安値の予想の下側（10回中1回しか届かない水準）」、売りは「高値の予想の上側」
  利確    : 3通りを比べる。なし（終値まで）／高値の予想の中央（売りは安値の予想の中央）／
            高値の予想の下側（10回中9回は届く近い水準。売りは安値の予想の上側）
  決済    : 利確にも損切りにも届かなければ、その日の終値。指値が約定しなければ取り消す
日足しか使わないため、同じ日に損切りと利確の両方に届いた場合の順番は分からない。
そこで損切りに届いた日は必ず損切りとして数え、指値で入った日の利確は、利確の値と終値の不利なほうで数える。
"""
import math

FAINT = 0.02          # 50%から2pt未満は「ほぼ五分」（bigmove と同じ）
Z_OK = 1.64           # 平均損益がプラスであることの検証（片側5%）
MIN_TRADES = 100      # これ未満の取引数では、成績を判断に使わない
LATE = 0.85           # 当日がここまで経過したら、新規は見送り
RARE_SIG = 0.05       # 合図の出た日がこの割合未満なら「ほとんど合図が出ない」と書く
COSTS = {"usdjpy": 0.003, "eurjpy": 0.006, "gbpjpy": 0.012}   # 円（スプレッド＋滑り、1往復）
PAIR_NAMES = {"usdjpy": "ドル円", "eurjpy": "ユーロ円", "gbpjpy": "ポンド円"}
METHODS = ("limit", "market")
METHOD_LABEL = {"limit": "押し目・戻り待ち（指値）", "market": "朝に成行"}
TPS = ("close", "mid", "near")
TP_LABEL = {"close": "利確なし（終値まで）", "mid": "利確：予想の中央", "near": "利確：近い水準"}
SIDE_LABEL = {"U": "買い", "D": "売り"}
DECISION_LABEL = {"go": "エントリー候補", "small": "条件付き（小さく）", "wait": "見送り"}
CAL_WIN, MULT_REFIT = 250, 20


def pips(yen):
    return round(yen * 100, 1)


def side_of(p):
    if p is None:
        return None
    if p >= 0.5 + FAINT:
        return "U"
    if p <= 0.5 - FAINT:
        return "D"
    return None


def levels(side, method, c0, hi, lo, tp="close"):
    """hi, lo: 高値・安値の予想 [10%, 中央, 90%]。(入る値, 損切り, 参考の値, 利確の値かNone) を返す。"""
    if side == "U":
        entry = lo[1] if method == "limit" else c0
        stop, ref = lo[0], hi[1]
        if stop >= entry - 1e-9:
            return None
        target = {"close": None, "mid": hi[1], "near": hi[0]}[tp]
        if target is not None and target <= entry + 1e-9:
            return None
    else:
        entry = hi[1] if method == "limit" else c0
        stop, ref = hi[2], lo[1]
        if stop <= entry + 1e-9:
            return None
        target = {"close": None, "mid": lo[1], "near": lo[2]}[tp]
        if target is not None and target >= entry - 1e-9:
            return None
    return entry, stop, ref, target


def trade_hourly(side, method, entry, stop, bars, cost, target=None):
    """1時間足で、約定・損切り・利確の順番を確かめた損益（円、コスト込み）。指値が約定しなければ None。
    同じ1時間の中で順番が分からないとき（約定した1時間の中の損切り、同じ1時間に損切りと利確）は、不利な側に数える。"""
    sg = 1 if side == "U" else -1
    k = 0
    if method == "limit":
        while k < len(bars) and not (bars[k][3] <= entry + 1e-9 if side == "U" else bars[k][2] >= entry - 1e-9):
            k += 1
        if k == len(bars):
            return None
        b = bars[k]
        if (b[3] <= stop + 1e-9) if side == "U" else (b[2] >= stop - 1e-9):
            return sg * (stop - entry) - cost
        k += 1
    for b in bars[k:]:
        hit_s = (b[3] <= stop + 1e-9) if side == "U" else (b[2] >= stop - 1e-9)
        if hit_s:
            return sg * (stop - entry) - cost
        if target is not None and ((b[2] >= target - 1e-9) if side == "U" else (b[3] <= target + 1e-9)):
            return sg * (target - entry) - cost
    return sg * (bars[-1][4] - entry) - cost


def hourly_result(side, method, lv, bars, cost):
    """1時間足での取引結果。成行は、前日終値ではなく最初の1時間足の始値で入ったとして計算する。"""
    entry, stop, _, target = lv
    if method == "market":
        if not bars:
            return None
        entry = bars[0][1]
        if side == "U":
            if entry <= stop + 1e-9 or (target is not None and entry >= target - 1e-9):
                return None
        else:
            if entry >= stop - 1e-9 or (target is not None and entry <= target + 1e-9):
                return None
    return trade_hourly(side, method, entry, stop, bars, cost, target)


def trade(side, method, entry, stop, H, L, C, cost, target=None):
    """1日の取引の損益（円、コスト込み）。指値が約定しなければ None。
    損切りと利確の両方に届いた日は損切り。指値で入った日は、高値・安値が約定の前か後か分からないので、
    利確に届いても、利確の値と終値の不利なほうで数える。"""
    if side == "U":
        if method == "limit" and L > entry + 1e-9:
            return None
        if L <= stop + 1e-9:
            out = stop
        elif target is not None and H >= target - 1e-9:
            out = target if method == "market" else min(target, C)
        else:
            out = C
        return out - entry - cost
    if method == "limit" and H < entry - 1e-9:
        return None
    if H >= stop - 1e-9:
        out = stop
    elif target is not None and L <= target + 1e-9:
        out = target if method == "market" else max(target, C)
    else:
        out = C
    return entry - out - cost


def _mean_var(v):
    n = len(v)
    if n == 0:
        return 0.0, 0.0
    m = sum(v) / n
    return m, (sum((x - m) ** 2 for x in v) / (n - 1) if n > 1 else 0.0)


def summarize(pnls, n_sig, rest=None):
    """pnls: 合図の日の損益（円）。rest: 合図がなかった日に、同じ向き・同じ入り方で入った場合の損益。"""
    n = len(pnls)
    s = {"n_sig": n_sig, "n": n, "fill": round(n / n_sig, 4) if n_sig else None}
    if n == 0:
        return s
    mean, var = _mean_var(pnls)
    sd = math.sqrt(var)
    gain = sum(x for x in pnls if x > 0)
    loss = -sum(x for x in pnls if x < 0)
    s.update({"win": round(sum(1 for x in pnls if x > 0) / n, 4), "avg": pips(mean),
              "total": pips(sum(pnls)), "z": round(mean / (sd / math.sqrt(n)), 2) if sd > 0 else 0.0,
              "pf": round(gain / loss, 2) if loss > 0 else None,
              "stops": round(sum(1 for x in pnls if x < 0) / n, 4)})
    if rest is not None:
        s["n_rest"] = len(rest)
        if len(rest) >= 30:
            mr, vr = _mean_var(rest)
            se = math.sqrt(var / n + vr / len(rest))
            s["avg_rest"] = pips(mr)
            s["z_diff"] = round((mean - mr) / se, 2) if se > 0 else 0.0
    return s


def grade(st):
    """成績の評価。
    verified: コスト込みでプラス、かつ「合図のない日に同じように入った場合」より良い（タイミングに意味がある）
    trend   : コスト込みでプラスだが、毎日同じ向きで入るのと差がない（相場の流れの恩恵で、タイミングの優位性ではない）
    positive: プラスだが偶然の範囲 / negative: コスト負け / short: 件数不足
    """
    if not st or st.get("n", 0) < MIN_TRADES:
        return "short"
    if st["avg"] <= 0:
        return "negative"
    if st["z"] < Z_OK:
        return "positive"
    if st.get("z_diff") is not None and st["z_diff"] >= Z_OK:
        return "verified"
    return "trend"


def rule_key(method, tp):
    return f"{method}_{tp}"


RULES = [(m, tp) for m in METHODS for tp in TPS]


def backtest(closes, highs, lows, probs, rows, cost, dates=None, hourly=None):
    """probs: {日の番号 i: 上の確率}、rows: [{"i", "hi":[3], "lo":[3]}]（その日までのデータで作った予想）。

    毎日、買い・売り × 入り方2通り × 利確3通り の結果を出しておき、合図があった日と、なかった日に分けて比べる。
    hourly: {日付: その日の1時間足}（timing.group_days の形）。ある日は、約定・損切り・利確の順番を1時間足で確かめる。
    """
    hourly = hourly or {}
    n_hourly = 0
    n = len(closes)
    keys = [(rule_key(m, tp), m, tp) for m, tp in RULES]
    sig_p = {(k, sd): [] for k, _, _ in keys for sd in "UD"}
    rest = {(k, sd): [] for k, _, _ in keys for sd in "UD"}
    every = {(k, sd): [] for k, _, _ in keys for sd in "UD"}
    sig = {"U": 0, "D": 0}
    used = []
    for r in rows:
        i = r["i"]
        if i + 1 >= n or highs[i + 1] is None or lows[i + 1] is None or i not in probs:
            continue
        used.append(i)
        H, L, C, c0 = highs[i + 1], lows[i + 1], closes[i + 1], closes[i]
        hb = hourly.get(dates[i + 1]) if dates else None
        n_hourly += hb is not None
        side = side_of(probs[i])
        if side:
            sig[side] += 1
        for sd in "UD":
            for k, m, tp in keys:
                lv = levels(sd, m, c0, r["hi"], r["lo"], tp)
                if lv is None:
                    continue
                if hb is not None:
                    x = hourly_result(sd, m, lv, hb, cost)
                else:
                    x = trade(sd, m, lv[0], lv[1], H, L, C, cost, lv[3])
                if x is None:
                    continue
                every[(k, sd)].append(x)
                (sig_p if side == sd else rest)[(k, sd)].append(x)
    out = {"rules": {}}
    for k, m, tp in keys:
        blk = {sd: summarize(sig_p[(k, sd)], sig[sd], rest[(k, sd)]) for sd in "UD"}
        blk["every"] = {sd: summarize(every[(k, sd)], len(used)) for sd in "UD"}
        blk.update({"method": m, "tp": tp})
        out["rules"][k] = blk
    out["days"] = len(used)
    out["hourly_days"] = n_hourly
    out["from"] = used[0] if used else None
    return out


# ---------------------------------------------------------------- 検証に使う、日々の予想（画面と同じ作り方）
def walk_probs(s, learn_dir, ensemble, head_walk, ks, LN):
    """各日 i の上の確率。学習（直近重視・自信の補正）を採用しているなら、それと同じ方法で出す。"""
    e0 = int(len(s) * 0.7)
    out = {}
    if learn_dir and learn_dir.get("adopted"):
        rows, _, _ = LN.dir_run(s, learn_dir.get("half_life"), e0, ensemble, ks)
        lam = learn_dir.get("lambda", 1.0)
        start = max(max(ks), e0)
        for k, (p, base, _) in enumerate(rows):
            out[start + k] = base + lam * (p - base)
        return out
    start = max(e0, max(ks))
    for k, (p, _) in enumerate(head_walk(s, e0)):
        out[start + k] = p
    return out


def walk_levels(closes, highs, lows, learn_range, cellfn, LN):
    """各日 i の、翌日の高値・安値の予想。画面で新方式を採用しているなら、新方式（補正も、その日までの実績で）。"""
    n = len(closes)
    e0 = int(n * 0.7)
    if learn_range and learn_range.get("adopted"):
        H = learn_range.get("half_life")
        r, _ = LN.range_series(closes, highs, lows)
        rows = LN.range_walk(closes, highs, lows, LN.har_scale(r, H), 1, H, e0)
        out, m = [], None
        for k, row in enumerate(rows):
            if m is None or k % MULT_REFIT == 0:
                m = LN.side_mults(rows[max(0, k - CAL_WIN):k])
            out.append(LN.apply_mults([row], m)[0])
        return out
    return LN.old_range_walk(closes, highs, lows, cellfn, 1, e0)


# ---------------------------------------------------------------- 判定
def best_rule(bt, side):
    """この向きで、成績の良い (入り方, 利確)。利確を置くのは、利確なしより良いときだけ。全部件数不足なら押し目待ち・利確なし。"""
    R = bt["rules"]
    ok = [(m, tp) for m, tp in RULES if R[rule_key(m, tp)][side].get("n", 0) >= MIN_TRADES]
    if not ok:
        return "limit", "close"
    m = max({m for m, _ in ok}, key=lambda m: max(R[rule_key(m, tp)][side]["avg"] for mm, tp in ok if mm == m))
    tps = [tp for mm, tp in ok if mm == m]
    tp = max(tps, key=lambda tp: R[rule_key(m, tp)][side]["avg"])
    base = R[rule_key(m, "close")][side]
    if "close" in tps and R[rule_key(m, tp)][side]["avg"] <= base["avg"]:
        tp = "close"
    return m, tp


def live_position(side, method, plan, live):
    """現在値が、計画のどこにいるか。"""
    if not live or not plan:
        return None
    price, hi, lo = live["price"], live["high"], live["low"]
    e, x = plan["entry"], plan["stop"]
    sgn = 1 if side == "U" else -1
    broke = (lo <= x + 1e-9) if side == "U" else (hi >= x - 1e-9)
    touched = (lo <= e + 1e-9) if side == "U" else (hi >= e - 1e-9)
    gap = sgn * (price - e)                      # プラスなら、入る値よりまだ有利な側にいない（待つ）
    if broke:
        return {"code": "broken", "text": f"今日すでに損切りの水準（{x:.2f}）に届いています。今日の新規は見送りです。"}
    if method == "limit":
        if touched and gap <= 0:
            return {"code": "inside", "text": f"現在値 {price:.2f} は、指値（{e:.2f}）より有利な位置です。入るなら今の価格帯です。"}
        if touched:
            return {"code": "filled", "text": f"今日すでに指値（{e:.2f}）に届き、そこから {pips(gap)}pip 戻っています。追いかけず、指値のまま待ちます。"}
        return {"code": "wait", "text": f"指値（{e:.2f}）まで、あと {pips(gap)}pip。届かなければ、今日は見送りです。"}
    adv = -gap                                    # 成行：朝の価格よりどれだけ有利か
    if adv >= 0:
        return {"code": "inside", "text": f"現在値 {price:.2f} は、朝の価格（{e:.2f}）より {pips(adv)}pip 有利です。"}
    return {"code": "wait", "text": f"現在値 {price:.2f} は、朝の価格（{e:.2f}）より {pips(-adv)}pip 不利です。朝の価格まで戻るのを待つのが、検証の条件に近い入り方です。"}


def decide(side, p, strength, bt, stmt_level, zone, tier, live):
    """判定と、チェック項目の一覧（[状態, 文章]。状態は ok / ng / warn / info）。"""
    checks = []
    if side is None:
        checks.append(["ng", f"向き：上の確率が{p * 100:.1f}%で、ほぼ五分です（52%以上で買い、48%以下で売り）。"])
        return "wait", None, None, None, checks, "上下がほぼ五分のため、見送りです。"
    method, tp = best_rule(bt, side)
    st = bt["rules"][rule_key(method, tp)][side]
    g = grade(st)
    pp = p if side == "U" else 1 - p
    sl = ["ほぼ五分", "弱", "強"][strength]
    checks.append(["ok" if strength == 2 else "warn",
                   f"向き：{'上' if side == 'U' else '下'}寄り {pp * 100:.1f}%（根拠：{sl}）。"
                   + ("過去の検証で再現した偏りがあります。" if strength == 2 else "偶然と区別できない程度の偏りです。")])
    if g == "short":
        checks.append(["ng", f"成績：この向き・この入り方の検証は {st.get('n', 0)}回しかなく、判断に使えません。"])
    else:
        txt = (f"成績：過去の検証で {st['n']}回、勝率 {st['win'] * 100:.0f}%、1回平均 {st['avg']:+.1f}pip（コスト込み）。")
        verb = "買った" if side == "U" else "売った"
        rest_txt = (f"合図のない日に同じく{verb}場合は {st['avg_rest']:+.1f}pip。"
                    if st.get("avg_rest") is not None else f"ほぼ毎日{SIDE_LABEL[side]}の合図のため、合図のない日と比べられません。")
        if g == "verified":
            checks.append(["ok", txt + rest_txt + "合図の日のほうが良く、タイミングに意味があります。"])
        elif g == "trend":
            checks.append(["warn", txt + rest_txt + "プラスは、毎日同じ向きで入るのと差がなく、これまでの相場の流れの恩恵です（タイミングの優位性ではありません）。流れが変われば崩れます。"])
        elif g == "positive":
            checks.append(["warn", txt + "プラスですが、偶然の範囲です。"])
        else:
            checks.append(["ng", txt + "コストを引くと負け越しです。"])
    blockers = []
    if side == "U" and stmt_level >= 3:
        blockers.append("大臣発言の警戒度が3以上：介入による急落の危険があり、買いは見送り")
        checks.append(["ng", f"介入リスク：大臣発言の警戒度が{stmt_level}です。買いは見送ります。"])
    elif side == "U" and stmt_level >= 2 and zone:
        checks.append(["warn", "介入リスク：高値圏で、大臣発言が「注視」以上です。数量を減らしてください。"])
    else:
        checks.append(["ok", f"介入リスク：大臣発言の警戒度 {stmt_level}" + ("（売りなので、介入は追い風です）" if side == "D" and stmt_level >= 3 else "") + "。"])
    if tier >= 2:
        checks.append(["warn", "値動き：大きく動きやすい状態です。損切りまでの幅が足りないことがあるので、数量を半分にしてください。"])
    else:
        checks.append(["ok", "値動き：いつも通りの大きさです。"])
    if live:
        if live["elapsed"] >= LATE:
            blockers.append("当日の残り時間が少ない")
            checks.append(["ng", f"時間：当日の {live['elapsed'] * 100:.0f}% が経過。残りが少ないため、今日の新規は見送り、次の営業日の判定を待ちます。", "time"])
        else:
            checks.append(["ok", f"時間：当日の {live['elapsed'] * 100:.0f}% が経過。", "time"])
    checks.append(["info", "指標：米雇用統計・CPI・FOMC・日銀会合などの前後（発表30分前〜発表後15分）は、スプレッドが広がるので新規を避けます（この欄は自動では判定していません）。", "event"])
    if g == "verified":
        code = "go"
    elif g == "trend" or (g == "positive" and strength == 2):
        code = "small"
    else:
        code = "wait"
    if blockers and code != "wait":
        code = "wait"
    if code == "go":
        summary = f"{SIDE_LABEL[side]}の候補です（{METHOD_LABEL[method]}）。損切りを必ず同時に置いてください。"
    elif code == "small" and g == "trend":
        summary = (f"{SIDE_LABEL[side]}の流れには乗れていますが、タイミングの優位性は検証されていません。"
                   "入るなら、いつもの半分以下の数量で、損切りを必ず置いてください。")
    elif code == "small":
        summary = (f"{SIDE_LABEL[side]}は、並びの偏りが再現していますが、売買の成績は偶然の範囲です。"
                   "入るなら、いつもの半分以下の数量で。")
    elif blockers:
        summary = "見送りです（" + "、".join(blockers) + "）。"
    elif g == "short":
        summary = "検証の回数が足りないため、見送りです。"
    elif g == "positive":
        summary = f"{SIDE_LABEL[side]}の向きですが、この入り方の成績は偶然の範囲（ほぼ損益ゼロ）のため、見送りです。"
    else:
        summary = f"{SIDE_LABEL[side]}の向きですが、この入り方は過去の検証でコスト負けしているため、見送りです。"
    return code, method, tp, g, checks, summary


def why(p, strength, bt):
    """見送りの理由を画面に出すための情報。"""
    if p is None:
        return None
    days = bt.get("days", 0)
    mc = bt["rules"][rule_key("market", "close")]
    sig = {"U": mc["U"].get("n_sig", 0), "D": mc["D"].get("n_sig", 0)}
    rare = days > 0 and (sig["U"] + sig["D"]) / days < RARE_SIG
    sig_side = side_of(p)
    has_signal = sig_side is not None
    side = sig_side if has_signal else ("U" if p >= 0.5 else "D")
    method, tp = best_rule(bt, side)
    st = bt["rules"][rule_key(method, tp)][side]

    thr_pct = round((0.5 + FAINT) * 100, 2)
    thr_s = f"{thr_pct:g}"
    p_need = f"{thr_s}%以上"
    pp = p if side == "U" else 1 - p
    pp_pct = pp * 100
    if has_signal:
        p_now = f"{pp_pct:.1f}%"
    else:
        s1 = f"{pp_pct:.1f}"
        if float(s1) < thr_pct:
            p_now = f"{s1}%"
        else:
            s2 = f"{pp_pct:.2f}"
            p_now = f"{s2}%" if float(s2) < thr_pct else f"{thr_s}%未満"

    n = st.get("n", 0)
    n_ok = n >= MIN_TRADES
    n_now = f"{n:,}回"
    n_need = f"{MIN_TRADES:,}回以上"

    avg = st.get("avg") if n_ok else None
    avg_now = "—" if avg is None else f"{avg:+.1f}pip"
    avg_ok = None if avg is None else avg > 0

    z = st.get("z") if n_ok else None
    z_need = f"{Z_OK:.2f}以上"
    z_now = "—" if z is None else f"{z:.2f}"
    z_ok = None if z is None else z >= Z_OK

    zd = st.get("z_diff") if n_ok else None
    zd_now = "—" if zd is None else f"{zd:.2f}"
    zd_ok = None if zd is None else zd >= Z_OK

    conds = [
        {"key": "p", "label": "上の確率" if side == "U" else "下の確率", "now": p_now, "need": p_need, "ok": has_signal},
        {"key": "n", "label": "検証の回数", "now": n_now, "need": n_need, "ok": n_ok},
        {"key": "avg", "label": "1回平均の損益", "now": avg_now, "need": "プラス", "ok": avg_ok},
        {"key": "z", "label": "偶然ではない確かさ", "now": z_now, "need": z_need, "ok": z_ok},
        {"key": "zd", "label": "合図のない日との差", "now": zd_now, "need": z_need, "ok": zd_ok},
    ]

    lack = []
    if not has_signal:
        gap = max(0.1, ((0.5 + FAINT) - pp) * 100)
        lack.append(f"{SIDE_LABEL[side]}の合図まで、あと{gap:.1f}ポイント（いま{p_now}、必要は{p_need}）")
    if not n_ok:
        lack.append(f"検証の回数が足りない（いま{n_now}、必要は{n_need}）")
    if avg_ok is False:
        lack.append(f"1回平均の損益がプラスでない（いま{avg_now}）")
    if z_ok is False:
        lack.append(f"成績が偶然の範囲（確かさ いま{z_now}、必要は{z_need}）")
    if zd_ok is False:
        lack.append(f"合図のない日と差がない（差 いま{zd_now}、必要は{z_need}）")

    g = grade(st) if (n_ok and avg is not None and z is not None) else "short"
    strong = strength == 2
    perf_ok = has_signal and (g in ("verified", "trend") or (g == "positive" and strong))
    return {
        "days": days,
        "sig": sig,
        "rare": rare,
        "side": side,
        "has_signal": has_signal,
        "conds": conds,
        "lack": lack,
        "perf_ok": perf_ok,
        "strong": strong,
    }


def build(dates, closes, highs, lows, big, stmt_level, pair="usdjpy", live=None, bars=None):
    """画面に出すエントリー判断。live は、使える現在値（bigmove.live_usable を通したもの）か None。"""
    import bigmove as B
    import learn as LN
    h = (big or {}).get("headline") or {}
    hl = h.get("hl1_stat")
    if not big or not big.get("available") or not hl or highs is None:
        return {"available": False, "reason": "高値・安値のデータがないため、エントリー判断を出せません。"}
    cost = COSTS.get(pair, COSTS["usdjpy"])
    s = B.sign_states(closes)
    learn = h.get("learn") or {}
    probs = walk_probs(s, learn.get("dir"), B.ensemble, B.head_walk, B.HEAD_K, LN)
    rows = walk_levels(closes, highs, lows, learn.get("range"), B.cell_fn(closes), LN)
    hourly = {}
    if bars:
        import timing as TM
        hourly = dict(TM.group_days(bars))
    bt = backtest(closes, highs, lows, probs, rows, cost, dates, hourly)
    p = h.get("p_up_stat")
    side = side_of(p)
    zone = bool((big.get("state") or {}).get("zone"))
    code, method, tp, g, checks, summary = decide(side, p, h.get("strength", 0), bt, stmt_level, zone,
                                              big.get("tier", 0), live)
    if live and side:
        p_live = h.get("p_up")
        if p_live is not None and ((side == "U" and p_live < 0.4) or (side == "D" and p_live > 0.6)):
            msg = (f"いまの値動き：現在値を反映すると、前日終値より上で終わる確率は{p_live * 100:.0f}%です。"
                   f"計画の向き（{SIDE_LABEL[side]}）と逆に動いています。")
            at = next((idx for idx, c in enumerate(checks) if len(c) > 1 and c[1].startswith("指標")), len(checks))
            checks.insert(at, ["warn", msg])
    base_code, _, _, _, _, base_summary = decide(side, p, h.get("strength", 0), bt, stmt_level, zone,
                                                 big.get("tier", 0), None)
    c0 = closes[-1]
    hi = [hl["high"]["lo"], hl["high"]["mid"], hl["high"]["hi"]]
    lo = [hl["low"]["lo"], hl["low"]["mid"], hl["low"]["hi"]]
    plan = None
    if side:
        lv = levels(side, method, c0, hi, lo, tp) or levels(side, method, c0, hi, lo)
        if lv:
            e, x, ref, tgt = lv
            plan = {"side": side, "method": method, "method_label": METHOD_LABEL[method],
                    "tp": tp if tgt is not None else "close", "tp_label": TP_LABEL[tp if tgt is not None else "close"],
                    "entry": round(e, 3), "stop": round(x, 3), "ref": round(ref, 3),
                    "target": None if tgt is None else round(tgt, 3),
                    "target_pips": None if tgt is None else pips(abs(tgt - e)),
                    "rr": None if tgt is None else round(abs(tgt - e) / abs(e - x), 2),
                    "risk": round(abs(e - x), 3), "risk_pips": pips(abs(e - x)),
                    "ref_pips": pips(abs(ref - e)), "c0": round(c0, 3)}
    if plan:
        alts = []
        for k in TPS:
            lvk = levels(side, method, c0, hi, lo, k)
            st = bt["rules"][rule_key(method, k)][side]
            if lvk is None:
                continue
            alts.append({"tp": k, "label": TP_LABEL[k], "price": None if lvk[3] is None else round(lvk[3], 3),
                         "pips": None if lvk[3] is None else pips(abs(lvk[3] - lvk[0])),
                         "n": st.get("n", 0), "win": st.get("win"), "avg": st.get("avg"), "chosen": k == plan["tp"]})
        plan["targets"] = alts
    pos = live_position(side, method, plan, live) if plan else None
    if pos and pos["code"] == "broken" and code != "wait":
        code, summary = "wait", "見送りです（今日すでに損切りの水準に届いています）。"
    base = {"code": base_code, "summary": base_summary}
    if pos and pos["code"] == "broken" and base_code != "wait":
        base = {"code": "wait", "summary": "見送りです（今日すでに損切りの水準に届いています）。"}
    log_row = None
    if plan:
        log_row = {"s": side, "m": method, "e": plan["entry"], "x": plan["stop"], "t": plan["target"], "d": base_code}
    return {"available": True, "code": code, "label": DECISION_LABEL[code], "summary": summary,
            "base": base,
            "side": side, "p_up": p, "grade": g, "checks": checks, "plan": plan, "position": pos,
            "why": why(p, h.get("strength", 0), bt),
            "backtest": bt, "split_date": dates[bt["from"]] if bt.get("from") is not None else None,
            "cost": cost, "cost_pips": pips(cost), "pair": pair, "pair_name": PAIR_NAMES.get(pair, pair),
            "min_trades": MIN_TRADES, "log_row": log_row}


def add_timing(en, tm, live):
    """時間帯（1時間足）の分析を、チェック項目に足す（指標の欄の前に入れる）。"""
    if not en or not en.get("available") or not tm:
        return en
    rows = []
    if not tm.get("available"):
        rows.append(["info", "時間帯：" + tm.get("reason", "1時間足の分析ができません。")])
    else:
        adv = tm["advice"]
        if en.get("side"):
            rows.append(["ok" if adv.get("best") is not None else "info", "時間帯：" + adv["text"]])
        if live and tm.get("now_danger"):
            rows.append(["warn", f"いまは荒れやすい時間帯です（日本時間 {tm['now_h']}時台、ふだんの約{tm['now_ratio']}倍の値幅）。"
                                 "新規は、この時間が過ぎて落ち着いてからにします。", "hour"])
    checks = en["checks"]
    at = len(checks) - 1 if checks and checks[-1][0] == "info" and checks[-1][1].startswith("指標") else len(checks)
    en["checks"] = checks[:at] + rows + checks[at:]
    return en


def _set_code(en, code, summary=None):
    en["code"], en["label"] = code, DECISION_LABEL[code]
    if summary:
        en["summary"] = summary


def add_events(en, chk):
    """経済指標の予定（events.day_check の結果）を、判定とチェック項目に反映する（手入力の「指標」の欄と入れ替える）。"""
    if not en or not en.get("available") or chk is None:
        return en
    import events as EV
    checks = [c for c in en["checks"] if not (c[0] == "info" and c[1].startswith("指標"))]
    hols = chk.get("holidays") or []
    if hols:
        checks.append([
            "warn",
            f"休場：この日は{'・'.join(hols)}が休みです。取引が薄く、値が飛んだりスプレッドが広がったりしやすいので、入るなら数量を減らしてください。",
            "holiday",
        ])
    curs = "・".join(chk.get("currencies", []))
    a, b = chk.get("start"), chk.get("end")
    span = f"日本時間 {EV.jst(a)}〜{EV.jst(b)}" if a and b else "その日"
    high = [e for e in chk.get("items", []) if e["impact"] >= 3]
    mid = [e for e in chk.get("items", []) if e["impact"] == 2]
    mid_txt = ("（★2: " + "、".join(EV.describe(e) for e in mid[:4]) + "）") if mid else ""
    st = chk.get("state")
    if st == "unknown":
        checks.append(["info", f"指標：予定を取得できていません（{chk.get('reason', '')}）。発表30分前〜発表後15分の新規は避けてください。", "event"])
    elif st == "blackout":
        now_e = [e for e in high if e["state"] == "now"]
        checks.append(["ng", "指標：いまは重要指標の発表前後です（" + "、".join(EV.describe(e) for e in now_e)
                       + "）。発表の15分後までは、新規は見送ります。", "event"])
        if en["code"] != "wait":
            _set_code(en, "wait", "見送りです（重要指標の発表前後）。")
    elif st == "ahead":
        ahead = [e for e in high if e["state"] == "ahead"]
        checks.append(["warn", "指標：終値までに重要指標があります（" + "、".join(EV.describe(e) for e in ahead)
                       + f"）{mid_txt}。発表で損切りまで一気に動き、滑ることもあるので、数量を半分にするか、発表の30分前に手じまいします。", "event"])
        en["half"] = True
        if en["code"] == "go":
            _set_code(en, "small", en["summary"] + "終値までに重要指標があるため、数量は半分にします。")
    else:
        checks.append(["ok", f"指標：{span}に、{curs}の重要指標（★3）はありません{mid_txt}。", "event"])
    if st != "unknown" and high and en.get("log_row") and en["log_row"].get("d") == "go":
        en["log_row"]["d"] = "small"
    en["checks"] = checks
    en["events"] = chk
    return en


# ---------------------------------------------------------------- 記録（毎日の判断と答え合わせ）
def resolve_log(log, dates, closes, highs, lows, cost, hourly=None):
    import bigmove as B
    pos = {d: i for i, d in enumerate(dates)}
    n = len(dates)
    hourly = hourly or {}
    for e in log:
        en = e.get("en")
        if not en:
            continue
        i = pos.get(e["date"])
        if i is None or i + 1 >= n or highs[i + 1] is None or lows[i + 1] is None:
            continue
        if e.get("enr") is not None and not B.recheckable(i, n):
            continue
        hb = hourly.get(dates[i + 1])
        if hb:
            x = hourly_result(en["s"], en["m"], (en["e"], en["x"], None, en.get("t")), hb, cost)
        else:
            x = trade(en["s"], en["m"], en["e"], en["x"], highs[i + 1], lows[i + 1], closes[i + 1], cost, en.get("t"))
        e["enr"] = {"f": x is not None, "p": None if x is None else pips(x)}
    return log


def record(log):
    """判定ごとの、実際の結果（記録開始後）。"""
    out = {}
    for code in ("go", "small", "wait"):
        rows = [e for e in log if e.get("en") and e["en"].get("d") == code and e.get("enr") is not None]
        filled = [e["enr"]["p"] for e in rows if e["enr"]["f"]]
        out[code] = {"label": DECISION_LABEL[code], "days": len(rows), "filled": len(filled),
                     "win": sum(1 for x in filled if x > 0), "total": round(sum(filled), 1) if filled else 0.0}
    recent = [{"date": e["date"], "d": e["en"]["d"], "s": e["en"]["s"], "e": e["en"]["e"], "x": e["en"]["x"],
               "f": e["enr"]["f"], "p": e["enr"]["p"]}
              for e in log if e.get("en") and e.get("enr") is not None][-8:][::-1]
    return {"by": out, "recent": recent}
