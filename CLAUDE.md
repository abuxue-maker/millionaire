# このリポジトリでの作業ルール

## GitHub の main の入れ替え
- `main` へ push する前（マージや直接の push を含む）に、何を変えるかを伝えて、必ずユーザーの確認を取る。確認なしで入れ替えない。
- 作業用のブランチ（`claude/...`）への push は、確認なしでよい。
- `main` を入れ替えたら、必ず次のリンクを渡す。
  - Pages の設定: https://github.com/abuxue-maker/millionaire/settings/pages
  - サイト本体: https://abuxue-maker.github.io/millionaire/
  - 自動更新の実行履歴: https://github.com/abuxue-maker/millionaire/actions

## メモ
- `main` には自動更新（GitHub Actions）が毎時データを commit する。入れ替えの前に最新の `main` を取り込むこと。
- テストは `python -I test_analyze.py`、`python -I test_big.py`、`python -I test_entry.py`。
