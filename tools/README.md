# tools

個人用の道具・スクリプトの置き場です。専用リポジトリは作らず、このリポジトリの `tools/` に集約します。リポジトリを分けると、権限付与（PAT の許可リスト、CI 用 secret、workflow の設置など）をリポジトリごとに回る必要があり、ワークスペースも分かれて個人用途ではかえって管理しづらいためです。

| 名前 | 用途 | 実行場所 | 入力 | 出力 |
| --- | --- | --- | --- | --- |
| [token-meter](token-meter/) | ChatGPT（Codex）と Claude の利用枠（5時間枠・週間枠）の使用率を取得し、署名付きメールで送る（任意でSlack通知） | PC（Windows / Linux / macOS） | 各公式 CLI のログイン状態 | 署名付きメール・任意のSlack通知 |
| [gmail-filters](gmail-filters/) | Bitwarden のラベル仕様から Gmail の既存フィルタへアドレスを追加する | Linux（WSL2 を含む） | Bitwarden の `gmail-label` 仕様 | Gmail フィルタの更新 |
| [github-dashboard](github-dashboard/) | 対象リポジトリの Issue/PR の状態と担当を結合し、看板表示用の snapshot を生成する | Muse VM | GitHub API（読み取り）と監視台帳・委任台帳 | snapshot.json |
| [muse-backup](muse-backup/) | Muse のメモリと常駐ファイルを災害復旧用にバックアップ／復元する | Muse VM（Linux） | Muse ホーム配下の常駐ファイル・メモリ | バックアップ zip とマニフェスト（ローカルファイル） |
| [presubmit](presubmit/) | PR の形式面の提出前自己確認（Closes/Refs、diff 統計、CI 要約、pin 追随候補）を要約出力する。任意利用の提出側支援で、push 前の必須チェックではない | エージェント環境（Linux） | GitHub API（読み取り、匿名）と任意で head 時点のローカル clone | 項目ごとの PASS / FAIL / 要確認 の要約（標準出力）と全ログ JSON |
| [pr-watch](pr-watch/) | 複数リポジトリの open な PR を監視し、AI エージェントのレビューが必要になったものと、レビュー後の新しいコメントを知らせる。レビューごとの一時的な clone の準備と片付けもする | PC（Windows / Linux） | GitHub API（読み取り）と、レビュー済み head・投稿したコメントの記録 | 通知（標準出力の 1 行） |

## リポジトリに入れてよいもの・いけないもの

- 入れてよいもの: 汎用スクリプトと、ダミーデータだけを使うテスト。
- 入れないもの: 実データ（snapshot の中身、台帳、利用量など）と実行時設定（実パス、実アドレス、鍵、トークン）。実行時設定は環境変数か引数で外から渡す形にし、既定値へ個人の値を埋め込まない。

各ツールの詳細は、それぞれのディレクトリの README を参照してください。
