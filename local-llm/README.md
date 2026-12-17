# Qwenワーカーのコンテナ隔離

推論（llama.cpp）とハーネス（OpenCode）を両方コンテナに入れ、
内部ネットワークだけでつなぐ構成です。既定はCPU稼働
（llama.cppのCPUイメージ、`-ngl 0`、32Kコンテキスト）です。
MoEモデルのexpertはRAM側で読むため、生成速度は主にRAM帯域で決まります。

## ファイルの置き場所と受け渡し

| 対象 | 置き場所 | ハーネスから |
| --- | --- | --- |
| モデル | 名前付きボリューム `llama-cache` | 見えない（llamaコンテナだけがマウント） |
| 作業対象コード | WSL内またはWindows側の専用cloneをbind mount | 読み書き可 |
| 入力ファイル | clone内の `inbox/` など | 読み書き可 |
| 出力ファイル | clone内の `outbox/` など | 読み書き可 |
| セッション状態 | 名前付きボリューム `harness-home` | 読み書き可 |
| 専用clone以外のWindows側ファイル | `C:\` 配下など | 見えない |

受け渡しはbind mountしたclone経由です。WSL内に置いたcloneは、WSLや
Windowsのエクスプローラー（`\\wsl.localhost\Ubuntu\home\<user>\work\...`）から
アクセスできます。Windows側に置いたcloneは、Windowsから直接アクセスできます。
どちらもcloneに置いたファイルはコンテナに見え、コンテナが書いたファイルは
ホスト側でそのまま読めます。

コードの受け渡しはgitが基本です。コンテナ内では認証情報がないため
pushはできませんが、ローカルコミットは可能です。ホスト側で
専用cloneからfetchしてレビューし、問題なければ取り込んでください。

## 隔離の内容

- ハーネスから見えるホストのファイルは、専用cloneだけ
- `~/.ssh`、クラウド認証情報、ブラウザプロファイル等はマウントしない
- ネットワークは内部のみ。インターネット、git push、パッケージ取得は不可
- ハーネスは非root、capability全削除、rootfs読み取り専用
  （`run-worker.sh` は正の数値のUID/GIDのみ受け付け、0での起動を拒否）
- モデルボリュームはハーネスにマウントしない

コンテナはホストとカーネルを共有します。VMほどの境界ではないので、
信頼できないコードそのものを実行する用途には向きません。

## モデルはボリュームに置く

現在のcomposeは、llamaコンテナだけが `llama-cache` ボリュームを
マウントし、初回ダウンロードしたGGUFをそこに保持します。

利点:

- ハーネスからはモデルファイルに触れない
- コンテナを作り直しても再ダウンロード不要
- Windows側のファイルシステムを汚さない

欠点:

- 中身が見えにくい。確認は次のようにします

  ```bash
  docker compose run --rm -T --no-deps --entrypoint sh llama - <<'EOF'
  du -s -h /root/.cache && find /root/.cache -name "*.gguf"
  EOF
  ```

- バックアップや移行はボリューム単位になる
- Docker Desktopの仮想ディスクがその分大きくなる

GGUFを自分で管理したい場合は、WSL内の `~/models` を
llamaコンテナにだけ読み取り専用でbind mountし、`-hf` の代わりに
`-m /models/<file>.gguf` を指定する形も可能です。
その場合もハーネスにはマウントしません。

## 使い方（Windows + Docker Desktop + Linuxコンテナ）

前提はDocker DesktopのWSL2バックエンドです。既定はCPU稼働なので
GPUパススルーは不要です。GPU併用に変える場合は、composeのイメージと
`-ngl`、デバイス予約を環境に合わせて変更してください。

1. WSL2のメモリ上限を設定する

   下の「メモリの見積もりと調整」を参照してください。
   `wslconfig.example` を `%UserProfile%\.wslconfig` にコピーし、
   `wsl --shutdown` してからDocker Desktopを再起動してください。

2. 専用cloneを作る

   以下はWSL2のLinuxファイルシステム内に置く例です。Windows側に置く場合は
   「Windows側に専用cloneを置く場合（Git Bash）」を参照してください。
   `git worktree` は `.git` が本体リポジトリを指すため、
   worktreeだけをマウントするとコンテナ内でgitが動きません。
   専用cloneにしてください。
   ローカルパスから通常どおりcloneすると `.git/objects` のファイルが
   ハードリンクされます。ホストと同じUIDで動くワーカーが本体リポジトリと
   共有するオブジェクトを書き換えられるため、`--no-local` を指定してください。

   ```bash
   mkdir -p ~/work
   git clone --no-local ~/work/myproject ~/work/myproject-qwen
   cd ~/work/myproject-qwen
   git remote remove origin
   git switch -c qwen/worker
   mkdir -p inbox outbox
   ```

3. 設定リポジトリの `local-llm` ディレクトリに戻る

   以降の `docker compose` と `run-worker.sh` は、設定リポジトリの
   `local-llm` ディレクトリで実行します。

4. 初回だけモデルをダウンロードする

   通常構成は内部ネットワークのみなので、初回ダウンロード用に
   overrideを重ねます。モデルが読み込まれたらCtrl-Cで止めます。

   ```bash
   docker compose -f compose.yaml -f compose.download.yaml up llama
   docker compose -f compose.yaml -f compose.download.yaml down
   ```

5. 入力を置いて通常起動する

   指示書や入力ファイルはclone内（例: `inbox/TASK.md`）に置きます。

   ```bash
   WORKSPACE="$HOME/work/myproject-qwen" bash ./run-worker.sh
   ```

6. 終わったら本体リポジトリで差分をレビューする

   ワーカーは専用cloneの `.git/config` やhookを書き換えられます。
   `core.fsmonitor`、`core.pager`、`diff.external`、textconv、hookなどを通じて
   ホストの権限でコマンドが実行されるおそれがあるため、ワーカーが使った
   専用cloneを対象にホスト上で `git status` や `git diff` などを実行しないでください。
   Gitは信頼できないリポジトリからのfetchを想定しています。
   コンテナ内でワーカーに作業ブランチへコミットさせ、本体リポジトリから
   fetchして `FETCH_HEAD` を確認します。未コミットの成果物は `outbox/` などの
   ファイルをGitを使わず直接確認できます。

   ```bash
   cd ~/work/myproject
   git fetch ../myproject-qwen qwen/worker
   git diff HEAD...FETCH_HEAD
   git log FETCH_HEAD
   ```

### Windows側に専用cloneを置く場合（Git Bash）

WindowsのDocker CLIを使い、`WORKSPACE` には専用cloneのWindows絶対パスを
指定します。専用cloneはWSLの手順と同様に `--no-local` で作ります。

```bash
git clone --no-local /c/work/myproject /c/work/myproject-qwen
git -C /c/work/myproject-qwen remote remove origin
git -C /c/work/myproject-qwen switch -c qwen/worker
```

起動は設定リポジトリの `local-llm` ディレクトリから実行します。

```bash
MSYS_NO_PATHCONV=1 WORKSPACE='C:\work\myproject-qwen' bash ./run-worker.sh
```

Git BashがDocker CLIに渡すパスを自動変換して問題が出る場合は、
例のように `MSYS_NO_PATHCONV=1` を付けます。Git Bash、MSYS、Cygwinでは
コンテナのUID/GIDの既定値は `1000:1000` です。必要に応じて
`HOST_UID` と `HOST_GID` を指定できます。

Windows側のbind mountはWSLのLinuxファイルシステムよりファイルI/Oが
遅くなります。シェルスクリプトはLFを維持し、実行ビットや所有権の扱いが
Linuxと異なる点に注意してください。コンテナ内のGitが所有者の違いを
理由に専用cloneを拒否する場合は、そのcloneを信頼できると確認したうえで、
コンテナ内で `git config --global --add safe.directory /workspace` を実行します。

### メモリの見積もりと調整

コンテナのメモリ上限は、既定でllamaが `26g`、ハーネスが `6g` です。
llamaは約20.6 GiBのモデルに加え、KVキャッシュと計算用バッファを使います。
`--load-mode none` を指定すると、モデルはメモリマップを使わずに読み込まれ、
コンテナのプロセスメモリとして計上されます。
VMのメモリ枯渇を防ぐ主な手段はコンテナごとの上限です。
メモリ上限とメモリ・スワップ合計の上限を同じ値にそろえ、
各コンテナのスワップを無効にしています。

WSL2 VMのメモリ上限は、コンテナの上限の合計に、同じVMで動くほかの
ワークロードやOSの使用分を足し、余裕を持たせて設定します。たとえば
Windows側にも十分なRAMを残せるホストなら `48GB` が目安です。
起動中はWSL側で `free -h` などを使ってVMの利用可能メモリを確認し、
残りが少なくなったらタスクを止めてから `docker compose down` で停止します。

`LLAMA_MEM_LIMIT` はllamaのメモリ上限、`LLAMA_THREADS` は `-t` と
`-tb` のスレッド数、`LLAMA_HF_MODEL` は `-hf` で読むモデルを上書きします。
小型モデルで起動経路を確認する例です。初回ダウンロードにも同じモデル指定を使います。

```bash
LLAMA_MEM_LIMIT=8g LLAMA_THREADS=4 \
  LLAMA_HF_MODEL=unsloth/Qwen3-1.7B-GGUF:Q4_K_M \
  WORKSPACE="$HOME/work/myproject-qwen" bash ./run-worker.sh
