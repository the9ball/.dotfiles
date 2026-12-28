# Muse ホーム記録のバックアップ

Muse のメモリと常駐ファイルの災害復旧用に、自前で最小構成のバックアップ／復元スクリプトを用意したものです。
外部サービスへは何も送信しません。出力はすべてローカルファイルで、保管先や送信経路はこのツールの範囲外です。

## 対象

ソースルート（既定はホームディレクトリ）からの相対パスで、次のものだけを収集します。

- 常駐ファイル: `MEMORY.md`、`AGENTS.md`、`SOUL.md`、`IDENTITY.md`、`USER.md`、`TOOLS.md`、`HEARTBEAT.md`
- `memory/` 配下
- `workspace/custom-skills/`、`workspace/custom-connectors/` 配下
- `workspace/goals/<goal>/GOAL.md`（goals 配下はこのファイルだけ）
- `workspace/cron.d/` 配下（cron 定義をファイルとしてエクスポートした記録）

cron 定義がファイルとして存在しない環境では、その分はバックアップに含まれません。
エクスポートしたファイルがある場合は、`workspace/cron.d/` へ置くか、`--extra-source` で対象範囲内のパスを追加指定してください。
シンボリックリンクは辿らず、リンク自体も収集しません。対象パスの中間にあるディレクトリ（`workspace` 自体や `workspace/goals` など）がリンクの場合も、その先は収集しません。`workspace/goals/` 配下のリンクされた goal ディレクトリや、`--extra-source` で渡したリンクされたディレクトリも同様に辿りません。収集後にリンクへ差し替わった場合も、ハッシュ計算時と zip 書き込み直前の全成分再検査で検出して中止します。
対象パスは正規相対パスの検証を通ったものだけを扱います。絶対パス、`..` や `.` の成分、空の成分、バックスラッシュやドライブ接頭辞を含むパスは、ファイルへアクセスする前に拒否します（`--extra-source` で `memory/../outside.txt` のような指定をしても収集されません）。

## 硬排除

次のいずれかに当たるファイルは、収集時と zip 書き込み直前の二回にわたって排除します（fail-closed）。
排除したファイルのパスは、マニフェストにもログにも残しません。件数だけを表示します。

- 名前が `.env`、`.env.*`、`*.pem`、`*.key`、`*.p12`、`*.pfx`、`*.keystore`、`*.crt`、`*.cer` に当たるもの
- 名前に `secret`、`token`、`credential`、`password`、`passwd`、`cookie`、`session`、`state` を含むもの
- 名前に `api_key`、`apikey`、`api-key`、`access_key`、`access-key`、`private_key`、`private-key`、`oauth`、`jwt`、`service_account`、`service-account`、`serviceaccount`、`adminsdk` を含むもの
- `auth.json`、`auth.toml`、`auth.yaml`、`auth.yml`、`auth.db`（SQLite のサイドカー `auth.db-wal`、`auth.db-shm`、`auth.db-journal` を含む）、`auth.sqlite`、`auth.sqlite3`、`key.json`、`.netrc`、`.npmrc`、`.envrc` の認証情報ファイル名に当たるもの
- `auth` という名前のディレクトリ配下（認証情報ストアとして使われる正確名のディレクトリ。大文字小文字の違いや、`auth.bak` のようなバックアップコピーの形でも同様に扱う）
- 排除対象ファイルのバックアップコピー（`.bak`、`.old`、`.orig`、`.save`、`~` を付けたもの。たとえば `auth.json.bak`。通常の記録のコピー、たとえば `notes.md.bak` は対象のまま）
- `*.lock`、`.write-lock`、`context.json`、`id_rsa*` などの SSH 鍵名、`*.pyc`、`*.pyo`
- `.git`、`__pycache__`、`node_modules`、`.venv` ディレクトリ配下

