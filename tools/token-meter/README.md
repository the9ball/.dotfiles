# トークン利用量コレクタ

ChatGPT（Codex）とClaudeの5時間枠・週間枠の使用率とリセット日時を取得し、署名付きメールでMuseの「トークン利用量メーター」へ送るスクリプトです。任意でSlackにも利用枠を通知できます。

1. 取得: 各公式CLIのログイン状態を使い、CLI自身に使用量を問い合わせます。スクリプトは認証情報を読みません。
2. 署名: 使用量JSONをminisignで署名します。
3. 送信: ResendのHTTPS APIでMuse宛てにメールを送ります。
4. Slack（任意）: Incoming Webhookで5時間枠・週間枠のみを1メッセージで通知します。
5. 取り込み: Muse側が署名を検証し、成功した場合だけ取り込みます。

| サービス | 取得方法 | 取得する枠 |
| --- | --- | --- |
| ChatGPT | `codex app-server`の`account/rateLimits/read` | 5時間枠、週間枠 |
| Claude | `claude -p "/usage" --output-format stream-json`の`usage_report` | 5時間枠、週間枠、モデル別の週間枠 |

どちらもモデルを呼び出さないため、取得自体は利用枠を消費しません。
`codex app-server`と`usage_report`は実験的な機能で、CLIの更新により形式が変わることがあります。

## 必要なもの

- Python 3.12以降を実行できるuv、minisign 2系（どちらもこのリポジトリの`aqua.yaml`で導入できます）
- aquaで導入したCLIを使う場合は、`aqua.yaml`の絶対パスを設定した環境変数`AQUA_GLOBAL_CONFIG`。CLIを一時ディレクトリから起動するため、リポジトリ内で実行するときも必要です
- ChatGPTアカウントでログイン済みの`codex`、claude.aiアカウントでログイン済みの`claude`（片方だけでも動作します）
- 送信元ドメインを登録済みのResendアカウント（メール用）
- Slackにも通知する場合は、対象チャンネルに紐付けたSlackアプリのIncoming Webhook（任意）

Claude Codeは、`usage_report`を出力するバージョンが必要です。動作は2.1.358で確認しています。
APIキーでのログインや`claude setup-token`のトークンでは、使用量を取得できません。これらを環境変数に設定していても、CLIには渡さず、保存済みのログインを使います。
CLIとminisignに渡す環境変数は、`token_meter.py`の`INHERITED_VARIABLES`に挙げたものだけです。`HTTPS_PROXY`などのプロキシ設定や独自の証明書の設定も渡しません。

## 鍵を生成する

送信するPCごとに、次のコマンドを実行します。PowerShellでは、`mkdir -p`の代わりに`New-Item -ItemType Directory -Force`を使います。

```sh
mkdir -p ~/.config/token-meter
cd ~/.config/token-meter
minisign -G -E -W -p meter.pub -s meter.key
```

- `-E`は必須です。minisign 2系の既定はSLH-DSA形式なので、付け忘れるとMuse側で検証できません。スクリプトもEd25519以外の鍵による署名を拒否します。
- `-W`は、定期実行で入力待ちにならないように、鍵をパスワードなしで作る指定です。秘密鍵のファイルを読める人は誰でも署名できます。
- 秘密鍵`meter.key`はPCの外へ出さないでください。Secret Vaultにも入れないでください。

## Museに公開鍵を登録する

`meter.pub`の中身は秘密ではありません。Museとのチャットに貼り、トークン利用量メーターの検証用公開鍵として登録を依頼します。
Muse側は検証用ファイルとして保存し、以降の署名付きメールを取り込みます。
鍵を作り直したときは、新しい`meter.pub`の再登録が必要です。

## 環境変数を設定する

| 環境変数 | 内容 | ドライランでの要否 |
| --- | --- | --- |
| `RESEND_API_KEY` | ResendのAPIキー | 不要 |
| `TOKEN_METER_FROM` | 送信元アドレス（例: `token-meter@example.com`） | 不要 |
| `TOKEN_METER_TO` | Museの受信アドレス | 不要 |
| `TOKEN_METER_SLACK_WEBHOOK_URL` | Slack通知用のIncoming Webhook URL（秘密）。未設定/空文字で無効 | 任意 |
| `TOKEN_METER_SECRET_KEY` | 秘密鍵のパス。省略時は`~/.config/token-meter/meter.key` | 任意 |
| `TOKEN_METER_CODEX_HOME` | 使用量を取得するCodexのホーム（例: `~/.codex-personal`） | 任意 |
| `TOKEN_METER_CLAUDE_CONFIG_DIR` | 使用量を取得するClaudeの設定ディレクトリ（例: `~/.claude-personal`） | 任意 |