```

## 並列実行はしない（排他制御）

コンテナが2つあること自体のオーバーヘッドは小さいです。
重いのはモデル推論で、CPUとRAM帯域を使い切ります。
ワーカーを並列にしても推論待ちが増えるだけで、速くはなりません。

運用は次の形が現実的です。

- llamaコンテナは常駐させ、モデルを読み込んだままにする
- ハーネスコンテナはタスクごとに使い捨てる
- 同時に走るタスクは1つだけに制限する

`run-worker.sh` は `flock` があればそれを使い、なければ `mkdir` で
ロックディレクトリを作り、`pid` ファイルに所有者のPIDを記録します。
排他制御が効くのは、同じ方式とロックの保存先を共有する起動同士です。
同じDocker環境を使う場合は、WSLとGit Bashをまたいで同時に起動しないでください。
ロック取得後にllamaを起動し、HTTPの `/health` が200を返す
（モデル読み込み完了）ことを確認してからハーネスを1つだけ実行します。

```bash
WORKSPACE="$HOME/work/myproject-qwen" bash ./run-worker.sh
```

スクリプトに引数を渡すと、そのままハーネスに渡ります。
引数があり、標準入力が端末でない場合はTTYを割り当てません。

強制終了などでディレクトリのロックが残った場合は、エラーに表示されるPIDと
実行中のプロセスを照合し、ワーカーとハーネスが動いていないことを確認します。
PIDを取得できない場合も、稼働中のワーカーがいないことを確認してから削除します。
取得に失敗したときに表示されるパスを使ってください。

```bash
lock_directory="${TMPDIR:-/tmp}/qwen-worker.lock.d"
rm -f -- "$lock_directory/pid" && rmdir -- "$lock_directory"
```

ハーネス側にはCPU上限を付け、テストやビルドが
推論側のCPUを奪いすぎないようにしています。コア数に合わせて調整してください。

## 実機受け入れチェックリスト

初回セットアップ時に、次を順に確認してください。

- [ ] `docker compose config` がエラーなく通る
- [ ] 初回ダウンロード（`compose.download.yaml`）の後、通常構成に戻しても
      モデルキャッシュが残り、再ダウンロードなしで起動する
- [ ] 通常起動時にハーネスから外部ネットワークへ出られない
      （例: ハーネス内で外部ホストへの接続が失敗する）
- [ ] ハーネスから専用clone以外（ホストのホーム、`~/.ssh` など）を
      参照できない
- [ ] OpenCodeがllamaサービスのモデルに到達でき、応答が返る
- [ ] `opencode.json` の設定（モデル、権限）がOpenCodeに読まれている
- [ ] 稼働中のllamaとハーネスでメモリ上限が有効になっている
      （`docker inspect --format '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' <コンテナID>`
      で、両方が設定した上限のバイト数と一致することを確認する。
      cgroup v2ではコンテナ内の `/sys/fs/cgroup/memory.max` が同じバイト数、
      `/sys/fs/cgroup/memory.swap.max` が `0` であることも確認する）

## 注意点

- セッション状態を初期化するには、ハーネス終了後に
  `docker volume rm local-llm_harness-home` を実行してください。
  `docker compose down -v` はモデルキャッシュも削除します。
- ハーネス内では依存パッケージを取得できません。必要なツールチェーンは
  `Containerfile.harness` にあらかじめ入れてください。
- 入力ファイルに秘密情報を含める場合は、clone内に置いた時点で
  ワーカーの作業範囲に入ります。必要なものだけを置いてください。
- コンテキストを64Kに上げる場合は、composeの `-c` と
  `opencode.json` の `limit.context` を両方変更してください。
- `opencode.json` の `apiKey: "local"` は、ローカルエンドポイント用の
  ダミー値です。実際の認証情報ではありません。