API キー類については、`key` や `auth` という部分文字列まで広げるのではなく、複合形（`api_key` など）と具体的なファイル名（`auth.json` など）で捕捉します。
広げると keyboard のメモや author 名を含む通常の記録まで巻き込んでしまうためで、通常の記録名はテストでも排除されないことを確認しています。
存在しない `--extra-source` への警告でも、硬排除に当たるパス名は出しません。

custom-connectors については、対象になるのは `connector.yaml`、`CONNECTOR.md`、`bin/` 配下のスクリプト等の通常ファイルだけで、状態ファイルや認証情報は上記の硬排除で落ちます。

## バックアップ

dry-run が既定です。対象一覧と排除件数だけを表示し、ファイルは作りません。

```sh
python3 tools/muse-backup/muse_backup.py
```

実際に書くときは `--execute` を付けます。出力先の既定は `~/muse-backups` です。

```sh
python3 tools/muse-backup/muse_backup.py --execute
```

出力は次の3点です。

- `muse-backup-<UTC時刻>.zip`: 本体。`manifest.json`（各ファイルの SHA-256 とサイズ）を含む
- `muse-backup-<UTC時刻>.zip.manifest.json`: マニフェストの包外コピー
- `muse-backup-<UTC時刻>.zip.sha256`: zip 自体の SHA-256（包外ハッシュ）

書き込みが終わると、zip に収録した実データをマニフェストと照合します。ハッシュ計算の後にソースファイルが更新されていたなどで一致しない場合は、zip を残さず失敗として扱います。

## 復元

復元も dry-run が既定です。zip 内の全パスを検証し、対象範囲外・非正規パス（絶対パス・`..` や `.` の成分・バックスラッシュ・ドライブ接頭辞）・硬排除に当たるパス・マニフェストに無いメンバーが1つでもあれば、アーカイブ全体を拒否して何も書きません。アーカイブ制御用の `manifest.json` 自体を通常ファイルとして列挙したマニフェストも拒否します。
パス検証に加えて、全メンバーの実データをマニフェストのサイズ・SHA-256 と照合します。この照合は dry-run でも行い、何も書き換える前に完了します。破損した zip やハッシュの合わないメンバーは、既存ファイルを置き換える前に失敗します。
検証エラーのメッセージには、硬排除に当たるパス名は出しません（件名のみで、パスは伏せます）。
復元先についても、復元先ルート自体・途中のディレクトリ・復元先ファイルのいずれかがシンボリックリンクであれば全体を拒否します。リンク越しに復元先の外へ書いたり、退避がリンク先のコピーになったりするのを防ぐためです。
`.sha256` が同梱されていれば、検証の前に zip 自体のハッシュも照合します。

```sh
python3 tools/muse-backup/muse_restore.py --archive ~/muse-backups/muse-backup-<時刻>.zip
python3 tools/muse-backup/muse_restore.py --archive ~/muse-backups/muse-backup-<時刻>.zip --execute
```

`--execute` では、上書きする既存ファイルを復元先配下の `.muse-backup-evacuated/<UTC時刻>/` へ退避してから書き、最後に全ファイルをマニフェストと照合します。
退避先についても、退避ディレクトリ・その途中のディレクトリ・退避先ファイルのいずれかがシンボリックリンクであれば、書き込み前に全体を拒否します。
既存の復元先が通常ファイルでないもの（ディレクトリなど）や、ハードリンクを持つ通常ファイルは、書き込み前に全体を拒否します。リンク先のファイルを巻き込んで書き換えないためです。
各ファイルの書き込みは、同じディレクトリ内の一時ファイルへ書いてマニフェストと照合してから置換します。既存ファイルの inode を直接書き換えたり、失敗時に切り詰められたファイルを残したりしません。
復元演練では `--destination-root` に空のディレクトリを指定してください。

## テスト

```sh
cd tools/muse-backup
python3 -B -m unittest discover -s . -p "test_*.py"
```

テストは一時ディレクトリに作ったダミーのホームツリーだけを使い、実データは読みません。
