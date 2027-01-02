#!/usr/bin/env python3
"""提出前自己確認ヘルパー（Issue #599、tools/presubmit）。

PR について以下をチェックし、要約（項目ごとの PASS/FAIL/要確認 と最小限の
根拠）だけを標準出力に出す。全文データは --log-file に JSON で残す。

  (a) PR本文の Closes / Refs 記載の有無と対象 Issue 番号の抽出
  (b) diff 統計（変更ファイル数、生成/ロックファイル混入の検出）
  (c) head に対する CI チェック状態の要約
  (d) 変更で実際に消えた文言に対する pin テスト側の追随候補 grep
      （--repo-dir に head 時点のローカル clone がある場合のみ。
        削除行から抽出した語句でも、diff の追加行や head 側の変更ファイルに
        残っている語句は「消えていない」として候補から除外する）

取得は公開リポジトリ前提で匿名 GitHub API を使う（gh CLI が認証済みの
環境ではそちらでも可だが、本ツールは urllib のみで完結させる）。
標準ライブラリのみ。

限界: 潰せるのは形式面の指摘（Closes/Refs 漏れ、pin 追随漏れ、CI 未確認、
生成物混入）までで、手順・文言の意味的な正確さの指摘は対象外。
結果はレビュー指摘（HOLD）の根拠にも、push 前の必須チェックにもならない。
"""

import argparse
import json
import re
import subprocess
import sys
import urllib.request

API = "https://api.github.com"


def fetch(url, accept=None):
    req = urllib.request.Request(url, headers={"User-Agent": "presubmit-poc"})
    if accept:
        req.add_header("Accept", accept)
    with urllib.request.urlopen(req) as r:
        return r.read().decode("utf-8", errors="replace")


LOCK_PATTERNS = [
    r"(^|/)package-lock\.json$", r"(^|/)yarn\.lock$", r"(^|/)pnpm-lock\.yaml$",
    r"(^|/)Cargo\.lock$", r"(^|/)poetry\.lock$", r"(^|/)composer\.lock$",
    r"(^|/)Gemfile\.lock$",
]
GENERATED_PATTERNS = [
    r"(^|/)dist/", r"(^|/)build/", r"\.min\.js$", r"\.min\.css$",
    r"(^|/)__generated__/", r"\.generated\.[^.]+$",
]


def check_closes_refs(body):
    body = body or ""
    closes = re.findall(r"(?i)\b(?:closes|close|closed|fixes|fix|fixed|resolves|resolve|resolved)\s+#(\d+)", body)
    refs = re.findall(r"(?i)\brefs?\s+#(\d+)", body)
    mentions = sorted(set(re.findall(r"#(\d+)", body)))
    if closes:
        return "PASS", f"Closes 対象: {', '.join('#' + n for n in closes)}"
    if refs:
        return "PASS", f"Refs 対象: {', '.join('#' + n for n in refs)}（Closes なし）"
    ev = f"本文に Closes/Refs 記載なし。#番号の言及のみ: {mentions if mentions else 'なし'}"
    return "要確認", ev + "（閉じてよい Issue かは機械判定不可のため FAIL にしない）"


def check_diff(files):
    total_add = sum(f.get("additions", 0) for f in files)
    total_del = sum(f.get("deletions", 0) for f in files)
    names = [f["filename"] for f in files]
    hits = []
    for n in names:
        if any(re.search(p, n) for p in LOCK_PATTERNS):
            hits.append(f"{n}（ロックファイル）")
        elif any(re.search(p, n) for p in GENERATED_PATTERNS):
            hits.append(f"{n}（生成物候補）")
    head = f"変更 {len(names)} ファイル +{total_add}/-{total_del}"
    if hits:
        return "要確認", head + "。混入候補: " + "; ".join(hits)
    return "PASS", head + "。生成/ロックファイルの混入なし"


