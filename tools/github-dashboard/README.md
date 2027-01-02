# GitHub Issue/PR 監視ダッシュボード同期

対象リポジトリの open な Issue/PR を GitHub API で読み取り、監視台帳（担当チャットへの振り分け）と委任台帳（task_id・実装担当）を結合して、看板スペース表示用の `snapshot.json` を生成するスクリプトです。画面側の設計は [ui-design.md](ui-design.md) を参照してください。

1. 取得: API ヘルパーの読み取り専用コマンド（`pr-list`、`issue-list`、`checks`）で、対象リポジトリの open な Issue/PR と現行 head の check-runs を取得します。
2. 結合: Issue と PR の関係（Closes / Refs）をリポジトリごとに解決し、task 単位のカードにまとめます（同じ task_id の PR・Issue は1枚にまとめ、列は最も進んでいない構成要素に従います）。監視台帳から管理スレッド（chat_id）を、委任台帳から task_id と実装担当を引きます。委任台帳のキーは（リポジトリ, 番号）で、修飾のないエントリは `--ledger-repo` のリポジトリ宛て、`owner/repo` 修飾つきのエントリはそのリポジトリ宛てとして適用します。リポジトリ名の照合は大小文字を区別しないため、台帳側の修飾や `--ledger-repo` の大小文字が対象リポジトリと違っていても結合します（カード表示のリポジトリ名は設定どおりの表記のままです）。同番号でも他リポジトリの Issue/PR へは届きません。台帳に記録がない PR については、PR 本文の明示の宣言行（`task_id:` と `実装担当:`）を補完として読みます（台帳が正本で優先します）。
   - CI の判定は、`--required-checks` で必須チェック名を設定したリポジトリでのみ「成功」になり得ます。必須チェックが1つでも欠けていたり、対象 head の check-runs に失敗等が混ざっていたり、check-runs の取得が打ち切られていたりすれば「成功」にはしません。必須でないチェックの skipped / neutral は成功を妨げません（必須チェックの skipped は未完了扱いです）。必須チェック名を設定していないリポジトリでは、無関係なチェックの成功と区別できないため、常に「不明」として扱います（Ready・最終ゲート待ちには進みません）。
3. 判定: カードの列（未着手／実装中／レビュー待ち／Ready・最終ゲート待ち）は、Draft かどうかと PR 本文の ready check 記録（現行 head を対象とするセクションのうち、判定の証拠（成立の記録・席の判定・HOLD・非結果ステータス）を持つ最新セクションのみを評価し、証拠のないセクションは記録を置き換えません）と CI 実測から決めます。判定できない場合は楽観側に倒さずレビュー待ちにします。
4. 出力: 前回と内容が変わった場合だけ、snapshot を原子的に書き換えます。変化がなければ何もしません。

## 必要なもの

- Python 3（標準ライブラリのみ）
- 上記3コマンドを受け付け、`status` が 200 の JSON を返す GitHub API ヘルパー。ヘルパー自体と認証情報はこのリポジトリには含まれません。

## 設定

実行時設定はすべて引数か環境変数で渡します。リポジトリ内には実データ（snapshot の中身、台帳、チャットタイトル）とマシン固有のパスを置きません。

| 引数 | 環境変数 | 内容 | 必須 |
| --- | --- | --- | --- |
| `--gh-api` | `GH_DASHBOARD_GH_API` | API ヘルパーのパス | 必須 |
| `--watch-json` | `GH_DASHBOARD_WATCH_JSON` | 監視台帳 JSON のパス | 必須 |
| `--ledger-md` | `GH_DASHBOARD_LEDGER_MD` | 委任台帳 Markdown のパス | 必須 |
| `--ledger-repo` | `GH_DASHBOARD_LEDGER_REPO` | 委任台帳の修飾なしエントリが属するリポジトリ | 必須 |
| `--required-checks` | `GH_DASHBOARD_REQUIRED_CHECKS` | リポジトリごとの必須 CI チェック名。`owner/repo=name1,name2;owner2/repo2=name3` 形式。設定していないリポジトリの CI は常に「不明」になるため、Ready・最終ゲート待ちの判定が要るリポジトリには必須 | 任意 |
| `--titles-json` | `GH_DASHBOARD_TITLES_JSON` | chat_id → チャット名の JSON。省略時は snapshot と同じ場所の `chat_titles.json` | 任意 |
| `--snapshot` | `GH_DASHBOARD_SNAPSHOT` | 出力先 snapshot。省略時は `./snapshot.json` | 任意 |
| `--repos` | `GH_DASHBOARD_REPOS` | 対象リポジトリ（カンマ区切り）。既定値へリポジトリ名を埋め込まないため必須 | 必須 |

入力ファイルの形式:

- 監視台帳: `{"watches": [{"repo": "owner/name", "number": 123, "chat_id": "...", "note": "..."}]}`（`note` は任意）
- 委任台帳: PR 表（`| #番号 | task_id | 実装担当 | ... |`）と、`## task_id` 見出し＋`- 担当:` 行＋`- 対象:` 行を持つセクション。関係として読み取るのは、PR 表の第1セルと、セクションの `- 対象:` 行だけです。対象行では `owner/repo#番号`、`owner/repo Issue #番号`、無修飾の `Issue #番号` が使え（バッククォートで囲んだ修飾も同じ扱いです）、修飾なしは `--ledger-repo` のリポジトリ宛てになります。1つの節に対象行が複数あっても、1行に複数の参照があっても、すべて読み取ります。対象行以外の散文（状態・参考などの行）にある Issue への言及は、URL や Markdown リンクなどの装飾形も含め、関係として読み取りません。対象行の中でも、認識できないパスや URL（クエリやフラグメントを含むものも含みます）が直前に置かれた修飾なし参照は、誤割当を避けるためどのリポジトリにも割り当てません
- チャットタイトル: `{"<chat_id>": "<チャット名>"}`

## 実行する

```sh
python3 tools/github-dashboard/sync_dashboard.py \
  --gh-api /path/to/gh_api.py \
  --watch-json /path/to/github-watch.json \
  --ledger-md /path/to/delegation-ledger.md \
  --ledger-repo owner/repo \
  --repos owner/repo,owner/other \
  --snapshot /path/to/snapshot.json
```

成功すると `snapshot written: {...}`（件数サマリ）か `no change; snapshot left as-is` を表示します。取得に失敗した場合（対象リポジトリのいずれかでエラー、または一覧がページング上限で打ち切られた場合）は終了コード 1 で終わり、snapshot は書き換えません。自動再試行はしません。

## テスト

```sh
cd tools/github-dashboard
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s . -p "test_*.py"
```

テストはダミーデータだけを使い、API ヘルパーをスタブに差し替えるため、ネットワークにも実台帳にも触れません。ready check のセクション評価、Closes / Refs の解決と共有表示、CI 判定の主要ケースをカバーします。

## 運用メモ

- 現在の運用は Muse 側ワークスペースにある同等コピーで回しており、このリポジトリへの移行は段階的に行います。運用側の切り替えは別途行い、その際は実行時設定（台帳パス等）を移行先の環境に合わせて渡します。
- snapshot は GitHub と台帳からいつでも再生成でき、スクリプト自体は固有の状態を持ちません。