`TOKEN_METER_CODEX_HOME`と`TOKEN_METER_CLAUDE_CONFIG_DIR`は、複数のアカウントを使い分けている場合に指定します。スクリプトが起動するCLIにだけ`CODEX_HOME`、`CLAUDE_CONFIG_DIR`として渡すので、普段使うCLIのアカウントは変わりません。
省略すると、実行した環境の`CODEX_HOME`と`CLAUDE_CONFIG_DIR`に従い、それもなければ既定のアカウントの使用量を送ります。

APIキーは、Resendの管理画面で権限を「Sending access」にし、対象を送信元ドメインだけに限定して発行します。
キー、実ドメイン、実アドレス、Webhook URLをこのリポジトリに書かないでください。

Windowsでは、PowerShell 7.1以降（`Read-Host -MaskInput`対応）でユーザー環境変数に保存できます。APIキーは画面と履歴に残らないように入力します。

```powershell
[Environment]::SetEnvironmentVariable('RESEND_API_KEY', (Read-Host -MaskInput 'API key'), 'User')
[Environment]::SetEnvironmentVariable('TOKEN_METER_FROM', 'token-meter@example.com', 'User')
[Environment]::SetEnvironmentVariable('TOKEN_METER_TO', 'recipient@example.com', 'User')
# アカウントを使い分けている場合だけ設定します。
[Environment]::SetEnvironmentVariable('TOKEN_METER_CODEX_HOME', '~/.codex-personal', 'User')
[Environment]::SetEnvironmentVariable('TOKEN_METER_CLAUDE_CONFIG_DIR', '~/.claude-personal', 'User')
```

ユーザー環境変数は暗号化されず、同じユーザーのプログラムから読めます。設定後は、新しいターミナルを開いてください。

### Slack通知を有効にする（任意）

権限のあるメンバーが[Slack公式のIncoming Webhook手順](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/)に沿って、SlackアプリのIncoming Webhooksを有効にし、投稿先チャンネルを選んで承認します。非公開チャンネルの場合は先にそのメンバーである必要があります。URLはチャンネルに紐付くため、投稿先を設定時に確認してください。

標準のSlackアプリUIで発行される `https://hooks.slack.com/services/` にASCII英数字の3成分が続く形式だけに対応します。ほかのOAuth URL形式、Workflow Builder、GovSlackには対応しません。URL全体を秘密として扱い、ログやリポジトリに書かず、環境変数 `TOKEN_METER_SLACK_WEBHOOK_URL` に設定します。Windowsの場合は、PowerShell 7.1以降で次のコマンドを使い、画面と履歴にURLを残さず入力してユーザー環境変数に保存できます。

```powershell
[Environment]::SetEnvironmentVariable('TOKEN_METER_SLACK_WEBHOOK_URL', (Read-Host -MaskInput 'Slack webhook URL'), 'User')
```

ユーザー環境変数は暗号化されません。設定後は、新しいターミナルを開いてください。設定を削除するか空文字にすればSlack通知だけを無効にできます。漏洩した場合はSlack側でWebhookを失効・再発行して差し替えます。子CLIやminisignにはURLを渡しません。

Slack通知は環境プロキシを使用せず、既定のTLS検証を行います。リダイレクト、再試行は行いません。Resendの通信方法は従来どおりです。タイムアウトや切断・応答読み取りの失敗では、投稿済みか不明な場合があるため、チャンネルを確認してください。

毎回の取得結果のうち、ClaudeとCodexの有効な共通枠だけを、次の合成例の形式で1メッセージ（1〜4行）にして通知します。モデル別週間枠はメールだけに含みます。割合は整数に四捨五入し、リセットと取得日時はJST（固定UTC+09:00、分精度）です。

```text
[usage] service=claude window=5h used=23% reset=2030-01-01 15:30 JST fetched=2030-01-01 12:00 JST
[usage] service=codex window=weekly used=50% reset=2030-01-05 09:00 JST fetched=2030-01-01 12:00 JST
```

変化がなくても取得日時が更新されるので毎回通知します。読み手はservice/windowごとにfetchedが最新の有効な値を使い、resetに達した値と取得から30時間超の値は無効とします。これは読み手の鮮度ルールであり、投稿側での追加フィルタではありません。状態・差分・再送履歴は保存しません。

