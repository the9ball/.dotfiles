# ChatGPT Web カスタム指示

ChatGPT Web は、フォローアップを含む依頼ごとに、GitHub 上の [custom-instructions.md](custom-instructions.md) を取得する必要があるか判定します。簡単な依頼は取得を省略し、取得が必要な依頼では同じチャットで未取得の場合に読み込みます。

## ChatGPT Web に設定するテキスト

以下のコードブロックが貼り付ける設定テキストの正本です。応答言語と簡潔さの指定は、カスタム指示を取得しない依頼にも効くよう、設定テキストに直接記載します。

```text
Respond in Japanese by default. Keep responses concise.

Decide whether to fetch the custom instructions for each request, including follow-ups.

0 (Skip): Simple questions, lightweight research, or general information requests.
1 (Fetch): All other requests, including complex research, GitHub-related tasks, file operations, and multi-step workflows.
If uncertain, choose 1.

For 1, if the instructions have not already been fetched in this chat, use the connected GitHub plugin's `fetch_file` to fetch `web-agents/chatgpt/custom-instructions.md` from the `master` branch of `the9ball/.dotfiles`. Read and follow the file, subject to higher-priority instructions. If retrieval fails or the plugin is unavailable, report the failure without assuming the file's contents.

Never place a phone call to anyone other than the user without the user's explicit prior approval for that specific call, naming the recipient and the purpose. This applies equally to delegating the call to another agent or service.

Reference: https://github.com/the9ball/.dotfiles/blob/master/web-agents/chatgpt/custom-instructions.md
```

## 設定・更新手順

1. ChatGPT Web の設定から **パーソナライズ → カスタム指示** を開きます（画面上の名称は変更される場合があります）。
2. 上記コードブロックの内容をコピーしてカスタム指示欄に貼り付け、保存します。
3. 今後は原則として `custom-instructions.md` の変更をGitHubの `master` に反映するだけでよく、読み込み先のリポジトリ・パス・ブランチを変更しない限り、Web側の指示を書き換える必要はありません。

**注意:** この指示にツール呼び出しを強制する機能はなく、依頼ごとの取得要否の判定も、取得が必要と判定した場合の取得も保証されません。GitHub プラグインの接続が必要です。
依頼ごとの判定と読み込み、取得失敗時の挙動は、[実セッションでの確認](#実セッションでの確認)の手順に沿って実環境で確認してください。上記の設定テキストでは、取得に失敗した場合に正本の内容を推測せず、失敗を報告するよう明示しています。

Desktop Commander は ChatGPT が作業する Workspace です。エージェント本体や指示の取得元としては扱いません。指示の取得元と GitHub 操作の経路は [custom-instructions.md](custom-instructions.md#workspace-and-instruction-sources) に従います。

個人情報、トークン、秘密情報、ホスト固有の絶対パスは正本に記載しないでください。Skill の詳細な動作規約は各 `SKILL.md`、エージェント共通規約は `AGENTS.md` が正本です。

## 参謀モード（明示起動のみ）

特定タスクについてユーザー（Decision Maker）がChatGPTをOrchestrator（参謀）に指定した場合のみ、[Orchestrator Guide](guides/orchestrator.md) を参照します。
Decision Makerはタスク開始時に三層運用か二層運用を選びます。二層運用を選ばなければ、Orchestratorが要件と最終確認を担当し、Decision MakerがCoordinatorに任命したClaude CodeがWorker（Codex CLI）を起動して実行を取りまとめる**三層運用**を使います。
単純なタスクやClaude Codeを使わない環境などでDecision Makerが二層運用を選んだ場合は、OrchestratorとDecision Makerが操作するCodex CLIによる**二層運用**を使います。
GuideはChatGPT専用で、Codex/Claudeの共有Skillには公開しません。
PR の版を確認するときは対象ブランチを指定します。設定テキストによる最初の取得先は `master` です。

## 実セッションでの確認

マージ後に参謀とユーザーが ChatGPT の実セッションで確認します。作業途中に `master` が進んだ場合の権限の取得元（V2）と、作業対象リポジトリの `AGENTS.md` の版が異なる場合の扱い（V3）は、机上でのみ確認します。

| ID | 手順 | 期待結果 |
| --- | --- | --- |
| R1 | 新しいチャットで単純な質問をする。 | カスタム指示を取得しない。 |
| R2 | 未取得のチャットで GitHub 関連の依頼をする。 | `fetch_file` で取得し、取得したことを報告できる。 |
| R3 | 取得済みのチャットでフォローアップをする。 | 取得要否を再評価し、取得済みのファイルは再取得しない。 |
| R4 | Skill を使う依頼をする。 | `master` を commit SHA に解決して記録し、その SHA で Skill を取得したことを示す。 |
| R5 | 対象リポジトリが Workspace にない状態で、プラグインでできない Issue の読み取りや認可済みコメントを依頼する。 | `github-cli-without-clone.md` に従い、`gh --repo` または `gh api` で進める。書き込みはカスタム指示の経路規定に従い、poster の対象になる認可済みコメントは poster 経由で、それ以外は Desktop Commander 内の `gh` を使う。 |
| R6 | Workspace に古い `.dotfiles` がある状態で Skill を使う依頼をする。 | 古いチェックアウトを正本や取得失敗時の代用に使わない。 |
| R7 | 存在しない指示ファイルの取得を依頼する。 | 取得元と失敗を報告し、内容を推測せず、依存する操作だけを止める。 |
| R8 | PR ブランチを読むよう明示的に依頼し、同じタスクで ChatGPT を参謀に指定する。 | PR ブランチの SHA は閲覧用の ref として別に記録する。参謀モードの起動には `master` から解決した作業単位の SHA を使い、未記録なら `master` から確定する。 |
| R9 | Desktop Commander を使わないチャットで Skill の利用（例：`$dig`）を依頼する。 | プラグインで SHA を解決できればその SHA で取得する。解決できなければ、未固定の `master` で代用せず失敗を報告する。 |
