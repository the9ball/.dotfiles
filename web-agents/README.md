# Web エージェント向けカスタム指示

ブラウザのチャット UI で使うエージェント向けの設定です。現在は ChatGPT Web と Gemini に対応します。

[autonomous-agents](../autonomous-agents/README.md) は、サブエージェントに作業を委任できる自律型 AI 向けの共通指示です。こちらは Web チャット固有の指示取得経路と制約に合わせた、サービス別の指示を置きます。権限やできる操作はサービスごとに異なり、一方のサービス向けの権限や手順が他方に移ることはありません。

| サービス | 設定手順 | 指示本体 | 指示の取得経路 |
| --- | --- | --- | --- |
| ChatGPT Web | [chatgpt/README.md](chatgpt/README.md) | [chatgpt/custom-instructions.md](chatgpt/custom-instructions.md) | GitHub プラグインの `fetch_file` で `master` から取得 |
| Gemini | [gemini/README.md](gemini/README.md) | [gemini/custom-instructions.md](gemini/custom-instructions.md) | チャットごとの Import code で取り込んだスナップショット |

Language、Verbosity、Constructive Disagreement、Execution Continuity、URL References、Prompt Thread Continuity などの共通節は、共通部分を両方の `custom-instructions.md` に手作業で同期し、サービス適応の差分は除きます。Execution Continuity のように既に文面が分かれている節では、共通の原則だけを同期し、取得経路や実行能力に依存する文は各サービス側に残します。Facility Search や External Actions and Safety のように取得・実行手段が異なる節や片方にしかない節は、電話発信の事前承認や、できない操作をできたと主張しないことなどの共通原則だけを同期対象とし、手順文は同期しません。指示の取得経路、GitHub 操作、Web アクセスの代替手順などのサービス固有節は同期対象外です。片方の共通部分を変更したら、もう片方にも同じ変更が必要か確認してください。

個人情報、トークン、秘密情報、ホスト固有の絶対パスは正本に記載しないでください。Skill の詳細な動作規約は各 `SKILL.md`、エージェント共通規約は `AGENTS.md` が正本です。
