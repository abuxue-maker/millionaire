#!/bin/zsh
# Mac から公開サイトの自動更新を管理する（Finder のダブルクリック用）

cd -- "${0:A:h}" || {
  echo "フォルダに移動できませんでした。"
  echo ""
  printf "Enter キーを押すと閉じます…"
  read -r
  exit 1
}

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 が見つかりませんでした。"
  echo "Mac に Python 3 を入れてから、もう一度『サイト自動更新.command』を開いてください。"
  echo ""
  printf "Enter キーを押すと閉じます…"
  read -r
  exit 1
fi

/usr/bin/env python3 site_update.py menu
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
