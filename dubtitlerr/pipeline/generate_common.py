"""Small shared plumbing for the generate stages.

``log`` is a print with a flush, because a stage that buffers its progress is a stage you
cannot watch. It lives here rather than in ``generate`` so the stage's submodules can log
without importing their own caller.
"""


def log(*a):
    print(*a, flush=True)
