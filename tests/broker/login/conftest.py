from collections.abc import Iterator

import pytest
from tests.broker.login.standins import Broker, Browser


@pytest.fixture
def broker() -> Broker:
    return Broker()


@pytest.fixture
def browser(broker: Broker) -> Iterator[Browser]:
    with broker.browser() as browser:
        yield browser
