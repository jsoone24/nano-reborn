"""File names that begin with a former folder of the repository, mapped to this checkout.

Reports and lock files can hold such names. Only a name with exactly this
prefix is mapped, and only when a program opens it: the files that hold the
names, and their checksums, stay as they are.
"""
import os
from pathlib import Path as NativePath

LEGACY_ROOT = "/srv/nano-reborn/legacy-tree"
_PROJECT_ROOT = NativePath(__file__).resolve().parents[1]


def relocated(value, *, root=None):
    """Map a file name below the former folder; return any other argument unchanged."""
    try:
        text = os.fspath(value)
    except TypeError:
        return value  # Let pathlib reject unsupported arguments normally.
    if not isinstance(text, str):
        return value
    if text == LEGACY_ROOT or text.startswith(LEGACY_ROOT + "/"):
        target = _PROJECT_ROOT if root is None else NativePath(root)
        return str(target) + text[len(LEGACY_ROOT):]
    return value


class ProjectPath(type(NativePath())):
    """A pathlib.Path that maps file names below the former folder.

    The mapping applies when a path is made and when paths are joined: Python
    3.12 calls this initializer in both cases (with_segments).
    """
    def __init__(self, *args):
        super().__init__(*(relocated(arg) for arg in args))
