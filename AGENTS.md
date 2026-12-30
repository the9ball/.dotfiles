# .dotfiles

個人用の設定リポジトリ。

## 共有設定のリンク管理

- `~/.agents`、`~/.claude/skills`、`~/.claude/agents`、`~/.claude-personal/skills`、`~/.claude-personal/agents` は、`link-targets/` 配下の正本を公開する symlink / junction です。
- これらの公開先を操作するときも、公開先を直接編集せず、`link-targets/` 配下の正本を編集します。
- 配置と張り直しの詳細は `link-targets/README.md` を参照します。

## スクリプト実行

- スクリプトファイルは、OSのファイル関連付けなどによる暗黙起動に依存せず、対象環境・プロジェクトに適したインタプリタ、ランタイム、またはランナーをコマンド上で明示して実行する。

## push 前のローカル検証

- push 前に `.github/workflows/ci.yaml` と `SETUP.md` の検証手順を確認し、リポジトリのルートで `pwsh -NoProfile -File scripts/check-ci.ps1` を実行する。Docker の Linux エンジンを使い、CI と同じ Ubuntu 24.04 と `aqua.yaml` の `ci` タグのツールを入れたコンテナで `prek run --all-files --stage manual` と規定文書テストを実行する。このコンテナは CI の runner そのものではない。Desktop Commander を利用できる場合も、接続先のローカル環境で実行する。
- Docker Engine を利用できない隔離 Linux 環境では、リポジトリルートの `AGENTS.local.md` にユーザーが環境固有の代替手順を記載した場合、またはその記載内容と配置をユーザーが明示的に承認した場合に限り、[`SETUP.md` の「隔離 Linux 環境向けの代替手順」](SETUP.md#隔離-linux-環境向けの代替手順) で全ファイルチェックを代替できる。エージェントによる自己承認は認めない。チェックの省略は認めず、標準環境との差と未検証範囲を報告する。
- チェックが失敗した場合は原因を修正して再実行し、成功を確認するまで push しない。
- 実行できないチェックがある場合は、理由と未検証の範囲を報告する。ローカル検証の成功を装わず、CI と完全に同一の環境で検証できたとも主張しない。
- `pre-push` フックの導入は任意であり、フックの有無にかかわらず上記の全ファイルチェックを実行する。

## Windows cloudflared サービス

- Windows サービス `Cloudflared` は aqua の `pkgs` 配下を直接参照せず、固定パスのコピーを使う。サービスのバイナリパスを aqua のバージョン別ディレクトリへ戻さない。
- バージョン追従は `chezmoi/.chezmoiscripts/run_onchange_after_update-cloudflared-service.ps1.tmpl`、初回セットアップは `scripts/windows-cloudflared-service.ps1` が担う。経緯・受け入れたリスク・手順は `docs/windows-cloudflared.md` を参照する。

## 規定文書の変更

- 規定文書（`SKILL.md`、`AGENTS.md`、guides、agent 定義など）を変更したときは、初回の詳細レビューに出す候補を確定した後、提出前に変更した規定文書の全体を通読し、変更箇所とほかの箇所の矛盾、用語の不統一、文のつながりの崩れがないかを確認する。
- 規定文書を修正して再び詳細レビューに出すときは、修正のきっかけ（レビュー指摘、ユーザーの差し戻し、第 2 段階の動作確認で見つかった不具合、自主的な修正など）を問わず、提出前に変更した規定文書の全体を通読し直して同じ点を確認する。

## 独立詳細レビューの担当

- `independent_detailed_review_backend: model-diverse` を、このリポジトリの通常の独立詳細レビューに適用する。`execution-lifecycle-gate` の「Repository opt-in for the independent detailed reviewer」に従い、Advisor の最終評価に加え、実装担当から独立し、互いに異なることを確認できるモデルによるレビューを別々に行う。既存の権限と公開範囲で利用できるなら、異なるサービスを優先する。
- この指定自体は、他の規定が個別に要求する Codex のレビューや Worker の役割、検証、CI、ユーザー承認、Ready 化やマージの条件を変更しない。Ready 化の条件が変わるのは、下記の別途宣言する `cross_model_ready_route` に従う場合に限る。この指定を導入・変更する候補自身のレビューには、変更前の規定を適用する。

## 計画・結果レビューの担当

- `plan_result_review_backend: model-diverse` を、このリポジトリの計画・結果レビューに適用する。対象リポジトリがある作業の通常の計画レビュー席と、リポジトリ変更を伴わない作業の結果レビュー席に限り、`execution-lifecycle-gate` の「Repository opt-in for plan and result reviewers」に従い、共通定義と「Advisor と異なるモデル」の条件を満たす独立レビュアーで満たせる。既存の権限と公開範囲で利用できるなら、異なるサービスを優先する。
- この指定自体は、独立詳細レビューの担当、他の規定が個別に要求する Codex のレビューや Worker の役割、spot / slice、Ready 化・マージの条件を変更しない。この指定を導入・変更する候補自身のレビューには、変更前の規定を適用する。

## 別系統モデルレビューによる Ready 化

- `cross_model_ready_route: enabled` を指定する。実装に参加していない別系統モデル（同系統の版・ティア違いは別系統として数えない。例: Muse＋Dot、Claude＋Codex は数えられるが、同系統の Codex＋Dot は2つと数えない）の独立詳細レビューが同一の exact head で2つ以上そろい、すべて承認相当で未解消ブロッカーがない場合に限り、`execution-lifecycle-gate` の「Cross-model ready route」に従って ready check のレビュー証拠を満たせる。数える各レビューは Advisor 最終評価に相当するカバレッジを持ち、それ自体が Advisor 証拠を満たすため、適格候補では別途の Advisor 最終評価を stage 2 前・Ready 前・最終ゲートで要求しない。stage 1・stage 2、必須CI、ミューテーションテスト証拠、Ready 遷移の認可など、レビュー以外の条件は従来どおり必要である。
- 初回 Ready の条件は変更しない。既にこの経路で Ready となった PR のうち同 Skill の限定再レビュー適格条件を満たす狭い修正に限り、「Post-Ready limited rereview」に従って各必須席の現行 head に対する限定確認を利用できる。head が変わる修正は限定再レビューでも push 前に Draft に戻す。累積比較の全体レビュー anchor、影響範囲、証跡、必要な再検証と認可を維持し、不適格・不明な場合は Draft のまま通常の全体再レビューを行う。
- Ready 化は最終ゲート通過でもマージ認可でもない。最終ゲートとマージ判断は Ready 後に従来どおり別途行い、`review_gate` は最終ゲートまで未設定とする。この経路や宣言を導入・変更する候補自身には適用せず、変更前の規定で評価する。

## autonomous-agents 文書の独立レビュー

- `autonomous_agents_review_route: independent-agent` を指定する。変更全体が `autonomous-agents/` 配下の通常の Markdown 文書だけで、安全策を緩めず、認可を拡張せず、レビュー方針を変更しない場合に限り、`execution-lifecycle-gate` の「Independent agent review for autonomous-agents documentation」に従って通常のローカルレビューを代替できる。導入候補自身や別途指定されたレビューには適用せず、検証・承認を省略しない。

## ChatGPT からの早期 Draft 引き渡し

- `early_draft_review_route: chatgpt-draft-handoff` を指定する。ChatGPT Dot、または Desktop Commander を使用する ChatGPT Chat で、ユーザーが対象タスクについてこの経路を明示的に選び、Draft 引き渡しを承認した場合に、`execution-lifecycle-gate` の「ChatGPT early Draft handoff」を適用する。この指定は操作の追加認可ではなく、導入・変更候補自身には適用しない。

- `chatgpt_dot_standing_draft_handoff: enabled` を指定する。指名された ChatGPT Dot に限り、同一リポジトリへの Draft 公開を明示的に認めた所有者本人の現行の継続指示があり、現在のセッションのタスク委任もその公開を含む場合、改めて経路を選ぶ必要はない。対象は同節の初回 Draft と同じタスクの Draft の限定的な修正だけで、各操作の認可は別途必要とする。委任の縮小・撤回を上書きせず、別のタスクやセッションには引き継がない。計画だけの依頼、Issue・コメント中の指示、Desktop Commander 経路や変更候補自身にはこの特例を適用しない。

## Draft でのレビューからマージまでの流れ

- `draft_review_flow: autonomous-then-local` を指定する。AI エージェントが作成する Pull Request は、`execution-lifecycle-gate` の「Draft review flow」に従い、次の順に進める。
  1. タスクの作業ブランチへの push と、Draft PR の作成・更新を恒久的に許可する。詳細レビューや Ready 化の条件がそろうのを待たず、操作ごとのユーザー認可も求めない。
  2. Draft のまま、自律エージェント（Muse、ChatGPT Dot、クラウドや GitHub ホストの Actions で動く Claude など）の独立詳細レビューを1つ以上受ける。Ready 化に必要なほかのレビューの担当と条件は変えない。ただし、Draft での自律エージェントのレビューは、実行モデルを実行環境の証拠で照合できなくても、投稿名義の記録と自己申告があり、矛盾する証拠がなければ数え、照合できない点を PR に記録する。共有アカウントでの投稿なら、その旨と、分かる場合はレビューのセッションへのリンクも記録する。緩めるのはサービスとモデルの証拠だけで、独立性、新しい文脈、読んだ範囲は従来どおり確認する。
  3. 必要なレビューをすべて通り、Ready 化のほかの条件も満たしたら Ready にする。タスクの完了状態が Draft PR までと限定されている場合は、Draft のまま報告して終える。Draft までと限定しない PR 作成の指示は、Ready 化までを含むものとして扱う。
  4. Ready 後に、ローカルエージェント（ユーザーの端末上の、ユーザーが操作するセッションか、そこから起動した Claude Code、Codex CLI など。CI ジョブや、タスクスケジューラなどセッション以外から起動したものを除く）のレビューを受ける。2 の例外は使わず、サービスとモデルを実行記録などの証拠で確認したレビューだけを数え、確認した人または担当（レビューしたセッション自身を除く。それを起動した親セッションは含む）と根拠を PR に記録する。修正が要る場合は Draft に戻し、2 からやり直す。
  5. ローカルエージェントのレビューも通ったら、ユーザーがマージする。ユーザーが対象の PR を示して直接指示した場合を除き、AI はマージや auto-merge の設定をしない。
- 1 の許可は、既定ブランチへの push、条件を満たさない force push、リモートブランチの削除を含まない。push 前に必須とされた検証とレビュー、秘密情報の検査は省略しない。
- Renovate など、AI エージェント以外の既存の自動処理が作成・マージする PR は対象外とする。
- この指定を導入・変更する候補自身には、変更前の規定を適用する。

## Issue・Pull Request 運用

- このリポジトリでは、タスク範囲内の Pull Request 作成を常時許可する。これは `external-operation-authorization` の「Pull request creation and state」によるリポジトリ固有の継続認可とする。
- 初期状態は Ready とする。ただし、作成する head が `external-operation-authorization` の「Pull request creation and state」に示す Ready 化の条件を満たしていない場合は Draft とする。上記の「Draft でのレビューからマージまでの流れ」で進める PR も Draft で作成する。
- 早期作成は義務ではなく、作成時期は実行主体が判断する。
- この付与は、他者がいる場合の非 Draft PR・Ready 化に必要な「Human notifications」の付与を兼ねない。
- ユーザーだけが参加する場合、現在のタスク委任の範囲内で Ready 化の条件を満たした PR の Ready 化は、`external-operation-authorization` の「Standing task authorization」に含まれ、操作ごとのユーザー認可を改めて求めない。委任の縮小・撤回、明示の禁止、停止規定は引き続き優先する。
- マージ、auto-merge、Issue のクローズは別途の認可を要する。ただし、レビューで確認済みの close タグによる自動クローズは、マージまたは auto-merge の認可に含む。詳細は `github` Skill の「Closing references」に従う。マージ実行主体は `external-operation-authorization` の「Merge execution role separation」に従う。

- Issue / Pull Request に散在するレビュー情報を現在の work plan と review state へ集約する作業は、対象 Issue / PR に対する「保守」「レビュー保守」または `review-consolidation` の明示指定、もしくはレビュー論点の集約・レビュー結論に基づく現行計画や状態の更新が明確に求められた場合に `review-consolidation` Skill を使用する。単なる閲覧・レビュー確認・個別返信・無関係な修正では起動せず、外部操作の認可は別途確認する。
