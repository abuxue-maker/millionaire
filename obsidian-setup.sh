#!/bin/bash
# Mac で Claude Code を Obsidian の保管庫で使うための前準備。
# 使い方: bash obsidian-setup.sh [作業フォルダ]
# 作業フォルダを省略すると、常駐 Claude の設定(plist)から読み取る。
# 作るのは CLAUDE.md だけ。既存のファイルは上書き・削除しない。
set -u

PLIST="${CLAUDE_PLIST:-$HOME/Library/LaunchAgents/com.user.claude-discord.plist}"

ok()   { printf '✅ %s\n' "$1"; }
warn() { printf '⚠️  %s\n' "$1"; }
die()  { printf '❌ %s\n' "$1" >&2; exit 1; }

dir="${1:-}"
if [ -z "$dir" ] && [ -f "$PLIST" ]; then
  dir="$(plutil -extract WorkingDirectory raw -o - "$PLIST" 2>/dev/null)" || dir=""
fi
[ -n "$dir" ] || die '作業フォルダが分かりません。bash obsidian-setup.sh "フォルダの場所" のように指定してください。'
[ -d "$dir" ] || die "フォルダがありません: $dir"
ok "作業フォルダ: $dir"

# 上の階層に .obsidian があれば、保管庫の中だと分かる
p="$dir"; vault=""
while [ "$p" != "/" ] && [ "$p" != "." ]; do
  if [ -d "$p/.obsidian" ]; then vault="$p"; break; fi
  p="$(dirname "$p")"
done
if [ -n "$vault" ]; then
  ok "Obsidian の保管庫: $vault"
else
  warn "保管庫(.obsidian)が見つかりません。Obsidian に表示されない場所かもしれません。"
fi

tmp="$(mktemp "$dir/.setup-test.XXXXXX" 2>/dev/null)" \
  || die "書き込めません。「プライバシーとセキュリティ > フルディスクアクセス」を確認してください。"
rm -f "$tmp"
ok "書き込みできます"

if [ -e "$dir/CLAUDE.md" ]; then
  warn "CLAUDE.md はすでにあるので、変更しませんでした"
else
  cat > "$dir/CLAUDE.md" <<'RULES' || die "CLAUDE.md を作れませんでした"
# Obsidian での作業ルール

このフォルダは Obsidian の保管庫の中にあります。ファイルはすべてノートとして読まれます。

## 作業の進め方
- ECCから作業に合うスキルやエージェントを選び、何をなぜ使うかを提案する。
- 私がOKするまで、コードの作成やファイルの変更を始めない。

## 書き方
- 日本語で書く。ノートは Markdown(`.md`)で作る。
- ファイル名は内容が分かる日本語にする。`/ \ : * ? " < > | # ^ [ ]` は使わない。
- ノート同士は `[[ノート名]]` でつなぐ。タグは必要なときだけ付ける。
- 新しいノートの先頭には、次のプロパティを付ける。
  ```
  ---
  created: YYYY-MM-DD
  tags: []
  ---
  ```

## 守ること
- 新しいノートはこのフォルダの中に作る。同じ話題のノートがあれば、作る前に追記を検討する。
- このフォルダの外にあるノートは、頼まれたときだけ変更する。
- 削除・移動・名前の変更・大幅な書き換えは、先に対象を示して確認を取る。
- `.obsidian` フォルダ(Obsidian の設定)は触らない。
- パスワードや API キーをノートに書かない。

## 返事
- スマホで読むことが多いので、短くまとめる。
- 作業後は、作成・変更したノートの名前を伝える。
RULES
  ok "CLAUDE.md を作りました"
fi

if command -v claude >/dev/null 2>&1; then
  ok "Claude Code: $(claude --version 2>/dev/null </dev/null)"
else
  warn "claude コマンドが見つかりません"
fi

if pmset -g 2>/dev/null | grep -Eq 'SleepDisabled[[:space:]]+1'; then
  ok "スリープは無効です"
else
  warn "Mac がスリープすると接続が切れます(電源につなぎ、ふたを開けておいてください)"
fi

echo
if screen -ls 2>/dev/null | grep -Eq '[0-9]+\.claude[[:space:]]'; then
  ok "常駐 Claude が動いています。次はこれを実行してください:"
  echo "  screen -U -r claude"
else
  warn "常駐 Claude が見つかりません。次はこれを実行してください:"
  printf '  cd "%s" && claude\n' "$dir"
fi
echo "開いた画面で /remote-control と入力します。"
