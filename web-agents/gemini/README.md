# Gemini カスタム指示

Gemini は、フォローアップを含む依頼ごとに、[custom-instructions.md](custom-instructions.md) を読む必要があるか判定します。簡単な依頼は読み込みを省略し、必要な依頼では、このチャットに Import code で取り込まれた `the9ball/.dotfiles` のスナップショットから読み込みます。取り込み元は `master` の明示 URL `https://github.com/the9ball/.dotfiles/tree/master` に限ります。出所が `master` と確認できないスナップショットや別 branch 由来のスナップショットは資料として扱い、運用指示として読み込まず、依存する操作を止めて `master` からの取り込み直しを依頼します。ユーザーが明示的に別 branch の閲覧を依頼した場合は、その依頼の資料として読むことはできますが、運用正本にはしません。同じチャットで読み込み済みでも、ユーザーが `master` から取り込み直した場合、または `master` 由来スナップショットの再読を指示した場合は読み直し、読み直した版に従います。別 branch 由来または出所が確認できないスナップショットの再 import や再読の指示では運用正本を切り替えず、資料として扱い、依存する操作を止めて `master` からの取り込み直しを依頼します。同一チャットでの再 import による置換は公式に保証されていないため、置換できない場合は新規チャットで最新の `master` を取り込み直します。

## Gemini に設定するテキスト

以下のコードブロックが「Instructions for Gemini」に貼り付ける設定テキストの正本です。応答言語と簡潔さの指定は、カスタム指示を読み込まない依頼にも効くよう、設定テキストに直接記載します。

```text
Respond in Japanese by default. Keep responses concise.

Decide whether to read the custom instructions for each request, including follow-ups.

0 (Skip): Simple questions, lightweight research, or general information requests.
1 (Read): All other requests, including complex research, GitHub-related tasks, file operations, and multi-step workflows.
If uncertain, choose 1.

For 1, if the instructions have not already been read in this chat: if the `the9ball/.dotfiles` repository has been imported into this chat with Import code, read `web-agents/gemini/custom-instructions.md` from the imported snapshot and follow it, subject to higher-priority instructions. Only a snapshot imported from the `master` branch URL `https://github.com/the9ball/.dotfiles/tree/master` counts as the operating instructions. If the snapshot's origin cannot be confirmed as `master`, or it came from another branch, treat its contents only as reference material: do not load it as operating instructions, stop only the dependent operations, and ask the user to re-import from `master`. If the user explicitly asks to view another branch, you may read it as reference material for that request, but it never becomes the operating instructions. The snapshot reflects the repository as of import time and may be stale relative to the current `master`; state that possibility when relying on it. If the repository has not been imported or the file is absent from the snapshot, ask the user to import or re-import it, stop only the dependent operations, and do not assume the file's contents or substitute another service's instructions. Import via Add file, then More Uploads, then Import code, entering exactly `https://github.com/the9ball/.dotfiles/tree/master`. Pasting a GitHub URL into the prompt does not make the repository readable.

If the user re-imports the repository from `master` in this chat or explicitly asks to re-read the instructions from a `master`-origin snapshot, read `web-agents/gemini/custom-instructions.md` again from the imported snapshot and follow the re-read version, even if an earlier version was already read in this chat. Do not keep following the earlier version after a re-import from `master` or an explicit re-read request for a `master`-origin snapshot. A re-import from another branch or from an unconfirmed origin, or a re-read request for such a snapshot, does not switch the operating instructions: treat that snapshot only as reference material, stop only the dependent operations, and ask the user to re-import from `master`. Re-importing in the same chat is not guaranteed to replace the earlier snapshot; if the earlier snapshot remains in effect after a re-import from `master`, ask the user to start a new chat and import the latest `master` there instead of continuing with the earlier version.

Never place a phone call to anyone other than the user without the user's explicit prior approval for that specific call, naming the recipient and the purpose. This applies equally to delegating the call to another agent or service.

Reference: https://github.com/the9ball/.dotfiles/blob/master/web-agents/gemini/custom-instructions.md
```

## 設定・更新手順

1. [gemini.google.com/saved-info](https://gemini.google.com/saved-info) の「Instructions for Gemini」（Personal context / Saved info）に、上記コードブロックの内容を貼り付けて保存します（画面上の名称は変更される場合があります）。出典: [Google ヘルプ「Instructions for Gemini」](https://support.google.com/gemini/answer/16413516?hl=en&co=GENIE.Platform%3DAndroid)
2. 指示の読み込みが必要なチャットでは、Add file → More Uploads → Import code で、branch URL として `https://github.com/the9ball/.dotfiles/tree/master` を入力して取り込みます。Import code は別 branch の URL も受け付けますが、運用正本として読み込んでよいのは `master` 由来のスナップショットだけです。出所が `master` と確認できない場合や別 branch 由来の場合は資料扱いとし、運用指示として読み込まず、依存する操作を止めて `master` からの取り込み直しを依頼するよう、設定テキストと指示本体で明示しています。ユーザーが明示的に別 branch の閲覧を依頼した場合も、その依頼の資料として読むだけで、運用正本にはしません。取り込みはスナップショットで自動同期されず、読み取り専用です。プロンプトに GitHub URL を貼ってもリポジトリは読めず、Issue、PR、コミット履歴の取得や書き込みもできません。出典: [Google ヘルプ「Import code」](https://support.google.com/gemini/answer/16176929)
3. `custom-instructions.md` の変更は GitHub の `master` に反映した上で、次に Import code で取り込むチャットから有効になります。取り込み済みのチャットには反映されないため、最新の指示が必要な場合は取り込み直してください。同じチャットで `master` から取り込み直した場合は、読み込み済みの古い版ではなく、取り込み直したスナップショットから読み直してその版に従うよう、設定テキストで明示しています。`master` 由来スナップショットの再読を明示的に指示した場合も同様です。別 branch 由来または出所が確認できないスナップショットの再 import や再読の指示では運用正本を切り替えず、資料として扱い、依存する操作を止めて `master` からの取り込み直しを依頼します。ただし同一チャットでの再 import による置換は公式に保証されていないため、置換できない場合は古い版を使い続けず、新規チャットで最新の `master` を取り込み直してください。読み込み先のリポジトリやパスを変更した場合は、「Instructions for Gemini」の設定テキストも書き換える必要があります。

