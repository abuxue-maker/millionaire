#!/bin/zsh
# 手元の Mac だけで最新データを取得して画面を開く（Finder のダブルクリック用）

cd -- "${0:A:h}" || {
  echo "フォルダに移動できませんでした。"
  echo ""
  printf "Enter キーを押すと閉じます…"
  read -r
  exit 1
}

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 が見つかりませんでした。"
  echo "Mac に Python 3 を入れてから、もう一度『更新.command』を開いてください。"
  echo ""
  printf "Enter キーを押すと閉じます…"
  read -r
  exit 1
fi

# 自動起動が登録されていれば、新しいプログラムがあるときだけ入れ替える
/usr/bin/env python3 server_setup.py sync || true

if command -v caffeinate >/dev/null 2>&1; then
  caffeinate -i /usr/bin/env python3 local.py --lan
else
  /usr/bin/env python3 local.py --lan
fi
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
