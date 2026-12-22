#!/usr/bin/env python3
"""Hand the appdata a person edits (the show order and the glossaries) to MEDIA_UID:MEDIA_GID, once per container start.

The container runs as root, so every file it made in the config folder was root's, and nobody could edit the show order over
a network share. New writes get the right owner as they happen (atomic_file); this covers files from older versions and the
few that are not written that way. Which files, and why the rest stays root's: atomic_file.appdata_roots.

Stdlib only, like the module it uses. Always exits 0: a refused chown must not stop the container."""

import os
import sys

from dubtitlerr.core import atomic_file


def adopt_all(environ=None):
    order, glossaries = atomic_file.appdata_roots(environ)
    if os.path.lexists(order):
        atomic_file.adopt(order, environ)
    if glossaries and os.path.isdir(glossaries):
        for folder, _, files in os.walk(glossaries):
            atomic_file.adopt(folder, environ)
            for name in files:
                atomic_file.adopt(os.path.join(folder, name), environ)


if __name__ == "__main__":
    adopt_all()
    sys.exit(0)