def check_ci(repo, sha, log):
    try:
        data = json.loads(fetch(f"{API}/repos/{repo}/commits/{sha}/check-runs?per_page=100"))
    except Exception as e:  # 取得不能は空データで代替せず明記する
        return "要確認", f"check-runs 取得不能: {e}"
    runs = data.get("check_runs", [])
    log["check_runs_raw"] = runs
    if not runs:
        return "要確認", "check-runs 0件（CI未設定か取得範囲外）"
    bad = [r["name"] for r in runs if r.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required")]
    pending = [r["name"] for r in runs if r.get("status") != "completed"]
    ok = sum(1 for r in runs if r.get("conclusion") in ("success", "skipped", "neutral"))
    ev = f"{len(runs)}件中 success等 {ok}件"
    if bad:
        return "FAIL", ev + "。失敗: " + ", ".join(bad)
    if pending:
        return "要確認", ev + "。未完了: " + ", ".join(pending)
    return "PASS", ev + "（全件完了・失敗なし）"


def extract_terms(diff_text):
    """削除行から、pin されうる特徴的な語句（`...` 囲み、UPPER_SNAKE、識別子）を抽出する。"""
    terms = set()
    for line in diff_text.splitlines():
        if line.startswith("-") and not line.startswith("---"):
            text = line[1:]
            for m in re.findall(r"`([^`]{2,60})`", text):
                terms.add(m.strip())
            for m in re.findall(r"\b[A-Z][A-Z0-9_]{3,}\b", text):
                terms.add(m)
    return sorted(t for t in terms if t)


def filter_disappeared_terms(diff_text, repo_dir, changed_files):
    """削除行の語句から、実際に消えたものだけを残す。

    diff の追加行に残っている語句と、head 側の変更ファイルの内容に
    残っている語句は「消えていない」として候補から除外する。
    """
    terms = extract_terms(diff_text)
    if not terms:
        return [], 0
    added_text = "\n".join(
        line[1:] for line in diff_text.splitlines()
        if line.startswith("+") and not line.startswith("+++"))
    head_texts = []
    if repo_dir:
        for name in changed_files:
            try:
                with open(f"{repo_dir}/{name}", encoding="utf-8", errors="replace") as fh:
                    head_texts.append(fh.read())
            except OSError:
                continue
    disappeared = []
    for term in terms:
        if term in added_text:
            continue
        if any(term in text for text in head_texts):
            continue
        disappeared.append(term)
    return disappeared, len(terms)


def check_pin(diff_text, repo_dir, changed_files):
    if not repo_dir:
        return "要確認", "ローカル clone 未指定のため未実施"
    terms, extracted = filter_disappeared_terms(diff_text, repo_dir, changed_files)
    if extracted == 0:
        return "PASS", "削除行から pin 候補の語句が抽出されなかった"
    if not terms:
        return "PASS", f"抽出語句 {extracted} 件はすべて head 側に残存（実際に消えた語句なし）"
    # head 時点の clone で、テストらしきファイル（変更対象外）だけを grep する
    try:
        files = subprocess.run(
            ["git", "-C", repo_dir, "ls-files"],
            capture_output=True, text=True, check=True).stdout.splitlines()
    except Exception as e:
        return "要確認", f"clone のファイル一覧取得不能: {e}"
    test_files = [f for f in files
                  if f not in changed_files
                  and ("/test" in f or ".test." in f or "test_" in f.split("/")[-1]
                       or f.split("/")[-1].startswith("test"))]
    if not test_files:
        return "要確認", "テストらしきファイルがリポジトリに無い"
    candidates = []
    for term in terms:
        r = subprocess.run(["grep", "-l", "-F", "--", term] + test_files,
                           cwd=repo_dir, capture_output=True, text=True)
        hit = [h for h in r.stdout.splitlines() if h]
        if hit:
            candidates.append(f"「{term}」→ {', '.join(hit[:3])}")
    if candidates:
        return "要確認", "追随候補（実際に消えた文言が未変更のテスト側に残存）: " + "; ".join(candidates[:5])
    return "PASS", f"実際に消えた語句 {len(terms)} 件は未変更のテスト側に残存なし"


def main():
    ap = argparse.ArgumentParser(description="提出前自己確認ヘルパー（#599 PoC）")
    ap.add_argument("repo", help="owner/name")
    ap.add_argument("number", type=int, help="PR番号")
    ap.add_argument("--repo-dir", default=None, help="head 時点のローカル clone（pin grep 用）")
    ap.add_argument("--log-file", default=None, help="全ログ JSON の保存先")
    args = ap.parse_args()

    log = {}
    pr = json.loads(fetch(f"{API}/repos/{args.repo}/pulls/{args.number}"))
    files = json.loads(fetch(f"{API}/repos/{args.repo}/pulls/{args.number}/files?per_page=100"))
    diff_text = fetch(f"{API}/repos/{args.repo}/pulls/{args.number}", accept="application/vnd.github.diff")
    log.update({"pr": pr, "files": files, "diff": diff_text})

    sha = pr["head"]["sha"]
    results = [
        ("(a) Closes/Refs", check_closes_refs(pr.get("body"))),
        ("(b) diff統計", check_diff(files)),
        ("(c) CI状態", check_ci(args.repo, sha, log)),
        ("(d) pin追随候補", check_pin(diff_text, args.repo_dir, [f["filename"] for f in files])),
    ]
    if args.log_file:
        with open(args.log_file, "w", encoding="utf-8") as fh:
            json.dump(log, fh, ensure_ascii=False, indent=1)

    print(f"PR: {args.repo}#{args.number} {pr['title']}")
    print(f"head: {sha} / state: {pr['state']}" + ("（merged）" if pr.get("merged_at") else ""))
    for name, (status, evidence) in results:
        print(f"[{status}] {name}: {evidence}")
    if args.log_file:
        print(f"全ログ: {args.log_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