## 実行する

以下のコマンドは、リポジトリのルートで実行します。最初に、送信しないドライランで内容を確認します。

```sh
uv run --script tools/token-meter/token_meter.py --dry-run
```

使用量JSON、件名、メール本文が表示されます。Slackが有効ならWebhook URLのローカル形式検査と通知本文のプレビューも行います。どちらのHTTP送信も行いません。`--output-dir`を付けると、`usage.json`、`usage.json.minisig`、`message.txt`も書き出し、署名を手元で検証できます。

```sh
uv run --script tools/token-meter/token_meter.py --dry-run --output-dir ~/token-meter-check
minisign -V -p ~/.config/token-meter/meter.pub -m ~/token-meter-check/usage.json
```

確認後は、出力先のディレクトリを削除してください。引数なしで実行すると、メールを1通送信し、Slackが有効なら通知を1回投稿します。

```sh
uv run --script tools/token-meter/token_meter.py
```

メールに成功すると`sent: chatgpt, claude`のように送信したサービスを表示し、Slack成功時は`Slack sent`と表示します。Slack未設定/空文字なら従来のメール専用動作です。Slack有効時は両経路を独立して試行し、一方の失敗でも他方を続けます。終了コードは、有効な全経路が成功すれば0、経路の失敗・部分成功は1、引数の誤りは2です。片方のサービスの取得失敗や個別枠の省略は警告になり、有効な残りの枠を送信できれば失敗とはしません。ドライランでも無効なURLや対象枠がない場合はSlack側失敗となり、メールの成果物作成は継続します。逆にメール側が失敗してもSlackのプレビューを続けます。

## 定期実行する

スクリプトは定期実行を登録しません。必要なPCで、有効な各経路で手動の送信が成功してから登録します。
実行間隔は、Resendの契約プランの送信上限やSlack通知頻度を考慮して決めてください。

### Windowsタスクスケジューラ

タスクは、ターミナルで`$env:`に設定した値を引き継ぎません。上の環境変数は、すべてユーザー環境変数に保存してください。
特に`TOKEN_METER_CODEX_HOME`と`TOKEN_METER_CLAUDE_CONFIG_DIR`を保存し忘れると、エラーにならず、既定のアカウントの使用量を送ります。
登録前に新しいターミナルでドライランを実行し、目的のアカウントの使用率か確認してください。

PowerShellで、`$scriptPath`と`$pwshPath`を配置先の絶対パスに変えて実行します。次の例では30分ごとに実行し、直近の結果をログに残します。
`pwsh`という名前だけを指定すると、タスクから見つけられず、`0x80070002`で起動に失敗することがあります。aquaで導入した場合は、例のように`bin`にある`pwsh.exe`を指定します。`(Get-Command pwsh).Source`はバージョン別のパスを返すことがあり、更新後に使えなくなるおそれがあるため、使わないでください。

