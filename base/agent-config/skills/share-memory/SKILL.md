---
name: share-memory
description: プロジェクトの auto memory を Dropbox の共有フォルダに移して、ほかの Mac と同じメモリを使えるようにする。「このプロジェクトのメモリを共有して」と頼まれたときに使う。
---

# プロジェクトのメモリを共有する

共有フォルダは `~/Library/CloudStorage/Dropbox/active/config/claude/memory/<名前>`。
<名前> は、プロジェクトのルートの実際のパス (シンボリックリンクをたどった先) が `~/Library/CloudStorage/Dropbox/active/` の中ならそこからの相対パス (例: `src/www/peco-generator`)、外ならホームからの相対パスに `home/` を付けたもの (例: `home/dotfiles`)。

1. プロジェクトのルートを決める。git のリポジトリなら本体のルート (worktree の中にいても本体の方。`git rev-parse --path-format=absolute --git-common-dir` の親)、そうでなければ今のディレクトリ。
2. 共有フォルダを作る。
3. この Mac の元のメモリ (`~/.claude/projects/` と `~/.claude-api/projects/` の中の、ルートのパスの英数字以外を `-` にした名前のフォルダの `memory/`) にファイルがあれば、共有フォルダにコピーする。同じ名前のファイルがすでにあれば上書きせず、中身を比べてまとめる。MEMORY.md は足りない行だけ足す (4 の目印の行は写さない)。マシン固有の値 (シミュレータの UDID、インストール先のパスなど) が書かれていれば、調べ方に書き換える。元のファイルは消さない。
4. 元のフォルダの MEMORY.md の先頭に、次の目印の行を足す (もうあれば足さない。`~/.claude/projects/` の方は、無ければ作る)。5 の設定が消えると、Claude はエラーを出さずに元のフォルダを使い始めるので、それに気づくため。

   ```
   - このフォルダは使わない。共有フォルダの設定 (`.claude/settings.local.json` の `autoMemoryDirectory`) が消えているので、ここには書かず、最初の返事でユーザーに伝えて /share-memory を頼む
   ```
5. ルートの `.claude/settings.local.json` (なければ作る) に `"autoMemoryDirectory": "~/Library/CloudStorage/Dropbox/active/config/claude/memory/<名前>"` を足す。ほかの設定は消さない。
6. 開いているセッションを起動し直すよう伝える。プロジェクトが Dropbox の外なら、ほかの Mac でもこのスキルを使うよう伝える。
