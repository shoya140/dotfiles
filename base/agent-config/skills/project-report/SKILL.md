---
name: project-report
description: プロジェクトの状況 (コードの課題、Issue と PR、宙に浮いている作業) をサブエージェントで調べ直し、local/PROJECT_REPORT.md を丸ごと書き換える
disable-model-invocation: true
allowed-tools: Bash(python3 ~/.claude/skills/project-report/report.py *)
---

# プロジェクトの状況のレポート

今いるプロジェクトを調べ、`local/PROJECT_REPORT.md` を書き換える。

引数 (任意): $ARGUMENTS
重点、規模、外すものの指定として従う。

## 決まり

- 調べるだけにする。コードを直す、Issue や PR を閉じる、ブランチを消す、は頼まれてから別に行う。
- レポートは 1 つで、毎回すべて調べ直して書き換える。前のレポートから引き継ぐのは、項目の番号、初出の日、ユーザーが書いた「判断」と「調査への指示」だけで、`report.py` が行う。前のレポートの文を写さない。レポートを手で編集しない。
- 途中で止まったときは、前のレポートをそのまま残す。書き換えるのは最後の `write` だけ。

## 手順

以下の `report.py` は `python3 ~/.claude/skills/project-report/report.py` のこと。

1. 収集。scratchpad の下の新しい場所を run に決め、`report.py collect <run>` を打つ。コード、Issue、PR、ブランチ、GitHub の設定、前回の項目を、同じ時点でそろえる。
   - Issue や PR が「取れなかったもの」に出たら、続ける前にユーザーに伝える。
   - 週の使用量の残りで足りるかを、前回の使用量から見積もる。この値には同じ時間に動いていたほかの作業の分も入るので、ほかの調査と重なった回 (2026-12-16 など) の値は使わない。使える記録が無ければ、max での 1 人あたりの目安 (2026-12 の実測) として、Fable は Fable の枠の約 6 ポイント、Opus は全体の枠の 1 ポイント未満で見積もる。足りないとき、リセットまで 1 時間を切っているときは、規模を小さくするかをユーザーに聞く。
2. 分担。出力を見て担当を決める。

   | key の例 | 見るもの | covers |
   | --- | --- | --- |
   | `security-<部分>` | security | |
   | `quality-<部分>` | bug、performance、refactoring、test | |
   | `upkeep` | dependency、ci、docs | |
   | `issues-<n>` | Issue。一覧 1 つに 1 人 | `issues-<n>` |
   | `leftovers` | PR、ブランチ、途中の作業 | `prs`、`branches`、`works` |

   - コードの量に合わせて、大きい部分は分け、小さいものはまとめる。検証の担当 (4 つの担当に 1 人) を入れた人数を、この会話のワークフローの規模の目安に収める。規模の指定があればそれに従う。
   - 出力の「判定が要るものの数」にある一覧は、どれかの担当の covers に必ず入れる。0 件のものは要らない。
   - 前回の項目は、種類の合う担当の previous にすべて割り振る。
   - 前回浅かった所と、ユーザーからの指示は、担当の scope に入れる。
3. 調査と検証。Workflow を、scriptPath に `<run>/survey.js` (collect が写したもの)、args に次の形を渡して動かす。パスは絶対パスで書く。

   ```json
   {
     "run": "…",
     "skill": "<このスキルのフォルダ>",
     "root": "<プロジェクトのルート>",
     "areas": [
       {"key": "security-server", "title": "サーバーのセキュリティ", "scope": "見る部分と、特に見ること", "covers": [], "previous": ["P-001"]}
     ]
   }
   ```

   終わっていない担当があれば、その担当だけの areas でもう一度動かす。Workflow が使えないときは、`survey.js` と同じ依頼文で Agent を並べて起動する。
4. まとめ。`report.py merge <run>` を打ち、「見直すもの」に答える。
   - 判定や前回の項目の漏れは、自分で調べて `<run>/out/extra.json` に手引き (`agent-guide.md`) の形で足し、`check` を通す。
   - 優先度が高の項目は、`<run>/merged.json` の根拠を自分でも読む。
   - `<run>/lead.json` を書いて、もう一度 `merge` する。

   ```json
   {
     "points": ["今の状況の要点。3〜6 個"],
     "next": [{"ref": "P-001", "why": "先にやる理由"}, {"ref": "#12", "why": "…"}],
     "merge": [{"from": "P-009", "into": "P-004"}]
   }
   ```

   next は、効果の大きい順に 10 個まで。merge は、同じ課題が重なったときだけ書く。
5. 書き出し。`report.py write <run>` を打ち、できたレポートを読み通して、おかしな所があれば `out/` か `lead.json` を直して `merge` からやり直す。
6. 報告。前回からの変化、次にやるとよいこと、確かめられなかったことを短く伝える。
