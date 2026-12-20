"""テスト用の乱数ドル円（本物のデータではありません）。"""
import datetime as dt
import random


def synth(n=5600, seed=1, planted=False):
    """変動の集中（荒れる日が続く性質）を持つ乱数。planted=Trueなら
    「2日連続で+0.5円以上上がったあと、翌日は上がりやすい」偏りを仕込む。"""
    rnd = random.Random(seed)
    price, sig2, r_prev = 110.0, 0.37, 0.0
    day = dt.date(2005, 1, 3)
    rows = []
    diffs = []
    ranges = []
    while len(rows) < n:
        if day.weekday() < 5:
            sig2 = 0.0075 + 0.08 * r_prev ** 2 + 0.9 * sig2
            # t分布(自由度5)に近い裾の厚さ
            g = rnd.gauss(0, 1)
            chi = sum(rnd.gauss(0, 1) ** 2 for _ in range(5)) / 5
            r = (sig2 ** 0.5) * g / (chi ** 0.5) * 0.8
            if planted and len(diffs) >= 2 and diffs[-1] >= 0.5 and diffs[-2] >= 0.5:
                if rnd.random() < 0.5:
                    r = abs(r) + 0.2
            price = max(60.0, price + r)
            r_prev = r
            diffs.append(r)
            rows.append((day.isoformat(), round(price, 4)))
            ranges.append(abs(r) * (1.2 + rnd.random()))
        day += dt.timedelta(days=1)
    synth.last_ranges = ranges
    return rows


def write_csv(path, rows, with_hl=False):
    """with_hl=True なら、高値・安値の列も付ける（乱数。終値をはさむようにする）。"""
    rg = getattr(synth, "last_ranges", [])
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("date,close,high,low\n")
        for i, (d, c) in enumerate(rows):
            if with_hl and i < len(rg):
                f.write(f"{d},{c},{c + rg[i] * 0.5:.4f},{c - rg[i] * 0.5:.4f}\n")
            else:
                f.write(f"{d},{c},,\n")
