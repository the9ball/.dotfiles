"""Bounded, strict input handling and private, no-replace output publication."""

from contextlib import contextmanager
import json
import os
import secrets
import stat
import sys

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
        # Non-blocking open keeps a FIFO from stalling before the regular-file check.
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
                             | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            raise InputError("INPUT_NOT_REGULAR_FILE")
        with os.fdopen(descriptor, "rb") as input_file:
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


SUPPORTED_PLATFORM = "linux"
# Local filesystems whose mode bits are a sound basis for the owner-only guarantee.
# overlay is accepted for container temporary directories whatever its lower layer is.
SUPPORTED_FILESYSTEMS = frozenset({"ext4", "xfs", "tmpfs", "overlay"})
MOUNTINFO_PATH = "/proc/self/mountinfo"
MOUNTINFO_LIMIT = 4 * 1024 * 1024
PRIVATE_FILE_MODE = 0o600


def require_supported_platform(platform=None):
    """Refuse every platform except Linux before any input is read.

    Raises:
        InputError: UNSUPPORTED_PLATFORM.
    """
    if (sys.platform if platform is None else platform) != SUPPORTED_PLATFORM:
        raise InputError("UNSUPPORTED_PLATFORM")


def filesystem_types(mountinfo, major, minor):
    """Return the filesystem types of every mountinfo row whose device is major:minor.

    Raises:
        InputError: UNSUPPORTED_FILESYSTEM for a row that cannot be parsed.
    """
    device = f"{major}:{minor}"
    types = set()
    for line in mountinfo.splitlines():
        fields = line.split(" ")
        if "-" not in fields:
            raise InputError("UNSUPPORTED_FILESYSTEM")
        separator = fields.index("-")
        # Six fields come before the separator and three (type, source, options) after it.
        if separator < 6 or len(fields) <= separator + 3 or not fields[separator + 1]:
            raise InputError("UNSUPPORTED_FILESYSTEM")
        if fields[2] == device:
            types.add(fields[separator + 1])
    return types


def require_supported_filesystem(directory_fd, mountinfo_path=MOUNTINFO_PATH):
    """Accept the open directory only when every mount of its device is an allowed type.

    The device comes from the descriptor itself, so path tricks such as
    ancestor symlinks or bind mounts cannot point the check elsewhere.

    Raises:
        InputError: UNSUPPORTED_FILESYSTEM when the type is not allowed or
            cannot be established.
    """
    device = os.fstat(directory_fd).st_dev
    try:
        with open(mountinfo_path, "rb") as mountinfo_file:
            data = mountinfo_file.read(MOUNTINFO_LIMIT + 1)
        if len(data) > MOUNTINFO_LIMIT:
            raise InputError("UNSUPPORTED_FILESYSTEM")
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise InputError("UNSUPPORTED_FILESYSTEM") from None
    types = filesystem_types(text, os.major(device), os.minor(device))
    if not types or not types <= SUPPORTED_FILESYSTEMS:
        raise InputError("UNSUPPORTED_FILESYSTEM")


@contextmanager
def private_work_directory():
    """Yield a descriptor for the owner-only working directory on supported Linux storage."""
    require_supported_platform()
    try:
        directory = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        raise InputError("UNSAFE_WORK_DIRECTORY") from None
    try:
        information = os.fstat(directory)
        if information.st_uid != os.geteuid() or information.st_mode & 0o077:
            raise InputError("UNSAFE_WORK_DIRECTORY")
        require_supported_filesystem(directory)
        yield directory
    finally:
        os.close(directory)


