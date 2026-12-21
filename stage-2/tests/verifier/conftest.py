import os

import pytest

from v_client import Api, Container


@pytest.fixture(scope="session")
def image():
    name = os.environ.get("IMAGE")
    if not name:
        pytest.skip("needs IMAGE to start containers")
    return name


@pytest.fixture(scope="session")
def api():
    if os.environ.get("BASE_URL"):
        yield Api(os.environ["BASE_URL"])
        return
    assert os.environ.get("IMAGE"), "set IMAGE or BASE_URL"
    box = Container(os.environ["IMAGE"])
    yield box.api
    box.remove()


@pytest.fixture
def box(image):
    made = Container(image)
    yield made
    made.remove()
