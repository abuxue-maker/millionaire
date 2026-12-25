"""予想と実際のズレから学び、精度を上げる（標準ライブラリのみ）。

やること（すべて、その日より前のデータだけを使う「ウォークフォワード」で検証する）:
  1. 動きの大きさの予測を、回帰（HAR型: 直近1日・1週間・1か月の平均の値幅）で出す。
  2. 古いデータの重みを減らす（半減期は、成績が一番良いものを自動で選ぶ）。
  3. 「10回中8回」の範囲に実際は何回入ったかを見て、範囲を広げる／狭める（8割に合わせる）。
  4. 上下の確率の自信を、実績に合わせて直す（当たっていなければ、50%側に寄せる）。
採用ルール: 新しいやり方は、検証用の後半（学習に使っていない部分）で、旧やり方より成績が良いときだけ採用する。
"""
import math

HALF_LIVES = [None, 1260, 630, 315]     # 営業日。None=重みを減らさない／約5年／約2.5年／約1.25年
REFIT = 40                              # 何日ごとに学び直すか
CAL_WIN = 250                           # 範囲の補正に使う直近の日数
MULT_MIN, MULT_MAX = 0.6, 1.6           # 範囲を広げる／狭める倍率の限度
QS = (0.1, 0.5, 0.9)
HL_MIN = 30


