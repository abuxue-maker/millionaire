# このリポジトリでの作業ルール

## GitHub の main の入れ替え
- `main` へ push する前（マージや直接の push を含む）に、何を変えるかを伝えて、必ずユーザーの確認を取る。確認なしで入れ替えない。
- 作業用のブランチ（`claude/...`）への push は、確認なしでよい。
- `main` を入れ替えたら、必ずサイト本体のリンクだけを渡す: https://abuxue-maker.github.io/millionaire/

## メモ
- `main` には自動更新（GitHub Actions）が毎時データを commit する。入れ替えの前に最新の `main` を取り込むこと。
- テストは `python3 -I test_analyze.py`、`python3 -I test_big.py`、`python3 -I test_entry.py`、`python3 -I test_timing.py`、`python3 -I test_events.py`、`python3 -I test_pairs.py`。
