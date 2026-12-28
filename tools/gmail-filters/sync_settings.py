"""Read optional private settings for Gmail filter synchronization."""

import os
import stat
import tomllib

from safe_io import InputError, private_work_directory

SETTINGS_NAME = 'gmail-filters.toml'
SETTINGS_LIMIT = 64 * 1024
SETTINGS_KEYS = {'domain', 'client-secret', 'token-cache'}


def read_settings():
    """Read bounded TOML settings from the private working directory, if present.

    An absent entry needs no platform check. Unsafe entries and malformed values
    raise fixed codes without disclosing any settings.
    """
    try:
        # A dangling link is an existing entry and must pass the safety checks.
        os.lstat(SETTINGS_NAME)
    except FileNotFoundError:
        return {}
    except OSError:
        raise InputError('UNSAFE_SETTINGS') from None

    with private_work_directory() as directory:
        try:
            descriptor = os.open(SETTINGS_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                 dir_fd=directory)
            try:
                information = os.fstat(descriptor)
                if (not stat.S_ISREG(information.st_mode) or information.st_uid != os.geteuid()
                        or information.st_mode & 0o077):
                    raise InputError('UNSAFE_SETTINGS')
                with os.fdopen(descriptor, 'rb', closefd=False) as stream:
                    data = stream.read(SETTINGS_LIMIT + 1)
            finally:
                os.close(descriptor)
        except OSError:
            raise InputError('UNSAFE_SETTINGS') from None

    if len(data) > SETTINGS_LIMIT:
        raise InputError('INVALID_SETTINGS')
    try:
        settings = tomllib.loads(data.decode('utf-8'))
    except (ValueError, RecursionError):
        raise InputError('INVALID_SETTINGS') from None
    if settings.keys() - SETTINGS_KEYS or any(not isinstance(value, str) or not value
                                              for value in settings.values()):
        raise InputError('INVALID_SETTINGS')
    return settings
