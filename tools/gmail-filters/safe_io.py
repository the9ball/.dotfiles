"""Bounded, strict input handling shared by the extractor and the generator."""

import json
import os
import stat

JSON_LIMIT = 32 * 1024 * 1024
MAX_JSON_NESTING = 64


class InputError(ValueError):
    """A failure carrying only a fixed code, never an input value."""


def _object_without_duplicates(pairs):
    """Build a JSON object from key/value pairs, rejecting duplicate keys."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError("DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _reject_constant(_):
    """Reject a non-finite JSON constant such as NaN or Infinity."""
    raise InputError("NONFINITE_JSON_NUMBER")


def _finite_float(value):
    """Parse a JSON float and reject values that overflow to infinity."""
    number = float(value)
    if not (-float("inf") < number < float("inf")):
        raise InputError("NONFINITE_JSON_NUMBER")
    return number


def _check_nesting(text):
    """Raise InputError when arrays and objects nest deeper than the limit, ignoring string contents."""
    nesting = 0
    in_string = escaped = False
    for character in text:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
        elif character == '"':
            in_string = True
        elif character in "[{":
            nesting += 1
            if nesting > MAX_JSON_NESTING:
                raise InputError("JSON_TOO_DEEP")
        elif character in "]}":
            nesting -= 1


def parse_json(data):
    """Strictly parse bounded UTF-8 JSON bytes.

    Duplicate keys, NaN/Infinity, overflowing numbers and deep nesting are
    refused. Errors carry fixed codes only.

    Raises:
        InputError: For any oversized, undecodable or invalid document.
    """
    if not isinstance(data, bytes):
        raise InputError("INVALID_JSON")
    if len(data) > JSON_LIMIT:
        raise InputError("INPUT_TOO_LARGE")
    try:
        text = data.decode("utf-8")
        _check_nesting(text)
        return json.loads(text, object_pairs_hook=_object_without_duplicates,
                          parse_constant=_reject_constant, parse_float=_finite_float)
    except InputError:
        raise
    except (ValueError, RecursionError, OverflowError):
        raise InputError("INVALID_JSON") from None


def read_bounded(path, limit):
    """Read at most `limit` bytes from a regular file, refusing larger or non-regular inputs.

    Raises:
        InputError: INPUT_UNREADABLE, INPUT_NOT_REGULAR_FILE or INPUT_TOO_LARGE.
    """
    try:
        with open(path, "rb") as input_file:
            if not stat.S_ISREG(os.fstat(input_file.fileno()).st_mode):
                raise InputError("INPUT_NOT_REGULAR_FILE")
            data = input_file.read(limit + 1)
    except OSError:
        raise InputError("INPUT_UNREADABLE") from None
    if len(data) > limit:
        raise InputError("INPUT_TOO_LARGE")
    return data


def read_stream_bounded(stream, limit):
    """Read at most `limit` bytes from a binary stream such as standard input.

    Raises:
        InputError: INPUT_UNREADABLE or INPUT_TOO_LARGE.
    """
    try:
        data = stream.read(limit + 1)
    except OSError:
        raise InputError("INPUT_UNREADABLE") from None
    if len(data) > limit:
        raise InputError("INPUT_TOO_LARGE")
    return data
