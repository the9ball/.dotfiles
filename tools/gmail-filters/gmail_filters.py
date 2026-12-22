"""Shared argument parsing and XML input for label-field maintenance."""

import argparse
from filters_xml import XML_LIMIT, parse_filter_export
from safe_io import InputError, read_bounded


class Parser(argparse.ArgumentParser):
    """Suppress argparse diagnostics that could echo sensitive arguments."""

    def error(self, message):
        """Replace argument error details with a fixed code."""
        raise InputError("INVALID_ARGUMENTS")


def load_filters(path):
    """Read and strictly validate one bounded XML export."""
    return parse_filter_export(read_bounded(path, XML_LIMIT))