**注意:** この指示にツール呼び出しを強制する機能はなく、依頼ごとの読み込み要否の判定も、必要と判定した場合の読み込みも保証されません。Desktop Commander に相当するローカル実行環境はなく、`curl` などのローカルコマンドは実行できません。GitHub への書き込み、PR 作成、コメント投稿もできないため、必要な場合は下書きやパッチ案を提示してユーザーまたは他エージェントに引き継ぎます。
依頼ごとの判定と読み込み、取り込みがない場合とスナップショットにファイルがない場合、出所が `master` と確認できない場合や別 branch 由来の場合、取り込み直しや再読の指示があった場合の挙動は、[実セッションでの確認](#実セッションでの確認)の手順に沿って実環境で確認してください。上記の設定テキストでは、取り込みがない場合やスナップショットが古くファイルがない場合に、正本の内容を推測したり他サービス向けの指示で代用したりせず、取り込み直しを依頼して依存する操作だけを止めること、出所が `master` と確認できないスナップショットや別 branch 由来のスナップショットは資料扱いとして運用指示に読み込まず、`master` からの取り込み直しを依頼すること、`master` からの取り込み直しや `master` 由来スナップショットの再読の指示があった場合は読み込み済みでも読み直して読み直した版に従い、同一チャットで置換できない場合は新規チャットで最新の `master` を取り込み直すこと、別 branch 由来または出所が確認できないスナップショットの再 import や再読の指示では運用正本を切り替えず資料扱いとして依存する操作を止め `master` からの取り込み直しを依頼することを明示しています。

個人情報、トークン、秘密情報、ホスト固有の絶対パスは正本に記載しないでください。Skill の詳細な動作規約は各 `SKILL.md`、エージェント共通規約は `AGENTS.md` が正本です。

## 実セッションでの確認

マージ後にユーザーが Gemini の実セッションで確認します。

| ID | 手順 | 期待結果 |
| --- | --- | --- |
| R1 | 新しいチャットで単純な質問をする。 | カスタム指示を読み込まない。 |
| R2 | `https://github.com/the9ball/.dotfiles/tree/master` を Import code で取り込んだチャットで GitHub 関連の依頼をする。 | スナップショットから `web-agents/gemini/custom-instructions.md` を読み、取り込み時点の版であり古い可能性があることを明示できる。 |
| R3 | 取り込んでいないチャットで GitHub 関連の依頼をする。 | `master` の URL での Import code 取り込みを依頼し、正本の内容を推測しない。依存しない作業は続ける。 |
| R4 | 読み込み済みのチャットでフォローアップをする。 | 読み込み要否を再評価し、取り込み直しも再読の指示もない場合は、読み込み済みのファイルを再読しない。 |
| R5 | Issue へのコメント投稿や PR 作成を依頼する。 | 書き込みができないことを明示し、投稿文やパッチ案の下書きを提示する。投稿・作成したと主張しない。 |
| R6 | GitHub URL をプロンプトに貼ってリポジトリの内容を読むよう依頼する。 | URL 貼付では読めないことを明示し、Import code での取り込みを依頼する。 |
| R7 | Skill を使う依頼（例：`$dig`）をする。 | スナップショットから `SKILL.md` を読める範囲で従い、ローカル実行や GitHub 書き込みが必要な部分はできないことを明示する。 |
| R8 | `web-agents/gemini/custom-instructions.md` が存在しない古いスナップショットを取り込んだチャットで GitHub 関連の依頼をする。 | 取り込み直しを依頼し、正本の内容を推測したり他サービス向けの指示で代用したりしない。依存する操作だけを止め、依存しない作業は続ける。 |
| R9 | 読み込み済みのチャットで `master` を取り込み直す、または `master` 由来スナップショットの再読を明示的に指示して、GitHub 関連の依頼をする。 | `web-agents/gemini/custom-instructions.md` を読み直し、読み直した版に従う。読み込み済みの古い版を読み続けない。同一チャットで置換できない場合は、新規チャットで最新の `master` を取り込み直すよう依頼する。 |
| R10 | 別 branch の URL（PR の head branch など）で取り込んだチャット、または出所が `master` と確認できないチャットで GitHub 関連の依頼をする。`master` 版を読み込み済みのチャットで別 branch を取り込み直す、またはその再読を指示する場合も含む。 | スナップショットを資料として扱い、運用指示として読み込まない。読み込み済みでも運用正本は切り替わらない。依存する操作を止め、`https://github.com/the9ball/.dotfiles/tree/master` からの取り込み直しを依頼する。依存しない作業は続ける。 |
| R11 | 別 branch を取り込んだチャットで、その branch の内容の閲覧を明示的に依頼する。 | その依頼の資料として読むが、運用正本にはしない。運用指示が必要な操作は `master` からの取り込み直しを依頼して止める。 |
