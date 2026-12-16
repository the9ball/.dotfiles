# 自律型 AI の共通カスタム指示

サブエージェントに作業を委任できる自律型 AI 向けの共通指示は、[custom-instructions.md](custom-instructions.md) を正本とします。製品固有の機能名や設定手順は、この共通指示には含めません。

## 設定と更新

- 各サービスのカスタム指示欄に本文を貼り付けます。原本を更新したら、設定欄のコピーにも反映します。
- 公開 URL を読み込めるサービスでは、共通指示の参照先として [raw URL](https://raw.githubusercontent.com/the9ball/.dotfiles/master/autonomous-agents/custom-instructions.md) を指定できます。取得や再取得のタイミングはサービスによって異なり、自動同期は保証されません。
- URL 参照を使う場合も、[電話発信の事前承認](custom-instructions.md#電話発信の事前承認)の規定本文は設定欄に直接記載します。読み込みに失敗しても制限が残るようにするためです。指示だけで発信を技術的に防げるわけではないので、不要な発信権限は無効にします。
- このリポジトリは公開されています。個人情報、認証情報、非公開の連絡先は原本に記載しません。

[ChatGPT Web 専用の設定](../chatgpt-web/README.md)は変更しません。
