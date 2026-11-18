import pytest

from tests.factories import (
    AdminFactory,
    DirectorFactory,
    ManagerFactory,
    UnverifiedUserFactory,
    UserFactory,
)


@pytest.fixture
def password():
    from tests.factories import DEFAULT_PASSWORD

    return DEFAULT_PASSWORD


@pytest.fixture
def employee(db):
    return UserFactory()


@pytest.fixture
def manager(db):
    return ManagerFactory()


@pytest.fixture
def director(db):
    return DirectorFactory()


@pytest.fixture
def administrator(db):
    return AdminFactory()


@pytest.fixture
def unverified_user(db):
    return UnverifiedUserFactory()


@pytest.fixture
def mailbox():
    """django.core.mail.outbox, emptied first.

    The test settings use the locmem backend; dev prints to the terminal instead.
    """
    from django.core import mail

    mail.outbox = []
    return mail.outbox


def extract_link(message, marker):
    """Pull the first URL containing `marker` out of an email body.

    Tests follow the same link a human would copy from the terminal, rather than
    minting a token internally — that way the URL, the view, and the template
    are all exercised.
    """
    for line in message.body.splitlines():
        line = line.strip()
        if marker in line and line.startswith("http"):
            return line
    raise AssertionError(f"No link containing {marker!r} in:\n{message.body}")
