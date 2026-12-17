# Qwenワーカーのコンテナ隔離

推論（llama.cpp）とハーネス（OpenCode）を両方コンテナに入れ、
内部ネットワークだけでつなぐ構成です。既定はCPU稼働
（llama.cppのCPUイメージ、`-ngl 0`、32Kコンテキスト）です。
MoEモデルのexpertはRAM側で読むため、生成速度は主にRAM帯域で決まります。

## ファイルの置き場所と受け渡し

| 対象 | 置き場所 | ハーネスから |
| --- | --- | --- |
| モデル | 名前付きボリューム `llama-cache` | 見えない（llamaコンテナだけがマウント） |
| 作業対象コード | WSL内の専用cloneをbind mount | 読み書き可 |
| 入力ファイル | clone内の `inbox/` など | 読み書き可 |
| 出力ファイル | clone内の `outbox/` など | 読み書き可 |
| セッション状態 | 名前付きボリューム `harness-home` | 読み書き可 |
| Windows側ファイル | `C:\` 配下 | 見えない |

受け渡しはbind mountしたclone経由です。ホスト側（WSLやWindowsの
エクスプローラーで `\\wsl.localhost\Ubuntu\home\<user>\work\...`）から
ファイルを置けばコンテナに見え、コンテナが書いたファイルは
そのままホスト側で読めます。`C:\` を直接マウントする必要はありません。

コードの受け渡しはgitが基本です。コンテナ内では認証情報がないため
pushはできませんが、ローカルコミットは可能です。ホスト側で
専用cloneからfetchしてレビューし、問題なければ取り込んでください。

## 隔離の内容

- ハーネスから見えるホストのファイルは、専用cloneだけ
- `~/.ssh`、クラウド認証情報、ブラウザプロファイル等はマウントしない
- ネットワークは内部のみ。インターネット、git push、パッケージ取得は不可
- ハーネスは非root、capability全削除、rootfs読み取り専用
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
  docker compose run --rm --no-deps --entrypoint sh llama \
    -c 'du -sh /root/.cache && find /root/.cache -name "*.gguf"'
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

1. WSL2のメモリ上限を上げる

   既定ではWSL2 VMはホストメモリの50%までしか使えません。
   大容量RAMでも既定ではその半分止まりです。
   `wslconfig.example` を `%UserProfile%\.wslconfig` にコピーし、
   `wsl --shutdown` してからDocker Desktopを再起動してください。

2. 専用cloneをWSL2のLinuxファイルシステム内に作る

   `C:\` 配下や `/mnt/c/...` はbind mountが遅く、権限や改行の問題も出ます。
   また `git worktree` は `.git` が本体リポジトリを指すため、
   worktreeだけをマウントするとコンテナ内でgitが動きません。
   専用cloneにしてください。

   ```bash
   mkdir -p ~/work
   git clone ~/work/myproject ~/work/myproject-qwen
   cd ~/work/myproject-qwen
   git remote remove origin
   git switch -c qwen/worker
   mkdir -p inbox outbox
   ```

3. 初回だけモデルをダウンロードする

   通常構成は内部ネットワークのみなので、初回ダウンロード用に
   overrideを重ねます。モデルが読み込まれたらCtrl-Cで止めます。

   ```bash
   docker compose -f compose.yaml -f compose.download.yaml up llama
   docker compose -f compose.yaml -f compose.download.yaml down
   ```

4. 入力を置いて通常起動する

   指示書や入力ファイルはclone内（例: `inbox/TASK.md`）に置きます。

   ```bash
   WORKSPACE=$HOME/work/myproject-qwen HOST_UID=$(id -u) HOST_GID=$(id -g) \
     docker compose run --rm harness
   ```

5. 終わったらホスト側で差分と出力をレビューする

   ```bash
   git -C ~/work/myproject-qwen status
   git -C ~/work/myproject-qwen diff
   ls ~/work/myproject-qwen/outbox
   ```

   取り込む場合は本体リポジトリから専用cloneをfetchします。

   ```bash
   cd ~/work/myproject
   git fetch ../myproject-qwen qwen/worker
   ```

## 並列実行はしない（排他制御）

コンテナが2つあること自体のオーバーヘッドは小さいです。
重いのはモデル推論で、CPUとRAM帯域を使い切ります。
ワーカーを並列にしても推論待ちが増えるだけで、速くはなりません。

運用は次の形が現実的です。

- llamaコンテナは常駐させ、モデルを読み込んだままにする
- ハーネスコンテナはタスクごとに使い捨てる
- 同時に走るタスクは1つだけに制限する

`run-worker.sh` がその排他制御をします。`flock` で二重起動を防ぎ、
llamaを起動して、HTTPの `/health` が200を返す（モデル読み込み完了）
ことを確認してからハーネスを1つだけ実行します。過去ログの検索では
判定しないため、前回起動時のログで誤って開始することはありません。

```bash
WORKSPACE=$HOME/work/myproject-qwen bash run-worker.sh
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
- [ ] ハーネスから専用clone以外（ホストのホーム、`~/.ssh`、`C:\` 配下など）を
      参照できない
- [ ] OpenCodeがllamaサービスのモデルに到達でき、応答が返る
- [ ] `opencode.json` の設定（モデル、権限）がOpenCodeに読まれている

## 注意点

- ハーネス内では依存パッケージを取得できません。必要なツールチェーンは
  `Containerfile.harness` にあらかじめ入れてください。
- clone内の `.git` も書き換え可能です。ホスト側でhookや
  `.git/config` の変更を無条件に実行しないでください。
- 入力ファイルに秘密情報を含める場合は、clone内に置いた時点で
  ワーカーの作業範囲に入ります。必要なものだけを置いてください。
- コンテキストを64Kに上げる場合は、composeの `-c` と
  `opencode.json` の `limit.context` を両方変更してください。
- `opencode.json` の `apiKey: "local"` は、ローカルエンドポイント用の
  ダミー値です。実際の認証情報ではありません。
