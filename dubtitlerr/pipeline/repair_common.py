"""Process plumbing shared by the repair modules: the logger and env-int reader.

Both are one-liners, but every other repair module needs them, so they live below all of them
to keep the import graph acyclic (``repair`` -> ``repair_*`` -> ``repair_common``).
"""


def log(*a):
    print(*a, flush=True)
