# このリポジトリでの作業ルール

## GitHub の main の入れ替え
- `main` へ push する前（マージや直接の push を含む）に、何を変えるかを伝えて、必ずユーザーの確認を取る。確認なしで入れ替えない。
- 作業用のブランチ（`claude/...`）への push は、確認なしでよい。
- `main` を入れ替えたら、必ずサイト本体のリンクだけを渡す: https://abuxue-maker.github.io/millionaire/

## メモ
- `main` には自動更新（GitHub Actions）が毎時データを commit する。入れ替えの前に最新の `main` を取り込むこと。
- テストは `test_*.py` の全部（2026-12-26 時点で10本）。`python3 -I .claude/skills/check/run_tests.py` で同時に実行する。変更の確認は、差分の確認も含む `check` スキル（`/check`）で行う。

## 役割分担（作業はできるだけ Gemini、決めることと確認は Claude）
- 実装、見た目や不具合の直し、テスト、説明書の更新、案出しは Gemini に任せる（ユーザーの希望、2026-12-23）。方針の決定、指示書、差分の確認、テストの実行は Claude がやる。
- 流れ:
  1. Claude が設計し、変えるファイル・仕様・触ってはいけない所を指示書に書く。
  2. `git status` で作業前の状態を確かめてから、このフォルダで Gemini を動かす:
     `~/.local/bin/agy --model gemini-4-neon-high --mode accept-edits -p "<指示書>" </dev/null`
  3. Claude が `git diff` を全部読み、`check` スキルで全テストを実行する。Gemini の「できました」だけで完了にしない。
  4. 問題があれば、`--continue` を付けて同じ会話の Gemini に直させ、3 をやり直す。Claude が直すのは、1〜2行で済むときと、Gemini が2回続けて直せなかったときだけ。
- 指示書には「コマンドは実行しない、commit と push はしない、自動更新のデータファイルは触らない」と必ず書く。
- `--dangerously-skip-permissions` は使わない。
- パスワードや API キーなどの秘密の情報は、Gemini に渡さない。
- `agy` が動かないとき（ログイン切れ、利用上限など）は、ユーザーに伝えてから Claude が作業する。
