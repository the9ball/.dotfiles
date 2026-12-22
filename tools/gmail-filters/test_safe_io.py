import io
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

import safe_io
from safe_io import (InputError, filesystem_types, parse_json, publish_outputs, read_bounded,
                     read_stream_bounded, require_supported_filesystem,
                     require_supported_platform)

ON_LINUX = sys.platform == "linux"
IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def mountinfo_line(device, filesystem_type, mount_point="/tmp"):
    """Return one /proc/self/mountinfo row for a device "major:minor" and filesystem type."""
    return (f"36 35 {device} / {mount_point} rw,relatime shared:1 - {filesystem_type} "
            f"/dev/sda1 rw\n")


class Platform(unittest.TestCase):
    def test_only_linux_is_supported(self):
        """Linux passes; Windows, macOS and other POSIX systems are refused."""
        require_supported_platform("linux")
        for platform in ("win32", "cygwin", "darwin", "freebsd14", ""):
            with self.subTest(platform=platform), self.assertRaises(InputError) as raised:
                require_supported_platform(platform)
            self.assertEqual(str(raised.exception), "UNSUPPORTED_PLATFORM")


class MountinfoParsing(unittest.TestCase):
    def test_types_of_matching_rows_are_collected(self):
        """Every row with the device contributes its type; other devices are ignored."""
        text = (mountinfo_line("8:1", "ext4") + mountinfo_line("8:1", "ext4", "/bind")
                + mountinfo_line("0:52", "9p", "/mnt/c")
                + "40 35 8:2 / /opt rw shared:2 master:1 - xfs /dev/sdb rw\n")
        self.assertEqual(filesystem_types(text, 8, 1), {"ext4"})
        self.assertEqual(filesystem_types(text, 0, 52), {"9p"})
        self.assertEqual(filesystem_types(text, 8, 2), {"xfs"})
        self.assertEqual(filesystem_types(text, 9, 9), set())

    def test_unparsable_rows_are_refused(self):
        """Rows without the separator, with too few fields or an empty type are refused."""
        for text in ("36 35 8:1 / /tmp rw ext4 /dev/sda1 rw\n", "36 - ext4\n",
                     "36 35 8:1 / /tmp rw - ext4\n", "36 - ext4 /dev/sda1 rw\n", "36 35 8:1 / /tmp rw - ext4 /dev/sda1\n",
                     "36 35 8:1 / /tmp rw shared:1 -\n", "36 35 8:1 / /tmp rw shared:1 -  x\n"):
            with self.subTest(text=text), self.assertRaises(InputError) as raised:
                filesystem_types(text, 8, 1)
            self.assertEqual(str(raised.exception), "UNSUPPORTED_FILESYSTEM")


@unittest.skipUnless(ON_LINUX, "descriptor-based output needs Linux")
class FilesystemCheck(unittest.TestCase):
    def setUp(self):
        """Create a private temporary directory and open it as the checked descriptor."""
        self.directory = tempfile.mkdtemp()
        self.addCleanup(os.rmdir, self.directory)
        self.directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, self.directory_fd)
        device = os.fstat(self.directory_fd).st_dev
        self.device = f"{os.major(device)}:{os.minor(device)}"

    def check_with(self, text):
        """Run the filesystem check against a synthetic mountinfo file holding the text."""
        with tempfile.NamedTemporaryFile("w", delete=False) as mountinfo:
            mountinfo.write(text)
        self.addCleanup(os.unlink, mountinfo.name)
        require_supported_filesystem(self.directory_fd, mountinfo.name)

    def test_allowed_types_pass(self):
        """Each allowed type passes, also when several rows share the device."""
        for filesystem_type in sorted(safe_io.SUPPORTED_FILESYSTEMS):
            with self.subTest(type=filesystem_type):
                self.check_with(mountinfo_line(self.device, filesystem_type)
                                + mountinfo_line(self.device, filesystem_type, "/bind"))

    def test_unsupported_or_unknown_storage_is_refused(self):
        """Unsupported types, mixed types, no match and unreadable mountinfo are all refused."""
        cases = {
            "wsl2 drive": mountinfo_line(self.device, "9p"),
            "wsl1 drive": mountinfo_line(self.device, "drvfs"),
            "btrfs": mountinfo_line(self.device, "btrfs"),
            "nfs": mountinfo_line(self.device, "nfs4"),
            "fuse": mountinfo_line(self.device, "fuse.sshfs"),
            "mixed": mountinfo_line(self.device, "ext4") + mountinfo_line(self.device, "9p", "/x"),
            "no match": mountinfo_line("999:999", "ext4"),
            "empty": "",
        }
        for name, text in cases.items():
            with self.subTest(case=name), self.assertRaises(InputError) as raised:
                self.check_with(text)
            self.assertEqual(str(raised.exception), "UNSUPPORTED_FILESYSTEM")
        with self.assertRaises(InputError):
            require_supported_filesystem(self.directory_fd, os.path.join(self.directory, "none"))

    def test_real_temporary_directory_is_accepted(self):
        """The real temporary directory of the test environment passes the real check."""
        require_supported_filesystem(self.directory_fd)


