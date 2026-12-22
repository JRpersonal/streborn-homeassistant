"""Shared fixtures: Home Assistant's test harness with this custom integration."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load custom_components/streborn."""
    yield


@pytest.fixture(autouse=True)
def no_retry_pause():
    """The retry pause of the discovery probe is real time; tests skip it."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("custom_components.streborn.config_flow.PROBE_RETRY_DELAY", 0)
        yield
