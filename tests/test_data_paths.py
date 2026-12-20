"""The repo's data/ files are found from the code, whatever the working directory."""

import os

from dubtitlerr.core import common
from dubtitlerr.glossary import mine_glossary
from dubtitlerr.pipeline import hallucination

LOADERS = (
    (common.load_extras, common._EXTRAS_PATH),
    (mine_glossary._load_common, mine_glossary._COMMON_PATH),
    (hallucination._load_blocklist, hallucination._BLOCKLIST_PATH),
)


def test_every_loader_defaults_to_an_absolute_path_of_a_real_file():
    """A relative default resolved against the working directory, so a run from anywhere but
    the repo root silently used the inline copy and ignored edits to the data file."""
    for loader, path in LOADERS:
        assert loader.__defaults__[0] == path
        assert os.path.isabs(path) and os.path.isfile(path), path
