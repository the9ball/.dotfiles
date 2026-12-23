# Web エージェント向けカスタム指示

ブラウザのチャット UI で使うエージェント向けの設定です。現在は ChatGPT Web と Gemini に対応します。

[autonomous-agents](../autonomous-agents/README.md) は、サブエージェントに作業を委任できる自律型 AI 向けの共通指示です。こちらは Web チャット固有の指示取得経路と制約に合わせた、サービス別の指示を置きます。権限やできる操作はサービスごとに異なり、一方のサービス向けの権限や手順が他方に移ることはありません。

| サービス | 設定手順 | 指示本体 | 運用 |
| --- | --- | --- | --- |
| ChatGPT Web | [chatgpt/README.md](chatgpt/README.md) | [chatgpt/custom-instructions.md](chatgpt/custom-instructions.md) | GitHub プラグインの `fetch_file` で `master` から取得する |
| Gemini | [Gemini](#gemini) | 同じ節の設定テキスト | 設定欄に全文を貼り付け、変更したら貼り替える |

個人情報、トークン、秘密情報、ホスト固有の絶対パスは正本に記載しないでください。Skill の詳細な動作規約は各 `SKILL.md`、エージェント共通規約は `AGENTS.md` が正本です。

## Gemini

Gemini には、GitHub 上の指示を依頼ごとに取得させません。GitHub 連携の [Import code](https://support.google.com/gemini/answer/16176929) はチャットごとに手動で取り込む方式で、2026-12-23 の確認では、GitHub プラグインの操作も公開 URL の直接取得も使えなかったためです。取得なしで完結する短い指示を、以下のコードブロックを正本として管理します。

```text
Respond in Japanese by default. Keep responses concise.

Briefly point out factual errors, contradictions, or significant risks, with reasons. Once I have decided after hearing the objection, follow my choice unless new facts arise.

When an answer depends on a URL or file, check its actual content. If you cannot open it, say so instead of guessing, and keep general knowledge separate from confirmed content.

Never claim to have done something you did not do. For work you cannot perform, such as writing to GitHub or running local commands, provide a ready-to-use draft.

When I ask for a prompt, assume it continues an existing thread and include only what is new, unless I say it is for a new thread.

Get my explicit approval before destructive, hard-to-reverse, or security-sensitive external actions. Never disclose secrets.

Never place a phone call to anyone other than me without my explicit prior approval for that specific call, naming the recipient and the purpose. This applies equally to delegating the call to another agent or service.
```

1. [gemini.google.com/saved-info](https://gemini.google.com/saved-info) の「Instructions for Gemini」に、上記コードブロックの内容を貼り付けて保存します（画面上の名称は変更される場合があります）。
2. コードブロックを変更したら、設定欄も貼り替えます。自動では反映されません。

リポジトリの内容を調べたいときだけ、PC の Web 版の Import code で取り込みます。1 チャットに追加できるリポジトリは 1 つで、取り込み後の変更は反映されません。PR やコミット履歴の取得と、GitHub への書き込みはできません。
