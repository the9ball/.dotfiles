# quota-dispatcher (Phase 1)

合成 JSON だけを使うオフラインの割当提案 PoC。Python 3.12 標準ライブラリのみ。
提案は実行認可・台帳予約・自動依頼ではありません。実際の利用量や認証情報を入力しないでください。
通信も入力ファイルの変更も行いません。Phase 2 の実データ接続は対象外です。

```sh
cd tools/quota-dispatcher
python3 -B quota_dispatcher.py comparison_fixture.json
python3 -B quota_dispatcher.py --compare comparison_fixture.json
python3 -B -m unittest discover -s . -p 'test_*.py'
```

引数 `-` なら標準入力から合成 JSON を読みます。結果は標準出力の JSON 1件です。
HOLD を含む妥当な入力は終了 0、不正な入力は終了 2（標準出力なし）です。
入力例の全形式は `comparison_fixture.json` を参照してください。

## スキーマ

指定されたキー以外は拒否します。配列・文字列・真偽値・整数・数値は型を区別します。
空白だけの識別子、重複キー・重複レコード、非有限数、適用外の宣言との矛盾は拒否します。
正確な有理数への変換で極端なメモリ消費を避けるため、数値の十進係数は100桁以下、
十進指数の絶対値は100以下（末尾ゼロも含む）に制限し、超過は終了2で拒否します。
これは合成 PoC の入力精度・表現範囲の上限で、割合などの意味上の範囲は別途適用します。
時刻は ISO 8601 の UTC（Z または +00:00）、すべての割合は独立した window の百分率ポイント。
異なる枠どうしを換算しません。主担当の role は `primary`、レビュー席は `review`。

| ルートキー | 各要素のキー・意味 |
| --- | --- |
| as_of | 評価基準時刻（必須、実時計は参照しない） |
| agents | id, family（不明なら null）, verified（系統の確認）, active, roles, kinds, repos, slots（非負整数）, handoff（none/low/high）, required_windows, exempt_model_windows |
| quota_windows | group, window, period_hours（正数）, used_pct（0〜100）, observed_at, reset_at |
| cost_estimates | agent, role, kind, difficulty, windows（group, window, predicted_p90_pct: 0〜100）, duration_hours（正数）, success（high/medium/low） |
| inflight | key, agent, role, state（running/reserved/done）, windows（group, window, remaining_reserved_pct: 0〜100） |
| tasks | key, kind, difficulty, priority（1以上の整数）, deadline（省略可）, dependencies_resolved, authorized, allowed, existing_families, review_seats（非負整数） |
| fixed_primary | 比較用の固定主担当 agent ID（通常実行は省略可、--compare は必須） |

`key` は repo, task_id, phase（implementation/review）, target のオブジェクト。
`allowed` は人が公開・委任範囲を確認した実行経路と役割（agent, role）の組のリスト。
`existing_families` は family（未知なら null）, verified のリストです。
名前がある系統の重複は不正入力ですが、未知の null は複数記載できます。
未知の系統が一つでもあれば（verified の値によらず）独立性を確認できないため HOLD です。
実装タスクは主担当と全席をまとめて提案し、review タスクは既知・検証済みの既実装者系統と
1席以上が必要です。実装の新規作業だけ existing_families を空にできます。
実装に伴うレビューを別タスクにしないでください。同じ repo/task_id/target の
implementation と review は両方入力できません。実装の消費が反映された後は既実装者の
系統を書いた review 単独にし、手戻りは新しい target としてください。target を揃える責任は入力側にあります。

`required_windows` は group, window, model_specific（真偽値）の配列。
共有枠は同じ group を用い、モデル別枠だけ `exempt_model_windows`（group, window の配列）
で適用外と宣言できます。同一 group の観測や他経路の必須枠を漏らさずに宣言してください。
モデル別フラグの不一致、未宣言枠の見積り・予約、参照されない group は不正入力です。
必要な観測・見積りが不足した候補は UNKNOWN、見積りのゼロは明示時だけ有効です。
同一 window の複数観測から最新を選び、同時刻重複は禁止します。

inflight の行は (key, role, agent) で一意。各行の必須 window はすべて列挙し、
未反映がない場合だけ明示的な 0 にします。全状態で残り予約を引き、done だけは並行枠を使いません。
進行中の task を tasks に残し、必要数の全レビュー行と implementation の主担当1行を持たせます。
同系統の既存レビューは予約量を消費しますが、独立性成立の証拠にはなりません。

## 出力と評価

