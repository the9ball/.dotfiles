#!/usr/bin/env python3
"""slim.py - ツール出力を要約して返すスリム化ヘルパー（標準ライブラリのみ）。

ファイル引数または標準入力からテキスト / JSON を読み、判断に必要な部分だけの
要約を標準出力に出す。元の出力はファイルに保存したままにし、要約で判断できない
場合だけ元へ戻る運用を前提とする（tools/output-slim/README.md 参照）。

モード:
  --mode log   : エラー / 失敗行を前後1行つきで抽出し、末尾20行と総行数・
                 総文字数を併記する。連続する重複行は、元の行番号範囲を
                 保ったまま圧縮する。
  --mode json  : 構造要約（トップレベルのキー一覧、配列の件数と先頭要素の
                 キー構造、文字列は200文字で切り詰め）。値の全文は出さない。
                 JSON として読めない入力は「要約利用不可」と明示し、
                 終了コード 2 で終わる。
  --mode diff  : ファイル別の +/- 行数集計表とファイル一覧だけを出す。
                 hunk の内外を管理し、hunk 内の行は先頭1文字だけで集計する
                 （hunk 内の `---` / `+++` で始まる本文行をファイル区切りと
                 誤認しない）。Git の引用形式のパス名も解釈する。解析を
                 完走できない入力は不完全な結果として明示する。

共通: 末尾に元の文字数・要約後文字数・削減率を表示する。要約後文字数は
フッター付加前の要約本文の文字数。

使い方の例（元コマンドの標準エラーと終了コードを別に保持し、後続コマンドの
成否で元コマンドの成否を隠さない）:
  gh run view --log > /tmp/ci.log 2> /tmp/ci.err; echo $? > /tmp/ci.exitcode
  python3 slim.py --mode log /tmp/ci.log
  some-api-command > /tmp/resp.json 2> /tmp/resp.err; echo $? > /tmp/resp.exitcode
  python3 slim.py --mode json /tmp/resp.json
  git diff > /tmp/change.diff 2> /tmp/change.err; echo $? > /tmp/change.exitcode
  python3 slim.py --mode diff /tmp/change.diff
"""
import argparse
import json
import re
import sys
from collections import OrderedDict

