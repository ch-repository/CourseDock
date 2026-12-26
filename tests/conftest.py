from __future__ import annotations

import pytest

from tests.util import build_config, make_app, make_sample_video
from app import create_app


@pytest.fixture
def tmp_app(tmp_path):
    return make_app(tmp_path)


@pytest.fixture
def sample_video(tmp_path_factory):
    return make_sample_video(tmp_path_factory.mktemp("video") / "sample.mp4")
