#!/usr/bin/env python3
"""Cloudflare Computer / Code Mode PoC: トークン削減率のローカル測定スクリプト。

同一 PR について、
  - 従来型 (ベースライン): 既存の絞込・集計を含む実際の従来手順で、判断までに
    モデル文脈へ入る量 (このスクリプトの再構成はその近似であり、「全生 JSON を
    常に読む」仮定ではない。実測では追加展開・再取得・ツール応答枠・追加
    プロンプトも双方に計上すること。README「測定方法」参照)
  - PoC 型: Worker (src/index.ts) と同等の圧縮パケット + 判断までに実際に
    追加で入った入力の量
を比較し、削減率を出す。

推定トークンは「文字数 / 3.5」の概算であり、絶対値ではなく相対比較のための数字。
実入力 usage が取れる場合はそちらを優先し、取れない場合は文字ベースの
暫定判定であることを明記する (固定 tokenizer を使う場合はその名前を記録する)。
(日本語は実際にはこれより多くなる。README「測定方法」参照)

使い方:
    python3 scripts/measure_tokens.py https://github.com/<owner>/<repo>/pull/<number>
    python3 scripts/measure_tokens.py <owner>/<repo>#<number>
    python3 scripts/measure_tokens.py --fixture scripts/fixture_sample
    python3 scripts/measure_tokens.py --fixture scripts/fixture_sample --write-packet /tmp/packet.md

ライブ取得は gh CLI があればそれを使い、無ければ GitHub API を直接読む
(認証情報は環境変数 GITHUB_TOKEN があれば使う。public repo は未認証でも可)。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

EST_DIVISOR = 3.5  # 概算: 推定トークン = 文字数 / 3.5


def est_tokens(text: str) -> int:
    return math.ceil(len(text) / EST_DIVISOR)


def excerpt(text: str | None, limit: int) -> str:
    if not text:
        return ""
    flat = re.sub(r"\s+", " ", text).strip()
    return flat if len(flat) <= limit else flat[:limit] + " …(省略)"


# ---------------------------------------------------------------------------
# パケット生成 (src/index.ts の buildPrPacket と同等ロジック)
# ---------------------------------------------------------------------------

def ci_category(r) -> str:
    """CI の状態区分 (src/index.ts の ciCategory と同一)。"""
    if r.get("status") != "completed":
        return "待機・実行中"
    c = r.get("conclusion")
    if c == "success":
        return "成功"
    if c == "skipped":
        return "skip"
    if c == "neutral":
        return "neutral"
    if c in ("cancelled", "stale"):
        return "キャンセル等"
    return "失敗"


def build_packet(pr, files, issue_comments, review_comments, reviews, checks,
                 unresolved_threads, resolved_count) -> str:
    lines = []
    incomplete = []
    lines.append(f"# PR パケット: {pr.get('_repo', '')}#{pr.get('number', '')}")
    lines.append("- 用途: 正式詳細レビュー用 (全変更ファイル目録つき)。実 diff は展開手段で確認すること")
    lines.append(f"- タイトル: {pr.get('title', '')}")
    user = (pr.get("user") or {}).get("login", "?")
    base = pr.get("base") or {}
    head = pr.get("head") or {}
    lines.append(
        f"- 状態: {pr.get('state', '')}{' (Draft)' if pr.get('draft') else ''}"
        f" / 作成者: {user} / base: {base.get('ref', '?')} <- head: {head.get('ref', '?')}"
    )
    lines.append(f"- base SHA: {base.get('sha') or '(取得不能)'}")
    lines.append(f"- head SHA: {head.get('sha') or '(取得不能)'}")
    if not base.get("sha") or not head.get("sha"):
        incomplete.append("base/head SHA の一部を取得できなかった")
    lines.append(f"- merge-base SHA: {pr.get('_merge_base') or '(取得不能。Worker 側では compare API で取得)'}")
    lines.append(f"- 作成: {pr.get('created_at', '')} / 更新: {pr.get('updated_at', '')}")
    labels = [l.get("name", "") for l in pr.get("labels", [])]
    if labels:
        lines.append(f"- ラベル: {', '.join(labels)}")
    lines.append(f"- 本文抜粋: {excerpt(pr.get('body'), 800) or '(本文なし)'}")
    lines.append("")
    if len(files) < pr.get("changed_files", len(files)):
        incomplete.append(
            f"変更ファイル数が一致しない (PR 本体 {pr.get('changed_files')} 件 / 取得 {len(files)} 件)"
        )
    no_patch = [f for f in files if "patch" in f and f.get("patch") is None]
    if no_patch:
        incomplete.append(f"patch が返らなかったファイルが {len(no_patch)} 件ある")
    if unresolved_threads is None:
        incomplete.append("未解決スレッドの解決状態を取得できなかった")
    lines.append("## 完全性")
    if not incomplete:
        lines.append("- 不完全マーカーなし (取得範囲では欠落・打切りを検出していない)")
    else:
        lines.append("- **不完全**: 以下が取得不能・打切り・欠損のいずれかです。「なし」と読まないこと")
        for s in incomplete:
            lines.append(f"  - {s}")
    lines.append("")
    lines.append("## diffstat (変更量の上位 15 ファイル)")
    lines.append(
        f"- 変更ファイル {pr.get('changed_files', len(files))} 件"
        f" / +{pr.get('additions', 0)} -{pr.get('deletions', 0)}"
    )
    top = sorted(files, key=lambda f: f.get("changes", 0), reverse=True)[:15]
    for f in top:
        lines.append(
            f"- {f.get('filename')} ({f.get('status')})"
            f" +{f.get('additions', 0)} -{f.get('deletions', 0)}"
        )
    lines.append("")
    lines.append("## 全変更ファイル目録")
    for f in files:
        lines.append(
            f"- {f.get('filename')} ({f.get('status')})"
            f" +{f.get('additions', 0)} -{f.get('deletions', 0)}"
        )
    lines.append("")
    lines.append("## CI (現行 head 対象)")
    if checks is None:
        lines.append("- 取得不能: check-runs を取得できなかった (CI が無いという意味ではない)")
    elif checks.get("total_count", 0) == 0:
        lines.append("- 未実行: check-runs が 0 件 (必須 CI の有無は branch protection 側で別途確認すること)")
    else:
        runs = checks.get("check_runs", [])
        from collections import Counter
        counts = Counter(ci_category(r) for r in runs)
        summary = " / ".join(f"{k} {v}" for k, v in counts.items())
        lines.append(f"- 合計 {len(runs)} 件: {summary}")
        for r in runs:
            cat = ci_category(r)
            if cat != "成功":
                lines.append(
                    f"- {cat}: {r.get('name')} (status={r.get('status')},"
                    f" conclusion={r.get('conclusion') or 'なし'}) {r.get('html_url', '')}"
                )
        ok_names = [r.get("name") for r in runs if ci_category(r) == "成功"]
        if ok_names:
            lines.append(f"- 成功: {', '.join(ok_names)}")
    lines.append("")
    lines.append("## レビュー状態")
    latest = {}
    for r in reviews:
        login = (r.get("user") or {}).get("login")
        if login:
            latest[login] = r
    if not latest:
        lines.append("- レビューなし")
    for login, r in latest.items():
        cid = r.get("commit_id")
        head_sha = head.get("sha") or ""
        if cid:
            target = (f"対象 commit {cid[:7]} "
                      f"({'現行 head と一致' if cid == head_sha else '現行 head と不一致 = 旧 head 向け'})")
        else:
            target = "対象 commit 不明"
        lines.append(f"- {login}: {r.get('state')} ({r.get('submitted_at') or '日時不明'}, {target})")
    lines.append("")
    lines.append("## 未解決レビュースレッド")
    if unresolved_threads is None:
        lines.append(
            f"- 取得不能: スレッド解決状態を取得できなかった。レビューコメント総数: {len(review_comments)} 件。「未解決なし」と読まないこと"
        )
    else:
        lines.append(f"- 未解決 {len(unresolved_threads)} 件 / 解決済み {resolved_count} 件")
        for t in unresolved_threads[:20]:
            lines.append(f"- {t.get('path')} (@{t.get('author')}): {excerpt(t.get('body'), 200)}")
    lines.append("")
    lines.append("## 直近の会話コメント")
    lines.append(f"- Issue コメント総数: {len(issue_comments)} 件 (うち直近 3 件を抜粋)")
    for c in issue_comments[-3:]:
        login = (c.get("user") or {}).get("login", "?")
        lines.append(f"- @{login} ({c.get('created_at', '')}): {excerpt(c.get('body'), 200)}")
    lines.append("")
    lines.append("## 展開手段 (要約で足りない場合の追読先)")
    repo = pr.get("_repo", "")
    num = pr.get("number", "")
    lines.append(f"- 実 diff: GitHub API `GET /repos/{repo}/pulls/{num}` に `Accept: application/vnd.github.diff`、または PR の .diff URL")
    lines.append("- ファイル周辺全文: Contents API / ローカル clone で head を checkout して読む")
    lines.append("- 正式レビューでは現行規定どおり全差分確認を省略しないこと")
    return "\n".join(lines)


def baseline_text(pr, diff, issue_comments, review_comments, reviews, checks) -> str:
    """従来型でモデル文脈に入るテキストの再構成。

    注意: これは実作業の従来手順 (絞込・集計を含む) の近似再構成であり、
    実測では各タスクで実際にモデルへ入った入力 (追加展開・再取得・
    ツール応答枠・追加プロンプトを含む) を双方で計上して置き換えること。
    """
    parts = []
    parts.append(f"# {pr.get('title', '')}\n\n{pr.get('body') or ''}")
    parts.append(diff or "")
    for c in issue_comments:
        parts.append(c.get("body") or "")
    for c in review_comments:
        parts.append(c.get("body") or "")
    for r in reviews:
        parts.append(r.get("body") or "")
    if checks:
        parts.append(json.dumps(checks, ensure_ascii=False))
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# fixture モード
# ---------------------------------------------------------------------------

def load_fixture(fixture_dir: Path) -> dict:
    def load(name, default):
        path = fixture_dir / name
        if not path.exists():
            return default
        if path.suffix == ".json":
            return json.loads(path.read_text(encoding="utf-8"))
        return path.read_text(encoding="utf-8")

    pr = load("pr.json", {})
    threads_raw = load("threads.json", None)
    unresolved, resolved_count = None, 0
    if threads_raw is not None:
        unresolved = [t for t in threads_raw if not t.get("isResolved")]
        resolved_count = len(threads_raw) - len(unresolved)
    return {
        "pr": pr,
        "files": load("files.json", []),
        "diff": load("diff.txt", ""),
        "issue_comments": load("comments.json", []),
        "review_comments": load("review_comments.json", []),
        "reviews": load("reviews.json", []),
        "checks": load("check_runs.json", None),
        "unresolved": unresolved,
        "resolved_count": resolved_count,
    }


# ---------------------------------------------------------------------------
# ライブ取得 (gh CLI 優先、無ければ GitHub API)
# ---------------------------------------------------------------------------

def gh_api(path: str):
    """gh api で取得。失敗したら None。"""
    try:
        out = subprocess.run(
            ["gh", "api", path],
            check=True, capture_output=True, text=True, timeout=60,
        )
        return json.loads(out.stdout)
    except Exception:
        return None


def http_api(path: str):
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "cf-computer-poc-measure",
            **({"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"
                } if os.environ.get("GITHUB_TOKEN") else {}),
        },
    )
    with urllib.request.urlopen(req, timeout=60) as res:
        return json.loads(res.read().decode("utf-8"))


def fetch(path: str):
    if shutil.which("gh"):
        data = gh_api(path)
        if data is not None:
            return data
    return http_api(path)


def load_live(repo: str, number: int) -> dict:
    pr = fetch(f"/repos/{repo}/pulls/{number}")
    pr["_repo"] = repo
    pr["number"] = number
    files = fetch(f"/repos/{repo}/pulls/{number}/files?per_page=100")
    diff = "\n".join(f.get("patch", "") for f in files if f.get("patch"))
    issue_comments = fetch(f"/repos/{repo}/issues/{number}/comments?per_page=100")
    review_comments = fetch(f"/repos/{repo}/pulls/{number}/comments?per_page=100")
    reviews = fetch(f"/repos/{repo}/pulls/{number}/reviews?per_page=100")
    try:
        checks = fetch(f"/repos/{repo}/commits/{pr['head']['sha']}/check-runs?per_page=100")
    except Exception:
        checks = None
    # GraphQL の reviewThreads はローカル測定では省略し、未解決は None (取得不可) 扱い。
    # 実測で必要な場合は Worker 側 (/packet/pr) が GraphQL で取得する。
    return {
        "pr": pr,
        "files": files,
        "diff": diff,
        "issue_comments": issue_comments,
        "review_comments": review_comments,
        "reviews": reviews,
        "checks": checks,
        "unresolved": None,
        "resolved_count": 0,
    }


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def parse_target(target: str) -> tuple[str, int]:
    m = re.match(r"^https://github\.com/([^/]+/[^/]+)/pull/(\d+)", target)
    if m:
        return m.group(1), int(m.group(2))
    m = re.match(r"^([^/\s]+/[^/\s#]+)#(\d+)$", target)
    if m:
        return m.group(1), int(m.group(2))
    raise SystemExit(f"対象の形式が分かりません: {target}\n"
                     "PR URL か owner/repo#number で指定してください。")


def report(data: dict, label: str, packet_out: str | None) -> None:
    packet = build_packet(
        data["pr"], data["files"], data["issue_comments"],
        data["review_comments"], data["reviews"], data["checks"],
        data["unresolved"], data["resolved_count"],
    )
    base = baseline_text(
        data["pr"], data["diff"], data["issue_comments"],
        data["review_comments"], data["reviews"], data["checks"],
    )
    if packet_out:
        Path(packet_out).write_text(packet, encoding="utf-8")

    base_chars, poc_chars = len(base), len(packet)
    base_tok, poc_tok = est_tokens(base), est_tokens(packet)
    reduction = (1 - poc_chars / base_chars) * 100 if base_chars else 0.0

    print(f"対象: {label}")
    print("※ 推定トークンは文字数 / 3.5 の概算 (相対比較用)")
    print()
    print(f"{'方式':<10} {'文字数':>10} {'推定トークン':>12}")
    print(f"{'従来型':<10} {base_chars:>10,} {base_tok:>12,}")
    print(f"{'PoC型':<10} {poc_chars:>10,} {poc_tok:>12,}")
    print()
    print(f"削減率: {reduction:.1f}% (文字数ベース)")
    if reduction >= 30:
        print("判定目安: 合格ライン (30%以上) に届く水準")
    elif reduction >= 15:
        print("判定目安: 条件付き継続の範囲 (15〜30%)")
    else:
        print("判定目安: 不採用ライン (15%未満)")
    print("※ 判定は欠落チェック (レビューに必要な情報がパケットにあるか) とセットで行うこと")


def main() -> None:
    parser = argparse.ArgumentParser(description="PR のトークン削減率を測る")
    parser.add_argument("target", nargs="?", help="PR URL または owner/repo#number")
    parser.add_argument("--fixture", help="fixture ディレクトリ (ネットワークなし)")
    parser.add_argument("--write-packet", help="生成したパケットの保存先")
    args = parser.parse_args()

    if args.fixture:
        data = load_fixture(Path(args.fixture))
        label = f"fixture: {args.fixture}"
        if data["pr"]:
            data["pr"].setdefault("_repo", "fixture/sample-repo")
            data["pr"].setdefault("number", 42)
        report(data, label, args.write_packet)
        return

    if not args.target:
        parser.error("target か --fixture のどちらかが必要です")
    repo, number = parse_target(args.target)
    data = load_live(repo, number)
    report(data, f"{repo}#{number}", args.write_packet)


if __name__ == "__main__":
    main()
