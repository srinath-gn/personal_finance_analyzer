"""
Stop the Mac build when a part of the app needs a newer macOS than promised.

    python packaging/check_macos_version.py "dist/Finance Analyzer.app" 11.0
"""
import struct
import sys
from pathlib import Path

from macholib.mach_o import LC_VERSION_MIN_MACOSX
from macholib.MachO import MachO


def required_version(header):
    """The oldest macOS (major, minor) one binary says it runs on."""
    for load, command, _ in header.commands:
        if load.cmd == LC_VERSION_MIN_MACOSX:
            packed = int(command.version)
        elif hasattr(command, "minos"):
            packed = int(command.minos)
        else:
            continue
        return packed >> 16, packed >> 8 & 0xFF
    return 0, 0


def main(app, limit):
    allowed = tuple(int(part) for part in limit.split("."))
    checked, too_new = 0, []
    for path in sorted(Path(app).rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            headers = MachO(str(path)).headers
        except (ValueError, OSError, struct.error):
            continue  # not a program or library
        checked += 1
        for header in headers:
            if required_version(header) > allowed:
                too_new.append("{}: macOS {}.{}".format(path, *required_version(header)))
    print("\n".join(too_new) or f"All {checked} parts run on macOS {limit} or later.")
    return 1 if too_new or not checked else 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
