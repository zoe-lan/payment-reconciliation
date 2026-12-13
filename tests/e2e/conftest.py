"""Browser-test settings. CHROMIUM_EXECUTABLE points Playwright at a browser that is already installed
(for machines without network access); CI installs its own browser and does not set it."""

from __future__ import annotations

import os

import pytest


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    path = os.environ.get("CHROMIUM_EXECUTABLE")
    return {**browser_type_launch_args, "executable_path": path} if path else browser_type_launch_args