class _Destination:
    """One output: its open parent directory, final name and bytes, plus cleanup state."""

    def __init__(self, path, data):
        """Record the requested path and content; nothing is opened yet."""
        self.path = os.fspath(path)
        self.data = data
        self.directory_fd = None
        self.name = os.path.basename(self.path)
        self.temporary_name = None
        self.published_inode = None

    def open_parent(self, mountinfo_path):
        """Open and vet the parent directory, then check that the final name is free.

        Raises:
            InputError: INVALID_OUTPUT_PATH, UNSAFE_OUTPUT_DIRECTORY,
                UNSUPPORTED_FILESYSTEM or OUTPUT_EXISTS.
        """
        if self.name in ("", ".", "..") or not isinstance(self.data, bytes):
            raise InputError("INVALID_OUTPUT_PATH")
        try:
            self.directory_fd = os.open(os.path.dirname(self.path) or ".",
                                        os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError:
            raise InputError("UNSAFE_OUTPUT_DIRECTORY") from None
        info = os.fstat(self.directory_fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise InputError("UNSAFE_OUTPUT_DIRECTORY")
        require_supported_filesystem(self.directory_fd, mountinfo_path)
        try:
            os.lstat(self.name, dir_fd=self.directory_fd)
        except FileNotFoundError:
            return
        except OSError:
            raise InputError("UNSAFE_OUTPUT_DIRECTORY") from None
        raise InputError("OUTPUT_EXISTS")

    def identity(self):
        """Return (device, inode, name) identifying the final path through its parent."""
        info = os.fstat(self.directory_fd)
        return info.st_dev, info.st_ino, self.name

    def publish(self):
        """Write a private temporary file and link it to the final name without replacing anything."""
        temporary_name = f".{self.name}.{secrets.token_hex(8)}.tmp"
        file_descriptor = os.open(
            temporary_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            PRIVATE_FILE_MODE, dir_fd=self.directory_fd)
        # Record the name only once this run has created it, so cleanup never removes another file.
        self.temporary_name = temporary_name
        with os.fdopen(file_descriptor, "wb") as output_file:
            # A restrictive umask can also strip owner bits; restore exactly 0600.
            os.fchmod(output_file.fileno(), PRIVATE_FILE_MODE)
            output_file.write(self.data)
            output_file.flush()
            os.fsync(output_file.fileno())
            inode = os.fstat(output_file.fileno()).st_ino
        os.link(self.temporary_name, self.name, src_dir_fd=self.directory_fd,
                dst_dir_fd=self.directory_fd, follow_symlinks=False)
        self.published_inode = inode
        os.unlink(self.temporary_name, dir_fd=self.directory_fd)
        self.temporary_name = None
        os.fsync(self.directory_fd)

    def discard(self):
        """Remove this process's temporary file and, if it is still ours, the published name."""
        if self.directory_fd is None:
            return
        if self.temporary_name is not None:
            try:
                os.unlink(self.temporary_name, dir_fd=self.directory_fd)
            except OSError:
                pass
        if self.published_inode is not None:
            try:
                # Remove the final name only while it still points at the file this run wrote.
                if os.lstat(self.name, dir_fd=self.directory_fd).st_ino == self.published_inode:
                    os.unlink(self.name, dir_fd=self.directory_fd)
            except OSError:
                pass

    def close(self):
        """Close the parent directory descriptor if it was opened."""
        if self.directory_fd is not None:
            os.close(self.directory_fd)
            self.directory_fd = None


def publish_outputs(outputs, mountinfo_path=MOUNTINFO_PATH):
    """Publish (path, bytes) outputs in order as new owner-only files, or none of them.

    Every destination is vetted before any content is written. Each file is
    written to a private temporary file and linked to its final name, so a
    final name never shows partial content and is never replaced. If any
    step fails, files already published by this call are removed again.
    Atomicity is per file: an interruption between two publications can
    leave the earlier file in place.

    Raises:
        InputError: A vetting code, INVALID_OUTPUT_PATH for two outputs at
            the same path, or OUTPUT_FAILED when writing or linking fails.
    """
    destinations = [_Destination(path, data) for path, data in outputs]
    try:
        for destination in destinations:
            destination.open_parent(mountinfo_path)
        identities = [destination.identity() for destination in destinations]
        if len(set(identities)) != len(identities):
            raise InputError("INVALID_OUTPUT_PATH")
        try:
            for destination in destinations:
                destination.publish()
        except OSError:
            raise InputError("OUTPUT_FAILED") from None
    except BaseException:
        for destination in destinations:
            destination.discard()
        raise
    finally:
        for destination in destinations:
            destination.close()