`input_sha256` は入力の生バイト列の SHA-256（改行も含む）。
`strategy` は quota、`results` は処理順の結果（期限→優先度→キー）。
キー配列は [repo, task_id, phase, target]。割当済みキーは結果に再出力しません。
proposed には assignments、window 別 predicted_p90_pct / available_pct / pressure、
pressure（最大値）、score、duration_hours を含みます。hold には quota_hold、reasons、
excluded（agent・role 別理由）を含みます。理由は UNKNOWN、exhausted（枯渇）、dependency、
authorization、capability、independence、concurrency、deadline。複数理由を列挙できます。
適格な担当自身には違反がなく、必要な別席の候補不足で組合せが成立しない場合は
実際の理由を別席の excluded で示し、該当担当の excluded だけに counterpart-unavailable と記録します。
適格レビュー候補の人数が必要席数より少ない場合は、タスク理由に insufficient-seats も記録します。
利用枠制約だけを無視したら成立する候補があった HOLD のみ quota_hold が true です。

freshness は各必須 window の最新観測と status（fresh/UNKNOWN）。
観測時刻から60分以内・未来でない・リセット前だけ fresh とし、
再観測候補は fresh なら min(観測＋60分, reset)、それ以外は as_of。
全 window の最早候補を next_observe_at とします（window がなければ as_of）。
時刻出力は UTC +00:00。結果は同じ入力バイトから決定的に生成します。

利用可能量は max(0, 100 - 使用率 - 残り予約 - 10)。提案した全席のコストを同じ window
ごとに合算して次のタスクに反映し、利用可能量0は明示的消費0でも枯渇です。
所要時間は主担当＋最長レビュー。score は最大 window 圧迫度＋(1−最低成功度)＋
期間比の所要時間（期限なし72時間、上限1）＋最大引き継ぎ負荷。
各 window 圧迫度は合計コスト / 利用可能量 × (1 + clamp(リセットまでの残時間 / 期間, 0, 1))。
成功度は .9/.7/.5、引き継ぎ負荷は 0/.1/.3。係数・安全余裕は合成 PoC の仮値です。

--compare は同じ適格性・仮予約・処理順で、固定担当（ID順のレビュー）と残量最大
（最小window残量で順位づけ、IDで同点を解消）の指標も出します。comparison に proposals,
quota_holds, max_pressure を出し、提案数→枯渇HOLD数→最大pressureの順で比較。
relations は各相手との better/equal/worse、両者に劣らず少なくとも片方に勝る場合だけ
verdict が improved、両者と同等なら equal、それ以外 no_improvement です。
改善なしも有効な結果です。実測値と誤認されない合成比較です。

固定比較 fixture は20件すべて implementation で、各 agent の必須 window は1つです。
inflight、共有 group、複数の必須 window、review 単独タスクは含みません。
比較の結論はこの固定ケースの予測値についてのもので、これらの条件下の性能を示す
ものではありません。個別機能の挙動は合成単体テストで確認します。

固定担当 A の初期利用可能量は28ポイントで、B の48、C の60より小さいため、
固定担当の選択に比較結果が依存しないかも確認しました。fixture 本体は変更せず、メモリ内の
コピーの fixed_primary だけを変更した結果（提案数 / 枯渇HOLD / 最大pressure）は次のとおりです。

| 固定担当 | 固定方式 | quota-aware | 残量最大 | 判定 |
| --- | --- | --- | --- | --- |
| A | 4 / 16 / 13÷7 | 16 / 4 / 8÷7 | 15 / 5 / 13÷9 | improved |
| B | 12 / 0 / 8÷7 | 16 / 4 / 8÷7 | 15 / 5 / 13÷9 | improved |
| C | 5 / 15 / 143÷112 | 16 / 4 / 8÷7 | 15 / 5 / 13÷9 | improved |

枯渇以外の HOLD は上表の枯渇HOLD数に含まれません。これは固定ケースの感度確認で、
一般的な性能を保証しません。

## 組合せ探索の規模

主担当候補とレビュー候補の必要席数の組合せを全列挙して評価します。
候補数をそれぞれ P, R、レビュー席数を k とすると実装タスクの上限は P × C(R,k)、
review 単独なら C(R,k) です。独立性・利用枠・期限で不適格な組合せは除外されますが、
候補と席数が増えると探索時間・メモリ使用量も増えるため、大規模な実データ用途は対象外です。

合成1タスク、全候補が異なる確認済み系統、全役割許可、各候補1window、通常CLI（比較なし）を
実行した単回の経過時間です（Alpine Linux / WSL2 x86_64、Intel Core i7-11700 2.50 GHz、
Python 3.14.10、各実行90秒制限、プロセス起動とJSON I/O込み）。

| 候補数 | レビュー席数 | 経過秒 |
| ---: | ---: | ---: |
| 10 | 2 | 0.085 |
| 20 | 3 | 1.307 |
| 20 | 4 | 6.179 |
| 20 | 5 | 21.610 |

実行環境や適格性・入力に依存する観測値であり、速度の保証や実サービスの測定ではありません。
