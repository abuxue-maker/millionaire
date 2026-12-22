#!/usr/bin/env python3
"""財務大臣の記者会見要旨を取得し、為替に関する発言の警戒度(0〜4)を付ける（標準ライブラリのみ）。

取得元: 財務省「大臣等記者会見」 https://www.mof.go.jp/public_relations/conference/YYYYMM.html
  月ごとの一覧ページ → 各会見ページ（my20261015.html の形）。
採点の対象は、大臣の発言（冒頭発言と「答)」）だけ。記者の質問（「問)」）は対象外。
警戒度は、キーワード辞書による機械的な判定。文脈を理解した判定ではない。
結果は statements.json に保存。画面には、発言の本文ではなく、日付・警戒度・該当語・リンクだけを出す。
取得に失敗したときは、前回の内容を残して正常終了する。
"""
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.request
from html.parser import HTMLParser

BASE = "https://www.mof.go.jp/public_relations/conference/"
UA = {"User-Agent": "Mozilla/5.0 (compatible; usdjpy-compass/1.0)"}
ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "statements.json")
KEEP_DAYS = 45         # 保存する期間
LOOKBACK_DAYS = 21     # 新しく取りに行く期間
MAX_NEW = 12           # 1回の実行で取得する会見数の上限

LEVEL_LABEL = {0: "言及なし", 1: "言及あり", 2: "注視", 3: "強い警戒", 4: "最大級の警戒"}

