---
name: check
description: "millionaire の変更を確認する。全テストの同時実行、git diff の確認、必要なら ECC の Python レビューまで行う。コードを変えた後、commit や push の前、『確認して』『テストして』と言われたときに使う。"
---

# check

millionaire の変更を次の手順で確認する。

## 手順

1. **差分の確認**: `git status --short` と `git diff HEAD` を全部読み、`git diff HEAD` に出ない新しいファイルも読む。指示していないファイル、自動更新のデータファイル、秘密の情報が混ざっていないかを見る。
2. **全テストの同時実行**: `python3 -I .claude/skills/check/run_tests.py` を実行して全テストを同時に確認する。
3. **Python レビュー（条件付き）**: 変更した `.py` の行数（追加と削除の合計、新しいファイルも含む）が `.claude/skills/check/config.json` の `review_min_changed_lines` 以上なら、`ecc:python-reviewer` エージェントに差分を見てもらう。指摘は Claude が実際のコードで確かめてから採用する。
4. **結果の報告**: 結果を 3 行で報告する。失敗、省いたこと、ユーザーの判断が要ることは、3 行を超えても必ず書く。

## 注意

- このスキルは `commit` も `push` もしない。
- 失敗したテストを `skip` に入れて成功扱いにしない。

## config.json の項目と初期値

| 項目 | 初期値 | 意味 |
| --- | --- | --- |
| `pattern` | `"test_*.py"` | リポジトリの一番上から探すテストファイル名のパターン |
| `skip` | `[]` | 実行から除外するテストファイル名の一覧 |
| `timeout_seconds` | `180` | テスト 1 本あたりの制限時間（秒） |
| `max_parallel` | `0` | 同時実行数の上限（`0` は CPU 数 - 1、最低 1） |
| `failure_lines` | `40` | 失敗・時間切れ時に表示する出力末尾の行数 |
| `review_min_changed_lines` | `50` | `ecc:python-reviewer` を呼ぶ `.py` 変更行数（追加と削除の合計）の下限 |
