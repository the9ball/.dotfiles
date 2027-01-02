# review-packet

レビュー席間で共有する「レビューパケット」をローカルで生成し、従来型の取得量と比較測定するためのツールです。規約本体は `autonomous-agents/custom-instructions.md` の「レビュー席間でのパケット共有」の節にあります。

## 位置づけ

- パケット生成の**正規の入口はこのローカルスクリプト**です。Issue #597 で検討している Cloudflare Workers 上の前処理（Worker 化）は、他エージェントから同じパケットを呼べるようにするための別施策であり、このローカル生成とは独立しています。Worker 化の成否にかかわらず、ローカル生成は使い続けられます。
- スクリプトは Issue #597 / #601 の PoC で使った `measure_tokens.py` をそのまま取り込んだものです（出所: Muse ローカルの Cloudflare Computer PoC 準備物）。スクリプト内の docstring にある `scripts/measure_tokens.py` や Worker の `src/index.ts` への言及は、PoC 側の構成を指す歴史的な記述です。

## 使い方

```bash
# 実 PR の測定（gh CLI があればそれを使い、無ければ GitHub API を直接読む）
python3 tools/review-packet/measure_tokens.py https://github.com/<owner>/<repo>/pull/<number>
python3 tools/review-packet/measure_tokens.py <owner>/<repo>#<number>

# ネットワークなしで動く fixture モード
python3 tools/review-packet/measure_tokens.py --fixture tools/review-packet/fixture_sample

# パケット自体をファイルに残す（共有用）
python3 tools/review-packet/measure_tokens.py <PR URL> --write-packet /tmp/packet.md
```

## 注意

- 推定トークンは「文字数 / 3.5」の概算で、相対比較のための数字です。実入力 usage が取れる場合はそちらを優先してください。
- 削減率は欠落チェック（レビューに必要な情報がパケットにあるか）とセットで判定します。パケットはレビューでの全差分確認を省略する根拠にはなりません（規約の節を参照）。
- fixture の数値は合否判定には使いません。