FX_WORDS = re.compile(r"為替|円安|円高|介入|(?<![ァ-ヶー])(?:ドル|レート)|(?<!デジタル)(?<!暗号)通貨")
# 介入の実施を否定する表現（「介入を行った事実はございません」など）
DENY_ACT = re.compile(r"^[^、。]{0,16}(?:ない|ません|なかっ|せず|おらず)")
# 警戒度ごとの辞書（上のレベルから順に判定し、最大値を採る）
RULES = [
    (4, "断固たる措置", re.compile(r"断固(たる|として)")),
    (4, "介入の実施", re.compile(r"(為替)?介入を?(実施|行[いっ]た|行いました|いたしました)")),
    (4, "あらゆる手段・措置", re.compile(r"あらゆる(手段|措置)")),
    (4, "レートチェック", re.compile(r"レートチェック")),
    (3, "あらゆる選択肢", re.compile(r"あらゆる選択肢")),
    (3, "過度な変動", re.compile(r"過度な(変動|動き)|行き過ぎ")),
    (3, "投機", re.compile(r"投機")),
    (3, "無秩序な動き", re.compile(r"無秩序")),
    (3, "必要な対応をとる", re.compile(r"必要(な|に応じ).{0,6}(対応|措置).{0,6}(取|と[るり]|講じ)")),
    (2, "高い緊張感", re.compile(r"(高い)?緊張感")),
    (2, "一方的・急激な動き", re.compile(r"一方的|急激|急速")),
    (2, "強い懸念", re.compile(r"(強い|強く|深い).{0,4}(懸念|危機感)")),
    (2, "ファンダメンタルズ", re.compile(r"ファンダメンタルズ")),
    (2, "注視", re.compile(r"注視|注意深く")),
    (1, "為替への言及", re.compile(r"為替|円安|円高")),
]
# 「コメントしない」型の定型句は、警戒の表明ではないので、その文は最大でレベル1にする
NO_COMMENT = re.compile(r"コメント.{0,6}(控え|しない|いたしません|できません)|お答え.{0,6}(控え|できません)|申し上げ(る|られ)ません|差し控え")


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        if tag in ("p", "br", "div", "li", "tr", "h1", "h2", "h3"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.skip:
            self.skip -= 1
        if tag in ("p", "div", "li", "tr"):
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(src):
    p = _Text()
    p.feed(src)
    text = html.unescape("".join(p.out)).replace("　", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    return [ln for ln in lines if ln]


def minister_sentences(lines):
    """大臣の発言（冒頭発言・答）だけを文に分けて返す。記者の質問（問）は除く。"""
    mode = "a"        # 冒頭発言は大臣の発言
    out = []
    for ln in lines:
        if re.match(r"^[【\[]?\s*冒頭発言", ln):
            mode = "a"
            continue
        if re.match(r"^[【\[]?\s*質疑応答", ln):
            mode = "q"
            continue
        if re.match(r"^問[)）]", ln):
            mode = "q"
            continue
        if re.match(r"^答[)）]", ln):
            mode = "a"
            ln = ln[2:]
        if mode == "a":
            out.extend(s for s in re.split(r"(?<=[。！？])", ln) if s.strip())
    return out


def score(sentences):
    """(警戒度, 該当語のリスト) を返す。為替に関係する文だけを対象にする。"""
    level, hits = 0, []
    for i, s in enumerate(sentences):
        # 直前の文も含めて、為替の話題かどうかを見る（「その点は…」のような受け答えを拾う）
        ctx = sentences[i - 1] + s if i else s
        if not FX_WORDS.search(ctx):
            continue
        cap = 1 if NO_COMMENT.search(s) else 4
        for lv, name, rx in RULES:
            if name == "介入の実施":
                matched = any(not DENY_ACT.search(s[m.end():]) for m in rx.finditer(s))
            else:
                matched = bool(rx.search(s))
            if matched:
                lv = min(lv, cap)
                if lv > 0:
                    level = max(level, lv)
                    if lv >= 2 and name not in hits:
                        hits.append(name)
    return level, hits


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def list_links(listing_html):
    """一覧ページから、財務大臣の会見ページへのリンクを (日付, タイトル, URL) で返す。

    実際の一覧では、リンクの文字は日付だけ（例「10月30日」）で、「片山財務大臣…の概要」はそのすぐ後ろに書かれている。
    そこで、リンクの文字とその直後の文字（次のリンクの手前まで）を合わせて、「財務大臣」を含むものだけを採る。
    ファイル名は my20261030.html（同じ日に複数あると my20250912a.html）。文字が空のリンクは除く。
    """
    anchors = list(re.finditer(r'<a\s[^>]*href="([^"]*?my(\d{8})[a-z]?\.html)"[^>]*>(.*?)</a>', listing_html, re.S))
    nxt = re.compile(r"<a\s|</li>|</tr>|</ul>|</table>")
    found = {}
    for m in anchors:
        href, ymd = m.group(1), m.group(2)
        inner = re.sub(r"<[^>]+>", "", m.group(3))
        inner = re.sub(r"\s+", " ", html.unescape(inner)).strip()
        if not inner:
            continue
        tail = listing_html[m.end(): m.end() + 400]
        cut = nxt.search(tail)
        tail = tail[: cut.start()] if cut else tail
        tail = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", tail))).strip()
        title = (inner + " " + tail).strip()
        if "財務大臣" not in title:
            continue
        if href.startswith("http"):
            url = href
        elif href.startswith("/"):
            url = "https://www.mof.go.jp" + href
        else:
            url = BASE + href
        found[url] = (f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}", title)
    return sorted(((d, t, u) for u, (d, t) in found.items()), reverse=True)


def months_back(today, n=2):
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def load_prev():
    try:
        with open(OUT, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"items": []}


def main():
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date()
    prev = load_prev()
    known = {it["url"]: it for it in prev.get("items", [])}
    errors, links = [], []
    for ym in months_back(today):
        try:
            links += list_links(http_get(f"{BASE}{ym}.html"))
        except Exception as e:  # noqa: BLE001
            errors.append(f"一覧{ym}: {e}")
    since = (today - dt.timedelta(days=LOOKBACK_DAYS)).isoformat()
    n_new = 0
    for d, title, url in links:
        if d < since or url in known or n_new >= MAX_NEW:
            continue
        try:
            time.sleep(1.0)
            lines = html_to_text(http_get(url))
            level, hits = score(minister_sentences(lines))
            known[url] = {"date": d, "title": title, "url": url, "level": level, "hits": hits}
            n_new += 1
        except Exception as e:  # noqa: BLE001
            errors.append(f"{d}: {e}")
    keep_from = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
    items = sorted((it for it in known.values() if it["date"] >= keep_from),
                   key=lambda it: it["date"], reverse=True)
    ok = bool(links) and not any(e.startswith("一覧") for e in errors)
    result = {
        "updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "ok": ok,
        "error": " / ".join(errors)[:300] if errors else "",
        "items": items,
    }
    if not links and not prev.get("items"):
        result["ok"] = False
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(f"発言: 新規{n_new}件 / 保存{len(items)}件 / ok={result['ok']} {result['error']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