# ---------------------------------------------------------------- 計算の道具
def solve(A, b):
    """連立方程式 A x = b（ガウスの消去法）。解けなければ None。"""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[piv][c]) < 1e-12:
            return None
        M[c], M[piv] = M[piv], M[c]
        for r in range(c + 1, n):
            f = M[r][c] / M[c][c]
            for k in range(c, n + 1):
                M[r][k] -= f * M[c][k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (M[r][n] - sum(M[r][k] * x[k] for k in range(r + 1, n))) / M[r][r]
    return x


def wquant(vals_w, qs):
    """重みつき分位点。vals_w は (値, 重み) のリスト。"""
    v = sorted(vals_w)
    tot = sum(w for _, w in v)
    out, acc, k = [], 0.0, 0
    for q in qs:
        target = q * tot
        while k < len(v) - 1 and acc + v[k][1] < target:
            acc += v[k][1]
            k += 1
        out.append(v[k][0])
    return out


def decay(half_life):
    return 1.0 if half_life is None else 0.5 ** (1.0 / half_life)


# ---------------------------------------------------------------- 1. 動きの大きさ（HAR型の回帰）
def range_series(closes, highs, lows):
    """日々の値幅の系列。高値・安値がほぼ揃っていれば高値−安値、なければ終値の前日比の絶対値。"""
    n = len(closes)
    have = sum(1 for h, l in zip(highs, lows) if h is not None and l is not None)
    use_range = have >= 0.95 * n
    r = [0.0] * n
    for i in range(n):
        if use_range and highs[i] is not None and lows[i] is not None:
            r[i] = highs[i] - lows[i]
        elif i > 0:
            r[i] = abs(closes[i] - closes[i - 1]) * (1.7 if use_range else 1.0)
    return r, use_range


def har_features(r):
    n = len(r)
    ps = [0.0]
    for x in r:
        ps.append(ps[-1] + x)
    mean = lambda a, b: (ps[b + 1] - ps[a]) / (b - a + 1)  # noqa: E731
    F = [None] * n
    for i in range(21, n):
        F[i] = [1.0, r[i], mean(i - 4, i), mean(i - 21, i)]
    return F


def har_scale(r, half_life, refit=REFIT, first=300):
    """各日 i の「翌日の値幅」の予想 s[i]。その日までに分かっていることだけで学んだ回帰を使う。"""
    n = len(r)
    F = har_features(r)
    d = decay(half_life)
    A = [[0.0] * 4 for _ in range(4)]
    b = [0.0] * 4
    done_j, last_i, coef = 20, None, None
    s = [None] * n
    for i in range(22, n):
        if i >= first and (coef is None or (i - first) % refit == 0):
            if last_i is not None:
                sc = d ** (i - last_i)
                A = [[v * sc for v in row] for row in A]
                b = [v * sc for v in b]
            for j in range(done_j + 1, i):          # 目標 r[j+1] は、i 以前に分かっている
                w = d ** (i - 1 - j)
                x = F[j]
                y = r[j + 1]
                for p in range(4):
                    b[p] += w * x[p] * y
                    for q in range(4):
                        A[p][q] += w * x[p] * x[q]
            done_j, last_i = i - 1, i
            Ar = [[A[p][q] + (1e-9 if p == q else 0.0) for q in range(4)] for p in range(4)]
            coef = solve(Ar, b)
        if coef is not None:
            pred = sum(c * x for c, x in zip(coef, F[i]))
            s[i] = max(pred, 0.3 * F[i][3], 1e-6)
    return s


# ---------------------------------------------------------------- 高値・安値の予想（新・旧）と成績
def range_walk(closes, highs, lows, s, h, half_life, start, refit=REFIT):
    """新方式（HAR＋直近重視）の予想を、各日 i（start 以降）について、その日までのデータだけで作る。"""
    n = len(closes)
    d = decay(half_life)
    rows, qs = [], None
    for i in range(start, n - h):
        if s[i] is None or highs[i + h] is None or lows[i + h] is None:
            continue
        if qs is None or (i - start) % refit == 0:
            uh, ul = [], []
            for j in range(22, i - h + 1):
                if s[j] is None or highs[j + h] is None or lows[j + h] is None:
                    continue
                w = d ** (i - h - j)
                uh.append(((highs[j + h] - closes[j]) / s[j], w))
                ul.append(((lows[j + h] - closes[j]) / s[j], w))
            if len(uh) < HL_MIN:
                continue
            qs = (wquant(uh, QS), wquant(ul, QS))
        if qs is None:
            continue
        c, sc = closes[i], s[i]
        rows.append({"i": i, "hi": [c + sc * q for q in qs[0]], "lo": [c + sc * q for q in qs[1]],
                     "H": highs[i + h], "L": lows[i + h]})
    return rows


def old_range_walk(closes, highs, lows, cellfn, h, start, refit=REFIT):
    """旧方式（同じ状態の日の、実際の値）の予想。"""
    n = len(closes)
    rows, cache = [], {}
    for i in range(start, n - h):
        cell = cellfn(i)
        if cell is None or highs[i + h] is None or lows[i + h] is None:
            continue
        key = (cell, (i - start) // refit)
        if key not in cache:
            pr = [(highs[j + h] - closes[j], lows[j + h] - closes[j]) for j in range(0, i - h + 1)
                  if cellfn(j) == cell and highs[j + h] is not None and lows[j + h] is not None]
            if len(pr) < HL_MIN:
                cache[key] = None
            else:
                hs, ls = sorted(a for a, _ in pr), sorted(b for _, b in pr)
                at = lambda v, q: v[min(len(v) - 1, int(q * len(v)))]  # noqa: E731
                cache[key] = ([at(hs, q) for q in QS], [at(ls, q) for q in QS])
        q = cache[key]
        if q is None:
            continue
        c = closes[i]
        rows.append({"i": i, "hi": [c + x for x in q[0]], "lo": [c + x for x in q[1]],
                     "H": highs[i + h], "L": lows[i + h]})
    return rows


def pinball(rows):
    """高値と安値の、3つの分位点の予想の誤差の平均（円）。小さいほど良い。"""
    if not rows:
        return None
    tot = 0.0
    for r in rows:
        for pred, act in ((r["hi"], r["H"]), (r["lo"], r["L"])):
            for tau, x in zip(QS, pred):
                e = act - x
                tot += max(tau * e, (tau - 1) * e)
    return tot / (len(rows) * 6)


def coverage(rows):
    """高値・安値が、予想の範囲（10%〜90%）に入った割合。"""
    if not rows:
        return None
    hi = sum(1 for r in rows if r["hi"][0] <= r["H"] <= r["hi"][2]) / len(rows)
    lo = sum(1 for r in rows if r["lo"][0] <= r["L"] <= r["lo"][2]) / len(rows)
    return {"high": hi, "low": lo, "n": len(rows)}


def side_mults(rows):
    """範囲の外側への、はみ出し具合から、上側・下側を広げる／狭める倍率を出す（直近 CAL_WIN 日）。"""
    rows = rows[-CAL_WIN:]
    out = {}
    if len(rows) < 100:
        return {"hi": (1.0, 1.0), "lo": (1.0, 1.0)}
    for key, act in (("hi", "H"), ("lo", "L")):
        up, dn = [], []
        for r in rows:
            lo_, mid, hi_ = r[key]
            if hi_ - mid > 1e-9:
                up.append((r[act] - mid) / (hi_ - mid))
            if mid - lo_ > 1e-9:
                dn.append((mid - r[act]) / (mid - lo_))
        q9 = lambda v: sorted(v)[min(len(v) - 1, int(0.9 * len(v)))] if v else 1.0  # noqa: E731
        out[key] = (min(MULT_MAX, max(MULT_MIN, q9(up))), min(MULT_MAX, max(MULT_MIN, q9(dn))))
    return out


def apply_mults(rows, m):
    out = []
    for r in rows:
        nr = dict(r)
        for key in ("hi", "lo"):
            lo_, mid, hi_ = r[key]
            nr[key] = [mid - m[key][1] * (mid - lo_), mid, mid + m[key][0] * (hi_ - mid)]
        out.append(nr)
    return out


# ---------------------------------------------------------------- 上下の確率（直近重視と、自信の補正）
def dir_run(s, half_life, start, ensemble, ks):
    """上下の確率を、直近重視で出す。(各日の予想の一覧, いまの確率, いまの全体の割合) を返す。"""
    d = decay(half_life)
    cnts = {k: {} for k in ks}
    up = tot = 0.0
    rows = []
    kmax = max(ks)

    def add(i):
        nonlocal up, tot
        for k in ks:
            if i >= k:
                a = cnts[k].setdefault("".join(s[i - k:i]), [0.0, 0.0])
                a[0 if s[i] == "U" else 1] += 1
        up += s[i] == "U"
        tot += 1

    def decay_all():
        nonlocal up, tot
        if d == 1.0:
            return
        for k in ks:
            for a in cnts[k].values():
                a[0] *= d
                a[1] *= d
        up *= d
        tot *= d

    for i in range(kmax, len(s)):
        if i >= start:
            p, _ = ensemble(cnts, up / tot, s[i - kmax:i])
            rows.append((p, up / tot, 1.0 if s[i] == "U" else 0.0))
        decay_all()
        add(i)
    p_now, _ = ensemble(cnts, up / tot, s[-kmax:])
    return rows, p_now, up / tot


def fit_lambda(rows):
    """予想 p と実際 u（上=1）から、自信の倍率 λ（0〜1）を出す。p' = 全体の割合 + λ(p − 全体の割合)。"""
    num = sum((u - b) * (p - b) for p, b, u in rows)
    den = sum((p - b) ** 2 for p, b, u in rows)
    if den <= 1e-12:
        return 1.0
    return min(1.0, max(0.0, num / den))


def brier(rows, lam=1.0):
    if not rows:
        return None
    return sum((b + lam * (p - b) - u) ** 2 for p, b, u in rows) / len(rows)


# ---------------------------------------------------------------- まとめ
def learn_direction(s, ensemble, ks, p_old):
    """上下の確率の学習。採用するときだけ、新しい確率を返す。"""
    e0 = int(len(s) * 0.7)
    runs = {H: dir_run(s, H, e0, ensemble, ks) for H in HALF_LIVES}
    n = len(runs[None][0])
    cut = int(n * 0.6)
    best = min(HALF_LIVES, key=lambda H: brier(runs[H][0][:cut]) or 9)
    lam = fit_lambda(runs[best][0][:cut])
    new_b = brier(runs[best][0][cut:], lam)
    old_b = brier(runs[None][0][cut:], 1.0)
    adopted = new_b is not None and old_b is not None and new_b < old_b * 0.999   # 誤差が0.1%以上減るときだけ
    lam_all = fit_lambda(runs[best][0])
    p_now, base_now = runs[best][1], runs[best][2]
    p_new = base_now + lam_all * (p_now - base_now)
    return {"adopted": adopted, "half_life": best, "lambda": round(lam_all, 3),
            "brier_new": None if new_b is None else round(new_b, 5),
            "brier_old": None if old_b is None else round(old_b, 5),
            "n_eval": n - cut, "p_new": round(p_new, 4), "p_old": round(p_old, 4)}


def learn_range(closes, highs, lows, cellfn):
    """高値・安値の予想の学習。新方式が旧方式より良いときだけ採用する。"""
    n = len(closes)
    r, use_range = range_series(closes, highs, lows)
    e0 = int(n * 0.7)
    scales = {H: har_scale(r, H) for H in HALF_LIVES}
    walks = {(H, h): range_walk(closes, highs, lows, scales[H], h, H, e0) for H in HALF_LIVES for h in (1, 2)}
    olds = {h: old_range_walk(closes, highs, lows, cellfn, h, e0) for h in (1, 2)}
    # 比較は、新旧ともに予想がある日だけで行う
    def common(h, rows_new):
        have_old = {x["i"] for x in olds[h]}
        have_new = {x["i"] for x in rows_new}
        return [x for x in rows_new if x["i"] in have_old], [x for x in olds[h] if x["i"] in have_new]
    # 前半（60%）で半減期を選び、後半（40%）で旧方式と比べる
    def split(rows):
        c = int(len(rows) * 0.6)
        return rows[:c], rows[c:]
    score = {}
    for H in HALF_LIVES:
        tot = 0.0
        for h in (1, 2):
            nw, od = common(h, walks[(H, h)])
            tot += pinball(split(nw)[0]) or 9
        score[H] = tot
    best = min(HALF_LIVES, key=lambda H: score[H])
    loss_new = loss_old = 0.0
    cov_before = cov_after = None
    for h in (1, 2):
        nw, od = common(h, walks[(best, h)])
        first, last = split(nw)
        m = side_mults(first)
        adj_last = apply_mults(last, m)
        od_last = split(od)[1]
        loss_new += pinball(adj_last) or 9
        loss_old += pinball(od_last) or 9
        if h == 1:
            cov_before, cov_after = coverage(last), coverage(adj_last)
    adopted = loss_new < loss_old * 0.999
    # 最終の予想（全期間で学んだもの）
    finals = {}
    s = scales[best]
    for h in (1, 2):
        rows = walks[(best, h)]
        m = side_mults(rows)
        d = decay(best)
        uh, ul = [], []
        for j in range(22, n - h):
            if s[j] is None or highs[j + h] is None or lows[j + h] is None:
                continue
            w = d ** (n - 1 - h - j)
            uh.append(((highs[j + h] - closes[j]) / s[j], w))
            ul.append(((lows[j + h] - closes[j]) / s[j], w))
        if len(uh) < HL_MIN or s[n - 1] is None:
            finals[h] = None
            continue
        qh, ql = wquant(uh, QS), wquant(ul, QS)
        c0, sc = closes[-1], s[n - 1]
        row = {"hi": [c0 + sc * q for q in qh], "lo": [c0 + sc * q for q in ql]}
        row = apply_mults([row], m)[0]
        finals[h] = {"hi": row["hi"], "lo": row["lo"], "n": len(uh), "mult": m,
                     "cov_recent": coverage(rows[-CAL_WIN:])}

    def _rt_base(h):
        if adopted:
            rows = walks[(best, h)]
            out, m = {}, None
            for k, row in enumerate(rows):
                if m is None or k % REFIT == 0:
                    m = side_mults(rows[max(0, k - CAL_WIN):k])
                adj = apply_mults([row], m)[0]
                out[row["i"]] = {"hi": adj["hi"], "lo": adj["lo"]}
            return out
        return {row["i"]: {"hi": row["hi"], "lo": row["lo"]} for row in olds[h]}

    return {"adopted": adopted, "half_life": best, "use_range": use_range,
            "loss_new": round(loss_new, 5), "loss_old": round(loss_old, 5),
            "cov_before": cov_before, "cov_after": cov_after, "finals": finals,
            "_rt": {"scale": s, "base1": _rt_base(1), "base2": _rt_base(2), "r": r}}
