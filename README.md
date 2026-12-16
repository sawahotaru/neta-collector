# neta-collector

note 記事のネタ候補を毎朝集めるための収集スクリプトです。
GitHub Actions で RSS と TDnet（適時開示）を巡回し、キーワードで絞り込んだ結果を `data/` にコミットします。
Claude のスケジュールタスクは `data/latest.md` だけを読んで要約するので、検索やページ取得にかかるトークンを大きく減らせます。

## 流れ

1. 毎朝 5:30 JST に GitHub Actions が `collect.py` を実行します。
2. 直近48時間の記事から、AI・ロボット・IT のキーワードに合うものを残します。
3. 見出しの重複と、過去7日に出した記事を除外します。
4. `data/latest.md`（モデル向けの軽量版）と `data/latest.json` をコミットします。
5. 6:52 JST に Claude のタスクが `latest.md` を読み、7件に絞ってスマホに届けます。

## ファイル

| ファイル | 内容 |
|---|---|
| `feeds.yaml` | 巡回先・キーワード・除外語。ここを編集して調整する |
| `collect.py` | 収集スクリプト |
| `data/latest.md` | 当日の候補（Claude が読む） |
| `data/latest.json` | 当日の候補（詳細） |
| `data/archive/` | 日別の記録 |
| `data/history.json` | 再掲防止の記録（7日分） |

## 初回セットアップ

1. このリポジトリを **public** で作成し、ファイル一式を push します（private にする場合は下の注意を参照）。
2. Actions タブで `collect-neta` を開き、**Run workflow** で手動実行します。
3. `data/latest.md` の末尾にある「取得失敗」を確認します。失敗したフィードは URL を直すか `feeds.yaml` から外します。

## 調整のしかた

- 拾いすぎるとき: `feeds.yaml` の総合ニュース系を `filter: true` にする、`exclude` に語を足す
- 拾い漏れがあるとき: `keywords` に語を足す、専門メディアを `filter: false` で追加する
- 期間を変える: ワークフローの `--hours` を変更する

## 注意

- **TDnet**: TDnet 本体は robots.txt で自動取得が禁止されているため、非公式の TDnet WEB-API（webapi.yanoshin.jp）を使っています。個人運営のサービスなので、止まる可能性があります。安定させたい場合は J-Quants API の TDnet アドオン（有料）に切り替えてください。
- **フィードの URL**: 失敗したフィードは `data/latest.md` 末尾の「取得失敗」に出ます。ニュースイッチ、ロボットダイジェスト、Ledge.ai は RSS がないため対象外です。
- **private リポジトリにする場合**: Claude のタスクから読むには、タスク側にリポジトリへのアクセスが必要です。public なら URL を読むだけで済みます。ここに置くのは公開ニュースの見出しとリンクだけです。

## ローカルでのテスト

```bash
pip install -r requirements.txt
python -m unittest discover tests   # ネットワーク不要
python collect.py --out /tmp/out    # 実際に取得
```
