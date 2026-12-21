# Gmail フィルタへアドレスを追加する

## 用途と準備

Bitwarden の指定を使い、既存条件と古いアドレスを残した全件 XML を作ります。
Gmail API・OAuth・Gmail への書き込みは行いません。`update` は Bitwarden にも書き込みません。
Linux（WSL2 を含む）、Python 3.12 以上、標準ライブラリだけで動きます。
対象は個人のログイン項目です。組織・削除済み・アーカイブ済みは除きます。

作業はリポジトリの外にある、所有者だけがアクセスできるディレクトリで行います。
Linux の ext4・xfs・tmpfs・overlay を使い、`/mnt/c` 以下には置かないでください。
journal にも出力と同じ条件が必要です。実データ・出力をコミットしないでください。
新しいターミナルを開くたび、以下の `scripts` の設定、`umask 077`、`cd` を実行します。
最初のパスは実際のチェックアウトに合わせてください。`mkdir` は初回だけ実行します。

```sh
scripts=/path/to/checkout/tools/gmail-filters
umask 077
mkdir -m 700 "$HOME/gmail-filter-work"  # 初回だけ
cd "$HOME/gmail-filter-work"
```

## gmail-label の書き方

Text 型カスタムフィールド `gmail-label` にラベル名を書きます。フィールド名の前後空白と
大文字小文字は無視します。複数指定できます。空は未設定、`-` は対象外です。
新規項目は空フィールドを持つひな形から複製します。

`Sample | subject:Ticket` は、その宛先かつ件名条件に合うメールだけを追加します。
条件なしではその宛先の全メールが対象です。最初の ` | ` で分けます。
空のラベル・条件、制御文字、対応しない括弧・引用符は使えません。
ラベルは完全一致、アドレスは小文字で比較します。
アドレスのローカル部の先頭に `-` は使えません。該当する指定項目は NO_ADDRESS として確認します。
同じアドレスの除外があるフィルタは UNSUPPORTED_FILTER となります。
共有アドレスの指定を先に集約し、空は具体的な指定があれば無視します。
対象外とラベル、同じラベルの条件なしと条件ありは CONFLICT となり反映しません。
異なるラベルは独立に扱い、同じラベルの異なる条件はすべて残します。

## 一度だけ行う空フィールドの追加

1. パスワード保護付きの暗号化エクスポートで Bitwarden をバックアップします。
   添付ファイルは含まれません。
2. 実行中は他の端末・ブラウザ拡張を含め Bitwarden を編集しない状態にします。
   並行変更は上書きされる可能性があり、書き込み後の比較でも検出を保証できません。
   CLI 2026.11.2 では「ページ読み込み時の自動入力」が失われます。CLI では読めず検出できません。
   パスワードが前後とも未設定のログインでは、passwordRevisionDate の記録だけが null または
   省略へ変わることがあります。この既知の差分だけを許容し、パスワード自体の消失は許容しません。
3. Gmail の全フィルタを今エクスポートし、作業ディレクトリの `mailFilters-01.xml` に保存します。
   ロック解除済み CLI で、表示だけの実行の直前に `bw sync` を成功させます。
   同期が失敗したら止めてください。毎回の preview と `--apply` の直前に必須です。

```sh
bw sync &&
python3 "$scripts/add_label_fields.py" --domain example.com --filters mailFilters-01.xml
```

4. UNSAFE_ITEM は、非空名の Hidden フィールドで、非空値が同名の最初の Hidden 値と違う項目です。
   最初が空文字列・null で次が非空値でも対象です。逆に最初が非空で次が空なら安全です。
   Text フィールドや名前のない Hidden フィールドはこの判定の対象外です。
   CLI が不正なパスワード履歴を足すため書き込みません。その ID の項目にはアプリで手動追加します。
   unsafe 件数は通常のスキップと別で、limit を消費しません。
5. まず1件だけ実行します。journal は以後も必ず同じ `pending-item.txt` を使います。

```sh
bw sync &&
python3 "$scripts/add_label_fields.py" --domain example.com --filters mailFilters-01.xml \
  --apply --limit 1 --journal pending-item.txt
```

