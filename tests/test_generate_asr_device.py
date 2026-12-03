"""[S-13] ASR_DEVICE is a first-wave setting, so generate.py must actually read it. Parsed, never imported: generate.py loads
faster_whisper at module level."""

import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TREE = ast.parse(open(os.path.join(ROOT, "dubtitlerr", "pipeline", "generate.py"), encoding="utf-8").read())
# The settings live in generate_config.py since 2026-12-01; generate.py still uses them, so a
# constant may be assigned in either file -- walk both rather than pinning the test to a path.
CONFIG = ast.parse(open(os.path.join(ROOT, "dubtitlerr", "pipeline", "generate_config.py"), encoding="utf-8").read())


def test_generate_reads_asr_device_from_the_environment_with_a_cuda_default():
    for tree in (CONFIG, TREE):
        node = next(
            (
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "ASR_DEVICE" for t in n.targets)
            ),
            None,
        )
        if node is None:
            continue
        call = node.value
        assert isinstance(call, ast.Call) and [a.value for a in call.args if isinstance(a, ast.Constant)] == [
            "ASR_DEVICE",
            "cuda",
        ]
        return
    raise AssertionError("neither generate.py nor generate_config.py assigns ASR_DEVICE from the environment")


def test_the_whisper_model_is_loaded_on_that_device_not_a_literal():
    devices = []
    for node in ast.walk(TREE):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "WhisperModel":
            devices += [kw.value for kw in node.keywords if kw.arg == "device"]

    # ASR_DEVICE is read through generate_config as `gc.ASR_DEVICE`; what must not appear is a
    # device literal, because a hard-coded "cuda" cannot be overridden by the environment.
    def _is_asr_device(d):
        if isinstance(d, ast.Name):
            return d.id == "ASR_DEVICE"
        if isinstance(d, ast.Attribute):
            return d.attr == "ASR_DEVICE" and getattr(d.value, "id", "") == "gc"
        return False

    assert devices and all(_is_asr_device(d) for d in devices), [ast.unparse(d) for d in devices]
