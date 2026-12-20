"""A SIDECAR_SUFFIX that names the sourced lane must be refused where it is saved.

mux.py refuses any destination ending in generate_config.SOURCED_SUFFIXES, so an operator
who saves `.dub.en` gets zero deliveries and only finds out at the first publish. The
registry's pattern allowed it; the Settings help even recommended it.
"""

import pytest

from dubtitlerr.pipeline import generate_config as gc
from dubtitlerr.settings import settings_api
from dubtitlerr.settings import settings_registry as reg


def test_a_suffix_that_names_the_sourced_lane_is_refused():
    with pytest.raises(reg.Invalid):
        reg.validate("SIDECAR_SUFFIX", ".dub.en")


def test_a_suffix_ending_in_the_sourced_lane_is_refused():
    # dest.endswith(SOURCED_SUFFIXES) catches any suffix ending in .dub.en, not just the exact one.
    with pytest.raises(reg.Invalid):
        reg.validate("SIDECAR_SUFFIX", ".my.dub.en")


def test_the_api_save_reports_the_same_refusal():
    plan, errors = settings_api._validate_values({"SIDECAR_SUFFIX": ".dub.en"})
    assert "SIDECAR_SUFFIX" not in plan
    assert "SIDECAR_SUFFIX" in errors


@pytest.mark.parametrize("value", [".eng.dubtitles", ".custom", "", ".dub.enough"])
def test_normal_suffixes_still_validate(value):
    assert reg.validate("SIDECAR_SUFFIX", value) == value


def test_reserved_value_stays_in_step_with_the_delivery_contract():
    assert set(gc.SOURCED_SUFFIXES) == {
        reg.RESERVED_SIDECAR_SUFFIX + ".ass",
        reg.RESERVED_SIDECAR_SUFFIX + ".srt",
    }


def test_the_settings_help_no_longer_recommends_a_refused_suffix():
    entry = reg.REGISTRY["SIDECAR_SUFFIX"]
    assert ".dub.en" not in entry["pattern_help"]
    assert 'e.g. ".dub.en"' not in entry["help"]
    assert ".eng.dubtitles" in entry["help"]
