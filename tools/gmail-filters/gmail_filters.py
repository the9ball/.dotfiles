"""Offline update and verification commands; diagnostics contain fixed codes only."""

import argparse
from collections import Counter
import json
import sys

from filters_xml import XML_LIMIT, parse_filter_export, render_import
from planner import ACTIONS, DEFAULTS, plan
from safe_io import (InputError, JSON_LIMIT, parse_json, publish_outputs, read_bounded,
                     read_stream_bounded, require_supported_platform)
from vault import normalize_domain, read_vault
from selfcheck import check_plan


class Parser(argparse.ArgumentParser):
    """Suppress argparse diagnostics that could echo sensitive arguments."""

    def error(self, message):
        """Replace argument error details with a fixed code."""
        raise InputError("INVALID_ARGUMENTS")


def signatures(filters):
    """Compare property multisets, ignoring IDs and Gmail's default size metadata."""
    return Counter(tuple(sorted((name, value) for name, value in entry["properties"].items()
                                if DEFAULTS.get(name) != value)) for entry in filters)


def load_filters(path):
    """Read and strictly validate one bounded XML export."""
    return parse_filter_export(read_bounded(path, XML_LIMIT))


def quoted(value):
    """Quote user values so control characters cannot forge report sections."""
    return json.dumps(value, ensure_ascii=False).encode("utf-8", "backslashreplace").decode("utf-8")


def conditions(entry):
    """Extract condition properties for readable change reporting."""
    return {name: value for name, value in entry["properties"].items()
            if name not in ACTIONS and DEFAULTS.get(name) != value}


def render_report(before, after, decisions, collected, summary, counts, organizations):
    """Render only changes and actionable specifications as Japanese UTF-8 text."""
    lines = ["処理結果: " + summary,
             f"入力 {len(before)} 件 / 出力 {len(after)} 件 / 組織項目 {organizations} 件",
             "判定件数: " + " ".join(f"{code}={count}" for code, count in sorted(counts.items())),
             "", "変更したフィルタ"]
    for index, entry in enumerate(after[:len(before)]):
        if entry == before[index]:
            continue
        label = entry["properties"].get("label", "")
        lines += ["ラベル: " + quoted(label), "変更前: " + quoted(conditions(before[index])),
                  "変更後: " + quoted(conditions(entry)),
                  "継承する動作: " + quoted({name: value for name, value in
                                          entry["properties"].items() if name in ACTIONS and name != "label"})]
        for address, row_label, status, _ in decisions:
            if status == "ADDED" and row_label == label:
                lines.append("追加元: " + quoted({"address": address,
                             "items": sorted({record[0] for record in collected.get(address, [])})}))
    lines += ["", "【新しいラベル：Gmail で確認してください】"]
    for entry in after[len(before):]:
        label = entry["properties"].get("label")
        sources = [{"address": address, "items": sorted(
                    {record[0] for record in collected.get(address, [])})}
                   for address, row_label, status, _ in decisions
                   if row_label == label and status == "NEW_LABEL"]
        lines.append(quoted({"label": label, "conditions": conditions(entry), "sources": sources}))
    reasons = {"CONFLICT": "同じアドレスの指定が矛盾しています",
               "AMBIGUOUS_LABEL": "対象フィルタを一意に選べません",
               "UNSUPPORTED_FILTER": "条件を安全に書き換えられません",
               "INVALID_VALUE": "指定値の形式が不正です",
               "NO_ADDRESS": "対象ドメインのアドレスがありません"}
    sections = [("反映しなかった指定", set(reasons)),
                ("未設定・参照のみ：確認してください", {"UNSET", "REFERENCED"}),
                ("登録済み：条件は照合していない", {"DONE"})]
    for title, statuses in sections:
        lines += ["", title]
        for address, label, status, detail in decisions:
            if status not in statuses or (status == "DONE" and not detail):
                continue
            names = [detail[0]] if status in ("NO_ADDRESS", "INVALID_VALUE") else sorted(
                {record[0] for record in collected.get(address, [])})
            lines.append(quoted({"code": status, "address": address, "label": label,
                                 "items": names, "reason": detail if status == "UNSUPPORTED_FILTER" and detail
                                 else reasons.get(status, detail),
                                 "specifications": [detail[1]] if status == "NO_ADDRESS" else
                                     list(detail[1]) if status == "INVALID_VALUE" else
                                     [record[1] for record in collected.get(address, [])]}))
    longest = max((len(value) for entry in after for value in conditions(entry).values()), default=0)
    lines += ["", f"最長の条件: {longest} 文字", f"対象外 EXCLUDED: {counts['EXCLUDED']} 件"]
    return ("\n".join(lines) + "\n").encode("utf-8")


def update(arguments):
    """Publish the complete planned export and private report without overwriting files."""
    domain = normalize_domain(arguments.domain)
    filters = load_filters(arguments.filters)
    collected, organizations = read_vault(
        parse_json(read_stream_bounded(sys.stdin.buffer, JSON_LIMIT)), domain)
    output, decisions = plan(filters, collected, domain)
    check_plan(filters, output, decisions, collected, domain)
    counts = Counter(row[2] for row in decisions)
    changed = output != filters
    summary = "LIMIT_EXCEEDED" if len(output) > 1000 else (
        "UPDATE_READY" if changed else "NO_CHANGE")
    outputs = [(arguments.report, render_report(filters, output, decisions, collected,
                                                summary, counts, organizations))]
    if changed and summary != "LIMIT_EXCEEDED":
        try:
            rendered = render_import(output)
            if parse_filter_export(rendered) != output:
                raise ValueError
        except Exception:
            raise InputError("SELF_CHECK_FAILED") from None
        outputs.append((arguments.output_xml, rendered))
    publish_outputs(outputs)
    print(summary, f"input={len(filters)} output={len(output)} organizations={organizations}",
          " ".join(f"{code}={count}" for code, count in sorted(counts.items())),
          file=sys.stderr if summary == "LIMIT_EXCEEDED" else sys.stdout)
    failures = {"CONFLICT", "AMBIGUOUS_LABEL", "UNSUPPORTED_FILTER", "INVALID_VALUE", "NO_ADDRESS"}
    return 2 if summary == "LIMIT_EXCEEDED" else int(bool(failures & counts.keys()))


def verify(arguments):
    """Print only the multiset comparison result and missing/unexpected counts."""
    expected, actual = signatures(load_filters(arguments.expected)), signatures(
        load_filters(arguments.actual))
    missing, unexpected = sum((expected - actual).values()), sum((actual - expected).values())
    if missing or unexpected:
        print(f"MISMATCH missing={missing} unexpected={unexpected}")
        return 1
    print("MATCH")
    return 0


def main(arguments=None):
    """Dispatch the command, containing exceptions before any traceback can escape."""
    try:
        require_supported_platform()
        parser = Parser()
        commands = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
        updating = commands.add_parser("update")
        for option in ("domain", "filters", "report", "output-xml"):
            updating.add_argument("--" + option, required=True)
        verifying = commands.add_parser("verify")
        verifying.add_argument("--expected", required=True)
        verifying.add_argument("--actual", required=True)
        parsed = parser.parse_args(arguments)
        return update(parsed) if parsed.command == "update" else verify(parsed)
    except InputError as error:
        print(str(error), file=sys.stderr)
    except KeyboardInterrupt:
        print("INTERRUPTED", file=sys.stderr)
    except Exception:
        print("INTERNAL_ERROR", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