```powershell
$scriptPath = 'C:\path\to\token_meter.py'
$pwshPath = "$env:LOCALAPPDATA\aquaproj-aqua\bin\pwsh.exe"
$command = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; `$global:LASTEXITCODE = 1; uv run --script '$($scriptPath.Replace("'", "''"))' *> `"`$env:LOCALAPPDATA\token-meter.log`"; exit `$LASTEXITCODE"
$encodedCommand = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
$action = New-ScheduledTaskAction -Execute $pwshPath -Argument "-NoProfile -WindowStyle Hidden -EncodedCommand $encodedCommand"
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 30)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName 'Token Meter' -Action $action -Trigger $trigger -Settings $settings
```

この登録方法では、ユーザーがログオンしている間だけ実行されます。実行時にウィンドウが一瞬表示されることがあります。
登録後は、`Start-ScheduledTask -TaskName 'Token Meter'`で1回実行し（メールを1通送信し、Slackが有効なら1回通知します）、`(Get-ScheduledTaskInfo -TaskName 'Token Meter').LastTaskResult`が0になることと、ログの`sent:`の行と、Slackが有効なら`Slack sent`の行を確認してください。
解除するには、`Unregister-ScheduledTask -TaskName 'Token Meter'`を実行します。

### Linux・macOS

cronやsystemdのユーザータイマーから、上の送信コマンドを絶対パスで実行します。
定期実行の環境では`PATH`とシェルの環境変数が引き継がれないため、`uv`、`minisign`、`codex`、`claude`のある`PATH`と、上の環境変数（aquaを使う場合は`AQUA_GLOBAL_CONFIG`も）を明示してください。
通信の停滞で処理が残り続けないように、実行時間の上限も設定してください。cronでは`timeout 10m`（macOSではGNU coreutilsの導入が必要）、systemdでは`Type=oneshot`と`TimeoutStartSec=10min`を使えます。
APIキーやWebhook URLを書いたファイルは、`chmod 600`で本人だけが読めるようにします。

## トラブルシューティング

| 症状 | 確認すること |
| --- | --- |
| Muse側で署名検証に失敗する | 登録済みの公開鍵が、送信に使った秘密鍵の組か確認します。鍵を作り直した場合は再登録します。`--output-dir`で書き出したファイルを`minisign -V`で検証できれば、PC側の署名は正常です。 |
| `the secret key is not Ed25519` | `-E`なしで作ったSLH-DSA鍵です。`-E`を付けて作り直し、公開鍵を再登録します。 |
| `chatgpt`と`claude`が両方とも省略される、または`minisign could not sign` | aquaで導入している場合は、`AQUA_GLOBAL_CONFIG`が設定されているか確認します。 |
| `minisign could not sign` | `-W`なしで作ったパスワード付きの鍵か、壊れた鍵です。`-W`を付けて作り直します。 |
| `chatgpt is omitted` | `codex login status`で、ChatGPTアカウントでログインしているか確認します。 |
| `claude is omitted` | `claude`を起動し、`/usage`で枠が表示されるか確認します。 |
| `skipped ... windows beyond the receiver's limits` | Muse側の上限（1サービス8枠、枠の名前40文字）を超えるモデル別の週間枠です。その枠だけを省略します。 |
| `RESEND_API_KEY contains characters that a key cannot have` | 貼り付け時に改行や全角文字が混ざっています。設定し直します。 |
| `skipped ... has no reset time` | CLIがリセット日時を返さなかった枠です。その枠だけを省略します。 |
| `claude: skipped a usage row` | Claudeの未対応の枠か、値を読み取れない枠です。その枠だけを省略します。 |
| `Resend rejected the mail with HTTP status 401`または`403` | APIキー、キーのドメイン制限、送信元ドメインの登録状態を確認します。 |
| `Resend could not be reached or did not answer in time` | 送信されたかどうかは不明です。Resendの管理画面で確認します。 |
| `Slack webhook URL is invalid` | 標準形式のURLか確認します。URLそのものはログに出しません。 |
| `Slack has no usable plan-wide window` | 有効な5時間枠・週間枠がないので投稿しません。 |
| `Slack: skipped duplicate plan-wide window` | 同じサービス・同じ枠の値が重複しているため、その枠だけを省略します。 |
| `Slack: skipped window with invalid JST reset time` | リセット日時をJSTに変換できないため、その枠だけを省略します。 |
| `Slack rejected the post with HTTP status ...` / `Slack returned an unexpected success response` | Slackの設定、チャンネル、および応答状況を確認します。 |
| `Slack delivery is unknown; no automatic retry` | 投稿済みか不明です。投稿先チャンネルを確認します。 |
| `Slack route failed` | Slack経路の予期せぬ失敗です。詳細は秘密を含む可能性があるため表示しません。メール経路の結果とSlack側の設定を確認します。 |
| `mail route failed` | Slack有効時のメール経路の予期せぬ失敗です。詳細は秘密を含む可能性があるため表示しません。上記の安全なメール側エラーはSlack有効時も表示します。 |

取得に失敗したサービスは警告を出して省略し、残りのサービスだけを送ります。両方とも失敗した場合は、送信せずに終了コード1で終わります。
送信に失敗しても自動では再送しません。次回の実行で、その時点の使用量を新しく送ります。

## テスト

```sh
cd tools/token-meter
uv run --no-project --python 3.12 python -B -m unittest discover -s . -p "test_*.py"
```

テストは実使用量の取得、メール・Slackの外部送信を行いません。Slackは合成URLとfake HTTP transportで、CLI経路はmockで検証し、親環境のWebhook URLを継承しません。実アプリ・チャンネルへの投稿、実運用の認証・ネットワーク・スケジューラーへの登録は、このテストの検証範囲外です。minisignがある環境では、一時的な鍵で実際の署名と検証も確認します。