@unittest.skipUnless(ON_LINUX, "descriptor-based output needs Linux")
class Publication(unittest.TestCase):
    def setUp(self):
        """Create a private output directory and an allowing synthetic mountinfo for it."""
        self.directory = tempfile.mkdtemp()
        self.addCleanup(self.remove_tree)
        device = os.stat(self.directory).st_dev
        self.mountinfo = os.path.join(tempfile.mkdtemp(), "mountinfo")
        with open(self.mountinfo, "w") as mountinfo:
            mountinfo.write(mountinfo_line(f"{os.major(device)}:{os.minor(device)}", "ext4"))
        self.report = os.path.join(self.directory, "report.txt")
        self.xml = os.path.join(self.directory, "import.xml")

    def remove_tree(self):
        """Delete everything the test created, restoring permissions first."""
        os.chmod(self.directory, 0o700)
        for name in os.listdir(self.directory):
            os.unlink(os.path.join(self.directory, name))
        os.rmdir(self.directory)
        os.unlink(self.mountinfo)
        os.rmdir(os.path.dirname(self.mountinfo))

    def publish(self, outputs):
        """Publish outputs against the synthetic mountinfo."""
        publish_outputs(outputs, self.mountinfo)

    def assert_refused(self, outputs, code):
        """Assert that publishing fails with the code and leaves the directory unchanged."""
        before = sorted(os.listdir(self.directory))
        with self.assertRaises(InputError) as raised:
            self.publish(outputs)
        self.assertEqual(str(raised.exception), code)
        self.assertEqual(sorted(os.listdir(self.directory)), before)

    def test_outputs_are_private_and_complete(self):
        """Both files are published with mode 0600 and exact content, whatever the umask."""
        previous = os.umask(0o277)
        self.addCleanup(os.umask, previous)
        self.publish([(self.report, b"report\n"), (self.xml, b"<feed/>\n")])
        self.assertEqual(sorted(os.listdir(self.directory)), ["import.xml", "report.txt"])
        for path, content in ((self.report, b"report\n"), (self.xml, b"<feed/>\n")):
            info = os.lstat(path)
            self.assertEqual((stat.S_IMODE(info.st_mode), info.st_nlink), (0o600, 1))
            with open(path, "rb") as published:
                self.assertEqual(published.read(), content)

    def test_existing_names_and_symlinks_are_never_replaced(self):
        """An existing file or a symlink at a final name stops before anything is written."""
        with open(self.xml, "wb") as existing:
            existing.write(b"keep")
        self.assert_refused([(self.report, b"r"), (self.xml, b"x")], "OUTPUT_EXISTS")
        os.unlink(self.xml)
        os.symlink(os.path.join(self.directory, "target"), self.report)
        self.assert_refused([(self.report, b"r")], "OUTPUT_EXISTS")
        self.assertFalse(os.path.exists(os.path.join(self.directory, "target")))

    def test_unsafe_directories_and_paths_are_refused(self):
        """Group- or world-writable, missing parents and invalid or duplicate paths are refused."""
        for mode in (0o720, 0o702, 0o777):
            with self.subTest(mode=oct(mode)):
                os.chmod(self.directory, mode)
                self.assert_refused([(self.report, b"r")], "UNSAFE_OUTPUT_DIRECTORY")
        os.chmod(self.directory, 0o700)
        self.assert_refused([(os.path.join(self.directory, "missing", "r.txt"), b"r")],
                            "UNSAFE_OUTPUT_DIRECTORY")
        self.assert_refused([(self.directory + "/", b"r")], "INVALID_OUTPUT_PATH")
        self.assert_refused([(self.report, b"r"), (self.directory + "/./report.txt", b"x")],
                            "INVALID_OUTPUT_PATH")

    def test_unsupported_filesystem_writes_nothing(self):
        """A refused filesystem stops before any temporary file is created."""
        with open(self.mountinfo, "w") as mountinfo:
            device = os.stat(self.directory).st_dev
            mountinfo.write(mountinfo_line(f"{os.major(device)}:{os.minor(device)}", "9p"))
        real_open = os.open
        created = []

        def recording_open(path, flags, *arguments, **options):
            """Record every attempt to create a file, then open normally."""
            if flags & os.O_CREAT:
                created.append(path)
            return real_open(path, flags, *arguments, **options)

        with mock.patch.object(safe_io.os, "open", recording_open):
            self.assert_refused([(self.report, b"r"), (self.xml, b"x")], "UNSUPPORTED_FILESYSTEM")
        self.assertEqual(created, [])

    def test_write_failures_roll_back_every_output(self):
        """A failed flush of the first or the second file leaves nothing behind."""
        real_fsync = os.fsync
        # fsync calls in order: report file, directory after the report, XML file.
        for failing_call in (1, 3):
            calls = []

            def failing_fsync(descriptor):
                """Fail the chosen fsync call and pass the others through."""
                calls.append(descriptor)
                if len(calls) == failing_call:
                    raise OSError("simulated")
                return real_fsync(descriptor)

            with self.subTest(failing_call=failing_call), \
                    mock.patch.object(safe_io.os, "fsync", failing_fsync):
                self.assert_refused([(self.report, b"r"), (self.xml, b"x")], "OUTPUT_FAILED")

    def test_partial_write_and_flush_failures_roll_back_every_output(self):
        """A write that fails part-way, or a failed flush, on either file leaves nothing behind."""
        real_fdopen = os.fdopen

        class FailingFile:
            """Wrap a real file; on the chosen step, write half the data to disk and fail."""

            def __init__(self, real_file, failing_step):
                """Keep the real file and the step ("write" or "flush") that fails."""
                self.real_file = real_file
                self.failing_step = failing_step

            def __enter__(self):
                """Enter the real file's context and return this wrapper."""
                self.real_file.__enter__()
                return self

            def __exit__(self, *exception_info):
                """Leave the real file's context, closing its descriptor."""
                return self.real_file.__exit__(*exception_info)

            def fileno(self):
                """Return the real file's descriptor."""
                return self.real_file.fileno()

            def write(self, data):
                """Write half of the data to the descriptor, then fail if writing is chosen."""
                if self.failing_step == "write":
                    os.write(self.real_file.fileno(), data[:len(data) // 2])
                    raise OSError("simulated partial write")
                return self.real_file.write(data)

            def flush(self):
                """Fail if flushing is chosen; otherwise flush the real file."""
                if self.failing_step == "flush":
                    raise OSError("simulated flush failure")
                return self.real_file.flush()

        for failing_output in (1, 2):
            for failing_step in ("write", "flush"):
                opened = []

                def failing_fdopen(descriptor, *arguments, **options):
                    """Open normally, wrapping the chosen output's file in a failing wrapper."""
                    real_file = real_fdopen(descriptor, *arguments, **options)
                    opened.append(descriptor)
                    if len(opened) == failing_output:
                        return FailingFile(real_file, failing_step)
                    return real_file

                with self.subTest(failing_output=failing_output, failing_step=failing_step), \
                        mock.patch.object(safe_io.os, "fdopen", failing_fdopen):
                    self.assert_refused([(self.report, b"report\n"), (self.xml, b"<feed/>\n")],
                                        "OUTPUT_FAILED")
                self.assertEqual(len(opened), failing_output)

    def test_failed_second_publication_removes_the_first(self):
        """If linking the XML fails, the report is removed and no temporary file remains."""
        real_link = os.link
        calls = []

        def failing_second_link(*arguments, **options):
            """Link normally the first time and fail the second time."""
            calls.append(arguments)
            if len(calls) == 2:
                raise OSError("simulated")
            return real_link(*arguments, **options)

        with mock.patch.object(safe_io.os, "link", failing_second_link):
            self.assert_refused([(self.report, b"r"), (self.xml, b"x")], "OUTPUT_FAILED")

    def test_name_created_during_publication_is_kept(self):
        """A file appearing at the final name just before linking is neither replaced nor removed."""
        real_link = os.link

        def racing_link(source, destination, **options):
            """Create the destination as another writer would, then link."""
            descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT,
                                 0o600, dir_fd=options["dst_dir_fd"])
            os.write(descriptor, b"other")
            os.close(descriptor)
            return real_link(source, destination, **options)

        with mock.patch.object(safe_io.os, "link", racing_link):
            with self.assertRaises(InputError) as raised:
                self.publish([(self.report, b"r")])
        self.assertEqual(str(raised.exception), "OUTPUT_FAILED")
        self.assertEqual(os.listdir(self.directory), ["report.txt"])
        with open(self.report, "rb") as kept:
            self.assertEqual(kept.read(), b"other")

    def test_replaced_report_is_not_removed_on_rollback(self):
        """Rollback removes the report only while the name still points at this run's file."""
        real_link = os.link
        calls = []

        def replace_then_fail(source, destination, **options):
            """Publish the report, swap it for another file, then fail the XML link."""
            calls.append(destination)
            if len(calls) == 2:
                # Keep the original inode alive so the replacement cannot reuse its number.
                os.rename(self.report, self.report + ".moved")
                with open(self.report, "wb") as replacement:
                    replacement.write(b"other")
                raise OSError("simulated")
            return real_link(source, destination, **options)

        with mock.patch.object(safe_io.os, "link", replace_then_fail):
            with self.assertRaises(InputError):
                self.publish([(self.report, b"r"), (self.xml, b"x")])
        self.assertEqual(sorted(os.listdir(self.directory)), ["report.txt", "report.txt.moved"])
        with open(self.report, "rb") as kept:
            self.assertEqual(kept.read(), b"other")

    def test_interruption_cleans_up(self):
        """An interruption while publishing still removes temporary and published files."""
        with mock.patch.object(safe_io.os, "fsync", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.publish([(self.report, b"r"), (self.xml, b"x")])
        self.assertEqual(os.listdir(self.directory), [])

    def test_directory_owned_by_another_user_is_refused(self):
        """A parent directory owned by another user is refused before anything is written."""
        if IS_ROOT:
            os.chown(self.directory, 65534, -1)
            self.addCleanup(os.chown, self.directory, 0, -1)
            self.assert_refused([(self.report, b"r")], "UNSAFE_OUTPUT_DIRECTORY")
        else:
            with self.assertRaises(InputError) as raised:
                self.publish([("/gmail-filters-test-output.txt", b"r")])
            self.assertEqual(str(raised.exception), "UNSAFE_OUTPUT_DIRECTORY")
            self.assertFalse(os.path.lexists("/gmail-filters-test-output.txt"))

    @unittest.skipIf(IS_ROOT, "root can write into a read-only directory")
    def test_unwritable_directory_fails_without_leftovers(self):
        """A directory the user cannot write to fails with OUTPUT_FAILED."""
        os.chmod(self.directory, 0o500)
        self.assert_refused([(self.report, b"r")], "OUTPUT_FAILED")


class InputReading(unittest.TestCase):
    def test_bounded_reads(self):
        """Inputs at the limit are read; larger, missing or non-regular inputs are refused."""
        with tempfile.NamedTemporaryFile(delete=False) as input_file:
            input_file.write(b"x" * 10)
        self.addCleanup(os.unlink, input_file.name)
        self.assertEqual(read_bounded(input_file.name, 10), b"x" * 10)
        for path, limit, code in ((input_file.name, 9, "INPUT_TOO_LARGE"),
                                  (input_file.name + ".missing", 10, "INPUT_UNREADABLE")):
            with self.subTest(path=path, limit=limit), self.assertRaises(InputError) as raised:
                read_bounded(path, limit)
            self.assertEqual(str(raised.exception), code)
        self.assertEqual(read_stream_bounded(io.BytesIO(b"abc"), 3), b"abc")
        with self.assertRaises(InputError):
            read_stream_bounded(io.BytesIO(b"abcd"), 3)

    @unittest.skipUnless(ON_LINUX, "special files are tested on Linux")
    def test_non_regular_inputs_are_refused_without_blocking(self):
        """Directories, devices and FIFOs are refused; a FIFO with no writer does not block."""
        directory = tempfile.mkdtemp()
        self.addCleanup(os.rmdir, directory)
        fifo = os.path.join(directory, "fifo")
        os.mkfifo(fifo)
        self.addCleanup(os.unlink, fifo)
        for path in (directory, "/dev/null", fifo):
            with self.subTest(path=path), self.assertRaises(InputError) as raised:
                read_bounded(path, 10)
            self.assertEqual(str(raised.exception), "INPUT_NOT_REGULAR_FILE")

    def test_strict_json(self):
        """Duplicate keys, non-finite numbers, deep nesting and bad encodings are refused."""
        self.assertEqual(parse_json(b'{"a": [1, 2.5, "\\"[{"]}'), {"a": [1, 2.5, '"[{']})
        for data, code in ((b'{"a": 1, "a": 2}', "DUPLICATE_JSON_KEY"),
                           (b"[NaN]", "NONFINITE_JSON_NUMBER"), (b"[1e999]", "NONFINITE_JSON_NUMBER"),
                           (b"[" * 65 + b"]" * 65, "JSON_TOO_DEEP"), (b"\xff", "INVALID_JSON"),
                           (b"{", "INVALID_JSON"), ("{}", "INVALID_JSON")):
            with self.subTest(data=data), self.assertRaises(InputError) as raised:
                parse_json(data)
            self.assertEqual(str(raised.exception), code)


if __name__ == "__main__":
    unittest.main()
