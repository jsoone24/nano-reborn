# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Small helpers of the image assembler."""
import hashlib
import sys
from pathlib import Path

TREE = Path(__file__).resolve().parents[2]
for _d in ('scripts/public_edition', 'scripts'):     # tools of this repository that are used as modules
    if str(TREE / _d) not in sys.path:
        sys.path.insert(0, str(TREE / _d))


class BuildError(RuntimeError):
    """A reason to stop that the user can act on."""


def sha256(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()