6. 画面で空 Text フィールドが残り、他の値が変わらないことを確認します。
   その後 limit を残りの件数へ変えて実行します。最初の成功は全項目の形を保証せず、後で安全に
   停止することがあります。停止時は下の復旧手順に従います。
   アプリで確認・修正した後も、再開する preview／apply の直前に `bw sync` を成功させます。

端末の stderr では一覧読み取り中に活動表示、apply 中に処理済み／総数を1行で表示します。
総数は limit と対象件数の小さい方、処理済みは追加と通常スキップの合計です。
ファイルやパイプへ stderr を送る場合は進捗を出しません。表示失敗は処理結果に影響しません。

既存フィルタに宛先登録済みの項目は対象外です。参照だけの項目、対象ドメインのアドレスが
まだない項目も対象です。書き込み直前にも条件を確認します。

## 初回だけの合成インポート確認

初回の全削除前に、次の合成 XML を `synthetic.xml` として作業ディレクトリへ保存します。
   単独で Gmail に取り込み、条件とラベルを画面確認します。失敗したら止めます。
   確認後はそのフィルタを削除し、合成ラベルが作られた場合はラベルも削除します。

```xml
<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:apps="http://schemas.google.com/apps/2006">
  <title>Mail Filters</title>
  <entry>
    <category term="filter"/>
    <title>Mail Filter</title>
    <content></content>
    <apps:property name="label" value="SyntheticSample"/>
    <apps:property name="hasTheWord" value="to:(nonexistent@example.invalid)"/>
  </entry>
</feed>
```

## 毎回の更新手順

1. 最初は1サービスに指定を入れて試します。**update の直前に毎回、Gmail の全フィルタを今
   エクスポート**します。今回は `mailFilters-02.xml` として保存します。
   以後 verify が MATCH になるまで Gmail のフィルタを編集しないでください。
   件数照合だけでは既存条件の編集を検出できません。
2. 同期して update を実行します。既存出力は置き換えません。毎回新しい番号の名前に変えます。

```sh
bw sync &&
bw list items | python3 "$scripts/gmail_filters.py" update --domain example.com \
  --filters mailFilters-02.xml --report report-02.txt --output-xml import-all-02.xml
```

3. 日本語レポートの変更・継承するラベル以外の動作・新ラベル・未反映・未設定・参照・条件未照合と最長条件長を確認します。
   アドレス・項目名・ラベルは所有者専用ファイルにだけ出ます。端末にはコードと件数だけです
   （一括追加の停止・UNSAFE_ITEM では ID も出ます）。古いアドレスを残すため条件は長くなります。
   UPDATE_READY と終了コード1が同時に出る場合も、未反映指定を除いた XML は利用可能です。
   CONFLICT・AMBIGUOUS_LABEL・UNSUPPORTED_FILTER・INVALID_VALUE・NO_ADDRESS を確認してください。
4. 入力件数が Gmail 画面の件数と一致することを確認してから、全フィルタを削除し、全件 XML を
   取り込みます。部分エクスポートは検出できません。NO_CHANGE なら取り込みは不要です。
   同じ XML の再取り込みは重複し、verify が検出します。
5. 再エクスポートを `exported-again-02.xml` に保存して照合します。

```sh
python3 "$scripts/gmail_filters.py" verify \
  --expected import-all-02.xml --actual exported-again-02.xml
```

6. MATCH と画面確認が済むまで元の XML と Bitwarden バックアップを保存します。
   全削除と取り込みの間に届いたメールは受信日で探して手で直します。
   過去の一致メールすべてにアーカイブ・既読・削除も及ぶため、既存メールへの一括適用は勧めません。
   報告するのは件数・コード・成否だけです。

## 停止と復旧

件数不一致、MISMATCH、一括追加の停止では作業を中止します。
Gmail の取り込み失敗・MISMATCH では全フィルタを削除し、update に渡した元の XML を取り込みます。
再エクスポート後、元の XML を expected にした verify で MATCH を確認してください。