ERROR_RE = re.compile(
    r"error|fail|FAILED|Traceback|Exception|ERROR|FATAL|assert"
    r"|exit status [1-9][0-9]*|terminated",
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


def compress_numbered(items):
    """Compress consecutive duplicate excerpt lines, keeping line ranges.

    items is a list of (line_number, content) tuples; None marks a '...'
    separator. Consecutive entries with identical content are collapsed
    into 'first-last: content (xN, ...)' so duplicates still compress
    after line numbers are attached.
    """
    out = []
    run_first = run_last = None
    run_content = None
    run_count = 0

    def flush():
        if run_content is None:
            return
        if run_count == 1:
            out.append(f"{run_first}: {run_content}")
        elif run_first == run_last:
            out.append(f"{run_first}: {run_content}  (x{run_count}, consecutive duplicates compressed)")
        else:
            out.append(f"{run_first}-{run_last}: {run_content}  (x{run_count}, consecutive duplicates compressed)")

    for item in items:
        if item is None:
            flush()
            run_first = run_last = None
            run_content = None
            run_count = 0
            out.append("...")
            continue
        lineno, content = item
        if content == run_content and lineno == (run_last or 0) + 1:
            run_last = lineno
            run_count += 1
        else:
            flush()
            run_first = run_last = lineno
            run_content = content
            run_count = 1
    flush()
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
        items = []
        last = None
        for idx in sorted(ctx):
            if last is not None and idx > last + 1:
                items.append(None)
            items.append((idx + 1, lines[idx]))
            last = idx
        out.extend(compress_numbered(items))
    else:
        out.append("(none)")
    out.append("")
    out.append("## tail (last 20 lines)")
    out.extend(compress_duplicates(lines[-20:]))
    return "\n".join(out) + "\n", True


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
    """Return (body, ok). Unparseable input is not a successful summary."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return f"# json summary\nsummary unavailable: invalid JSON: {e}\n", False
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
    return "\n".join(out) + "\n", True


def unquote_git_path(token):
    """Decode one path token from a diff header.

    Git quotes paths containing special characters as C-style strings
    (e.g. "b/sp ace.txt", with \\, \" and octal escapes). Unquoted tokens
    are returned unchanged. Raises ValueError on a malformed quoted token.
    """
    if not token.startswith('"'):
        return token
    if len(token) < 2 or not token.endswith('"'):
        raise ValueError(f"unterminated quoted path: {token!r}")
    body = token[1:-1]
    raw = bytearray()
    i = 0
    while i < len(body):
        ch = body[i]
        if ch != "\\":
            raw.extend(ch.encode("utf-8"))
            i += 1
            continue
        if i + 1 >= len(body):
            raise ValueError(f"dangling escape in quoted path: {token!r}")
        nxt = body[i + 1]
        if nxt in "01234567":
            j = i + 1
            digits = ""
            while j < len(body) and len(digits) < 3 and body[j] in "01234567":
                digits += body[j]
                j += 1
            raw.append(int(digits, 8))
            i = j
        elif nxt == "n":
            raw.append(0x0A)
            i += 2
        elif nxt == "t":
            raw.append(0x09)
            i += 2
        elif nxt in ('"', "\\"):
            raw.extend(nxt.encode("utf-8"))
            i += 2
        else:
            raise ValueError(f"unknown escape \\{nxt} in quoted path: {token!r}")
    return raw.decode("utf-8", errors="replace")


def split_diff_git_line(line):
    """Split a 'diff --git <old> <new>' line into its two path tokens.

    Handles quoted tokens, which may contain spaces. Returns None when
    the line cannot be split into exactly two tokens.
    """
    rest = line[len("diff --git "):]
    tokens = []
    i = 0
    while i < len(rest):
        if rest[i] == " ":
            i += 1
            continue
        if rest[i] == '"':
            j = i + 1
            while j < len(rest):
                if rest[j] == "\\":
                    j += 2
                    continue
                if rest[j] == '"':
                    break
                j += 1
            if j >= len(rest):
                return None
            tokens.append(rest[i:j + 1])
            i = j + 1
        else:
            j = rest.find(" ", i)
            if j == -1:
                j = len(rest)
            tokens.append(rest[i:j])
            i = j
    return tokens if len(tokens) == 2 else None


def strip_diff_prefix(path):
    """Drop the a/ or b/ prefix Git puts on diff header paths."""
    if path.startswith(("a/", "b/")):
        return path[2:]
    return path


def parse_header_path(text):
    """Parse the path part of a --- / +++ header line (outside a hunk)."""
    token = text.split("\t")[0].strip()
    return strip_diff_prefix(unquote_git_path(token))


HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def mode_diff(text):
    """Return (body, ok). ok is False when the parse did not complete."""
    files = OrderedDict()  # path -> [added, deleted]
    warnings = []
    current = None
    in_hunk = False
    old_left = new_left = 0

    def note_file(path):
        files.setdefault(path, [0, 0])
        return path

    for line in text.splitlines():
        consumed = False
        if in_hunk:
            if line.startswith("\\"):
                consumed = True  # "\ No newline at end of file"
            elif line.startswith("+"):
                if current is not None:
                    files[current][0] += 1
                new_left -= 1
                consumed = True
            elif line.startswith("-"):
                if current is not None:
                    files[current][1] += 1
                old_left -= 1
                consumed = True
            elif line.startswith(" ") or line == "":
                old_left -= 1
                new_left -= 1
                consumed = True
            else:
                warnings.append(f"unexpected line inside hunk: {line[:40]!r}")
                in_hunk = False
                # fall through: reprocess this line as a header line
            if consumed and old_left <= 0 and new_left <= 0:
                in_hunk = False
        if consumed:
            continue
        # Outside a hunk (or a line that ended a hunk abnormally).
        if line.startswith("diff --git "):
            tokens = split_diff_git_line(line)
            if tokens is None:
                warnings.append(f"unparsable diff --git line: {line[:80]!r}")
                current = None
                continue
            try:
                new_path = strip_diff_prefix(unquote_git_path(tokens[1]))
            except ValueError as e:
                warnings.append(str(e))
                current = None
                continue
            current = note_file(new_path)
        elif line.startswith("--- "):
            try:
                parse_header_path(line[4:])
            except ValueError as e:
                warnings.append(str(e))
        elif line.startswith("+++ "):
            try:
                current = note_file(parse_header_path(line[4:]))
            except ValueError as e:
                warnings.append(str(e))
                current = None
        elif line.startswith("rename to ") or line.startswith("copy to "):
            current = note_file(line.split(" ", 2)[2])
        elif line.startswith("rename from ") or line.startswith("copy from "):
            pass
        elif line.startswith("@@"):
            m = HUNK_RE.match(line)
            if m:
                old_left = int(m.group(2)) if m.group(2) is not None else 1
                new_left = int(m.group(4)) if m.group(4) is not None else 1
                in_hunk = True
            else:
                warnings.append(f"unparsable hunk header: {line[:80]!r}")
        # Other header lines (index, mode, Binary files, ...) need no count.
    if in_hunk:
        warnings.append("input ended inside a hunk; counts may be incomplete")
    out = []
    out.append("# diff summary")
    out.append(f"files_changed: {len(files)}")
    if warnings:
        out.append("parse_status: incomplete (see warnings; do not treat counts as exact)")
        out.append("warnings:")
        for w in warnings:
            out.append(f"- {w}")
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
    return "\n".join(out) + "\n", not warnings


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

    body, ok = MODES[args.mode](text)
    orig = len(text)
    slim_len = len(body)
    reduction = (1 - slim_len / orig) * 100 if orig else 0.0
    sys.stdout.write(body)
    sys.stdout.write("---\n")
    sys.stdout.write(f"original_chars: {orig}\n")
    sys.stdout.write(f"summary_chars: {slim_len}\n")
    sys.stdout.write(f"reduction_percent: {reduction:.1f}%\n")
    if not ok:
        # The summary is unavailable or incomplete; make that visible to
        # callers that only check the exit code.
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
