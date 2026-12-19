#!/usr/bin/env python3
"""Generate Gmail filter import XML from an exported filter set and an address list.

No network access, Gmail API or stored state: every run works only from its inputs.
"""

import argparse
import json
import os
import sys

import bitwarden
import filters_xml
import planner
from safe_io import (JSON_LIMIT, InputError, parse_json, publish_outputs, read_bounded,
                     read_stream_bounded, require_supported_platform)

EXIT_CODES = {planner.IMPORT_NOT_NEEDED: 0, planner.IMPORT_READY: 0,
              planner.ACTION_REQUIRED: 1, planner.LIMIT_EXCEEDED: 2}
INPUT_ERROR_EXIT = 2
INTERRUPTED_EXIT = 130
REPORT_NOTES = [
    "Detection is based on text references only: filters whose conditions mention neither a "
    "listed address nor its domain as a whole can still act on the same mail.",
    "A domain-wide condition on a parent domain is not applied to addresses in its subdomains.",
    "Whether Gmail import adds or replaces filters, how it handles duplicates and labels that "
    "do not exist yet is not verified; import each file only once and check the result as the "
    "README describes.",
    "After importing, export the filters again and rerun this tool; it should report "
    "IMPORT_NOT_NEEDED.",
]


class FixedCodeParser(argparse.ArgumentParser):
    """An argument parser whose errors carry a fixed code instead of echoing the arguments."""

    def error(self, message):
        """Raise INVALID_ARGUMENTS; argparse's message can quote what the user typed."""
        raise InputError("INVALID_ARGUMENTS")


def build_parser():
    """Build the command line parser with the `extract` and `generate` subcommands."""
    parser = FixedCodeParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    extract = subcommands.add_parser(
        "extract", help="read Bitwarden items from standard input and write an address list")
    extract.add_argument("--domain", action="append", required=True)
    extract.add_argument("--include-subdomains", action="store_true")
    extract.add_argument("--label", required=True)
    extract.add_argument("--output", required=True)
    generate = subcommands.add_parser(
        "generate", help="compare an address list with exported filters")
    generate.add_argument("--filters", required=True, help="filter XML exported from Gmail")
    generate.add_argument("--addresses", required=True, help="address list JSON")
    generate.add_argument("--report", required=True)
    generate.add_argument("--output-xml", required=True)
    return parser


def describe_filter(properties):
    """Return one report line listing a filter's properties in a stable order."""
    return "; ".join(f"{name}={json.dumps(value, ensure_ascii=False)}"
                     for name, value in sorted(properties.items()))


def render_report(result):
    """Return the report text for a classification result; it is the only output naming addresses."""
    lines = [f"summary: {result.summary}",
             f"existing filters: {result.existing_count}",
             f"additions: {len(result.additions)}",
             f"action required: {len(result.actions)}",
             f"unchanged: {len(result.unchanged)}",
             f"unlisted managed filters: {len(result.unlisted)}", ""]
    if result.summary == planner.LIMIT_EXCEEDED:
        lines += ["Gmail allows at most 1000 filters; the existing filters plus the additions "
                  "exceed it, so no import XML was written.", ""]
    if result.additions and result.summary != planner.LIMIT_EXCEEDED:
        lines.append("## Filters in the import XML")
        lines += [f"- to={decision.address} label={json.dumps(decision.label, ensure_ascii=False)}"
                  for decision in result.additions]
        lines.append("")
    for decision in result.actions:
        lines += [f"## {decision.classification} {decision.reason}: {decision.address}",
                  f"listed label: {json.dumps(decision.label, ensure_ascii=False)}",
                  "related existing filters:"]
        lines += [f"- {describe_filter(properties)}" for properties in decision.related]
        lines.append("steps:")
        lines += [f"{index}. {step}" for index, step in enumerate(decision.steps, 1)]
        lines.append("")
    if result.unlisted:
        lines.append("## Managed filters for addresses not in the list (information only)")
        lines += [f"- {describe_filter(properties)}" for properties in result.unlisted]
        lines += ["Delete such a filter in Gmail only if you decide it is no longer needed.", ""]
    lines.append("## Notes")
    lines += [f"- {note}" for note in REPORT_NOTES]
    return ("\n".join(lines) + "\n").encode("utf-8")


def run_generate(arguments):
    """Classify, publish the report and any import XML, print the summary and return the exit code."""
    if os.path.abspath(arguments.report) == os.path.abspath(arguments.output_xml):
        raise InputError("INVALID_OUTPUT_PATH")
    entries = filters_xml.parse_filter_export(
        read_bounded(arguments.filters, filters_xml.XML_LIMIT))
    domains, labels = planner.validate_address_list(
        parse_json(read_bounded(arguments.addresses, JSON_LIMIT)))
    result = planner.classify(entries, domains, labels)
    outputs = [(arguments.report, render_report(result))]
    if result.additions and result.summary != planner.LIMIT_EXCEEDED:
        outputs.append((arguments.output_xml, filters_xml.render_import(
            [(decision.address, decision.label) for decision in result.additions])))
    publish_outputs(outputs)
    xml_written = len(outputs) == 2
    print(f"{result.summary} additions={len(result.additions) if xml_written else 0} "
          f"action_required={len(result.actions)} unchanged={len(result.unchanged)} "
          f"unlisted={len(result.unlisted)} import_xml={'written' if xml_written else 'none'}")
    return EXIT_CODES[result.summary]


def run_extract(arguments, stdin):
    """Extract an address list from Bitwarden items on standard input and publish it."""
    document, warnings = bitwarden.extract(
        parse_json(read_stream_bounded(stdin, JSON_LIMIT)), arguments.domain, arguments.label,
        include_subdomains=arguments.include_subdomains)
    data = (json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    publish_outputs([(arguments.output, data)])
    for code, count in sorted(warnings.items()):
        print(f"warning: {code}={count}", file=sys.stderr)
    print(f"EXTRACTED entries={len(document['entries'])}")
    return 0


def main(argv=None, stdin=None, platform=None):
    """Run the CLI and return its exit code; every failure is reported as a fixed code only.

    Args:
        argv: Arguments without the program name; defaults to sys.argv.
        stdin: Binary stream for `extract`; defaults to sys.stdin.buffer.
        platform: Platform name for the support check; defaults to sys.platform.
    """
    try:
        arguments = build_parser().parse_args(argv)
        require_supported_platform(platform)
        if arguments.command == "extract":
            return run_extract(arguments, sys.stdin.buffer if stdin is None else stdin)
        return run_generate(arguments)
    except InputError as error:
        print(f"error: {error}", file=sys.stderr)
    except KeyboardInterrupt:
        print("error: INTERRUPTED", file=sys.stderr)
        return INTERRUPTED_EXIT
    except Exception:  # noqa: BLE001 - values and tracebacks must never reach the terminal.
        print("error: INTERNAL_FAILURE", file=sys.stderr)
    return INPUT_ERROR_EXIT


if __name__ == "__main__":
    sys.exit(main())
