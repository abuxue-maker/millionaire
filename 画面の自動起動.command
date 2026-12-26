#!/bin/zsh
# Mac にログインしたとき、画面のサーバーを窓なしで自動起動する設定を管理する（Finder のダブルクリック用）

cd -- "${0:A:h}" || {
  echo "フォルダに移動できませんでした。"
  echo ""
  printf "Enter キーを押すと閉じます…"
  read -r
  exit 1
}

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 が見つかりませんでした。"
  echo "Mac に Python 3 を入れてから、もう一度『画面の自動起動.command』を開いてください。"
  echo ""
  printf "Enter キーを押すと閉じます…"
  read -r
  exit 1
fi

/usr/bin/env python3 server_setup.py menu
STATUS=$?

if [ "$STATUS" -ne 0 ]; then
  echo ""
  echo "エラーで終了しました（終了コード: $STATUS）。"
  echo "上のメッセージを確認してください。"
  echo ""
  printf "Enter キーを押すと閉じます…"
  read -r
  exit "$STATUS"
fi
