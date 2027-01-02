#!/usr/bin/env python3
"""slim.py - ツール出力を要約して返すスリム化ヘルパー（標準ライブラリのみ）。

ファイル引数または標準入力からテキスト / JSON を読み、判断に必要な部分だけの
要約を標準出力に出す。元の出力はファイルに保存したままにし、要約で判断できない
場合だけ元へ戻る運用を前提とする（tools/output-slim/README.md 参照）。

モード:
  --mode log   : エラー / 失敗行を前後1行つきで抽出し、末尾20行と総行数・
                 総文字数を併記する。連続する重複行は圧縮する。
  --mode json  : 構造要約（トップレベルのキー一覧、配列の件数と先頭要素の
                 キー構造、文字列は200文字で切り詰め）。値の全文は出さない。
  --mode diff  : ファイル別の +/- 行数集計表とファイル一覧だけを出す。

共通: 末尾に元の文字数・要約後文字数・削減率を表示する。要約後文字数は
フッター付加前の要約本文の文字数。

使い方の例:
  gh run view --log > /tmp/ci.log; python3 slim.py --mode log /tmp/ci.log
  some-api-command > /tmp/resp.json; python3 slim.py --mode json /tmp/resp.json
  git diff > /tmp/change.diff; python3 slim.py --mode diff /tmp/change.diff
"""
import argparse
import json
import re
import sys
from collections import OrderedDict

ERROR_RE = re.compile(
    r"error|fail|FAILED|Traceback|Exception|ERROR|FATAL|assert",
    re.IGNORECASE,
)


def compress_duplicates(lines):
    """Collapse consecutive identical lines into 'line (xN)'."""
    out = []
    prev = None
    count = 0
    for line in lines:
        if line == prev:
            count += 1
        else:
            if prev is not None:
                out.append(prev if count == 1 else f"{prev}  (x{count}, consecutive duplicates compressed)")
            prev = line
            count = 1
    if prev is not None:
        out.append(prev if count == 1 else f"{prev}  (x{count}, consecutive duplicates compressed)")
    return out


def mode_log(text):
    lines = text.splitlines()
    out = []
    out.append("# log summary")
    out.append(f"total_lines: {len(lines)}")
    out.append(f"total_chars: {len(text)}")
    # Error / failure lines with +-1 context
    ctx = set()
    hits = []
    for i, line in enumerate(lines):
        if ERROR_RE.search(line):
            hits.append(i)
            for j in (i - 1, i, i + 1):
                if 0 <= j < len(lines):
                    ctx.add(j)
    out.append(f"error/failure hits: {len(hits)}")
    out.append("")
    out.append("## error/failure lines (+-1 line context)")
    if ctx:
        excerpt = []
        last = None
        for idx in sorted(ctx):
            if last is not None and idx > last + 1:
                excerpt.append("...")
            excerpt.append(f"{idx + 1}: {lines[idx]}")
            last = idx
        out.extend(compress_duplicates(excerpt))
    else:
        out.append("(none)")
    out.append("")
    out.append("## tail (last 20 lines)")
    out.extend(compress_duplicates(lines[-20:]))
    return "\n".join(out) + "\n"


def describe(value, depth=0):
    """Structural description; strings truncated to 200 chars, no full values."""
    if isinstance(value, dict):
        if depth >= 2:
            return f"object(keys={list(value.keys())})"
        parts = [f"{k}: {describe(v, depth + 1)}" for k, v in value.items()]
        return "object{" + ", ".join(parts) + "}"
    if isinstance(value, list):
        if not value:
            return "array(len=0)"
        return f"array(len={len(value)}, first={describe(value[0], depth + 1)})"
    if isinstance(value, str):
        preview = value[:200]
        suffix = "..." if len(value) > 200 else ""
        return f"string(len={len(value)}, preview={preview!r}{suffix})"
    if isinstance(value, bool):
        return "bool"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return "number"
    return type(value).__name__


def mode_json(text):
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return f"# json summary\ninvalid JSON: {e}\n"
    out = []
    out.append("# json summary")
    if isinstance(data, dict):
        out.append(f"type: object")
        out.append(f"top_level_keys ({len(data)}): {list(data.keys())}")
        for k, v in data.items():
            out.append(f"- {k}: {describe(v)}")
    elif isinstance(data, list):
        out.append("type: array")
        out.append(f"count: {len(data)}")
        if data:
            out.append(f"first_element_structure: {describe(data[0])}")
    else:
        out.append(f"type: {type(data).__name__}")
        out.append(f"value: {describe(data)}")
    return "\n".join(out) + "\n"


def mode_diff(text):
    files = OrderedDict()  # path -> [added, deleted]
    current = None
    for line in text.splitlines():
        if line.startswith("diff --git "):
            m = re.match(r"diff --git a/(.*?) b/(.*)$", line)
            current = m.group(2) if m else line[11:]
            files.setdefault(current, [0, 0])
        elif line.startswith("+++ b/"):
            current = line[6:]
            files.setdefault(current, [0, 0])
        elif line.startswith("+") and not line.startswith("+++"):
            if current is not None:
                files[current][0] += 1
        elif line.startswith("-") and not line.startswith("---"):
            if current is not None:
                files[current][1] += 1
    out = []
    out.append("# diff summary")
    out.append(f"files_changed: {len(files)}")
    out.append("")
    out.append("| file | + | - |")
    out.append("|---|---:|---:|")
    total_add = total_del = 0
    for path, (a, d) in files.items():
        out.append(f"| {path} | {a} | {d} |")
        total_add += a
        total_del += d
    out.append(f"| **total** | **{total_add}** | **{total_del}** |")
    out.append("")
    out.append("## files")
    for path in files:
        out.append(f"- {path}")
    return "\n".join(out) + "\n"


MODES = {"log": mode_log, "json": mode_json, "diff": mode_diff}


def main():
    ap = argparse.ArgumentParser(
        description="ツール出力を要約する。--mode log: エラー抽出 / json: 構造要約 / diff: ファイル別集計",
        epilog="例: python3 slim.py --mode log /tmp/ci.log",
    )
    ap.add_argument("--mode", choices=sorted(MODES), required=True)
    ap.add_argument("file", nargs="?", help="input file (default: stdin)")
    args = ap.parse_args()

    if args.file:
        with open(args.file, encoding="utf-8", errors="replace") as f:
            text = f.read()
    else:
        text = sys.stdin.read()

    body = MODES[args.mode](text)
    orig = len(text)
    slim_len = len(body)
    reduction = (1 - slim_len / orig) * 100 if orig else 0.0
    sys.stdout.write(body)
    sys.stdout.write("---\n")
    sys.stdout.write(f"original_chars: {orig}\n")
    sys.stdout.write(f"summary_chars: {slim_len}\n")
    sys.stdout.write(f"reduction_percent: {reduction:.1f}%\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