一括追加が止まっても journal がなければ、未確認の書き込みはありません。
ロック中・出力ディレクトリ不許可など原因を直し、直前の `bw sync` 成功後に再実行します。
journal がある場合だけ、表示された ID の項目をアプリで確認し、必要ならその項目だけ直します。
その後、次のコマンドで記録を消します。アプリ側の確認・修正後はキャッシュが古い可能性が
あるため、再開する preview／apply の直前に必ず `bw sync` を成功させてください。
同期が失敗したら再開せず止めます。自動復旧はしません。
VERIFY_FAILED の1行目はコードと ID、その後の DIFF 行は値を含まないスキーマパスです。
最大10件を安定した順序で表示します。既知のスキーマキーだけを表示し、未知のキーや
ASCII 識別子でないキーは `?` で示します。
項目名・カスタムフィールド名・値は表示しません。journal は確認が済むまで残ります。
バックアップ全体の取り込みは重複になる可能性があります。

```sh
python3 "$scripts/add_label_fields.py" --journal pending-item.txt --confirm-item 項目ID
```

## 終了コードと結果コード

終了コード0は成功、1は確認を要する結果、2は入力・出力・CLI・内部エラーです。
エラーは標準エラーへ出ます。LIMIT_EXCEEDED は2です。

| コード | 意味と次の操作 |
| --- | --- |
| UPDATE_READY | 全件 XML 作成済み。未反映一覧と件数を確認して取り込む |
| NO_CHANGE | 変更なし。XML は作らない |
| SELF_CHECK_FAILED | 公開前の独立検査に失敗。出力は作らず終了コード2。インポートせず、このコードを報告する |
| LIMIT_EXCEEDED | 1000件超過。XML は作らない。フィルタ構成を見直す |
| ADDED | 既存フィルタへ追加予定。変更前後を確認する |
| NEW_LABEL | 新規フィルタを追加予定。合成取り込みとラベルを確認する |
| DONE | 登録済み。条件付きでも条件そのものは未照合なので確認する |
| EXCLUDED | 対象外。件数のみ |
| UNSET | 未設定。必要なら gmail-label を入れる。終了コードには影響しない |
| REFERENCED | 宛先登録ではなく参照だけ。既存フィルタを確認する。終了コードには影響しない |
| CONFLICT | 共有アドレスの指定が矛盾。指定をそろえて再実行する |
| AMBIGUOUS_LABEL | 対象を一意に選べない。既存フィルタを整理する |
| UNSUPPORTED_FILTER | 否定を含む等、安全に追加できない。条件を手動で確認する |
| INVALID_VALUE | 指定の形式不正。ラベル・条件を直す |
| NO_ADDRESS | 指定があるのに対象ドメインのアドレスがない。入力ミスを確認する |
| MATCH | ID・順序・サイズ既定値を除き、重複も含め一致。画面も確認する |
| MISMATCH | 不足・余分がある。取り込みを中止して復旧する。終了コード1 |
| TARGETS / APPLIED | 対象数／追加数・skipped・unsafe を確認する |
| UNSAFE_ITEM | Hidden 重複項目はスキップ。他は継続するが終了コード1。アプリで手動追加する |
| UNVERIFIED_ITEM | journal が残る。アプリ確認後に確認解除する。終了コード1 |
| CONFIRMED | journal 解除済み。再開直前に bw sync を成功させる。失敗なら停止 |
| OUTPUT_EXISTS | 出力名が使用済み。既存ファイルを残し新しい名前で再実行する |
| BW_FAILED_数値 | journal の有無に応じて復旧し、再開直前に bw sync。失敗なら停止 |
| INTERRUPTED / INTERNAL_ERROR / VERIFY_FAILED | journal の有無に応じて復旧し、再開直前に bw sync。失敗なら停止 |
| その他の入力・出力エラー | XML・JSON・引数・保存先の条件を確認する。内容を端末へ貼らない |

未反映指定は終了コード1になります。UNSAFE_ITEM は通常のスキップとは別に数えます。

## 未確認事項

ID なしフィルタの実機取り込み、Gmail の条件長上限、Windows ブラウザから WSL の XML を
選べるか、空 Text フィールドの保存は実機確認が必要です。

## 開発

合成データだけを使います。チェックアウト内で次を実行します。

```sh
cd "$scripts"
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s . -p 'test_*.py'
```

Linux 専用の権限・実プロセステストは Linux で確認してください。
