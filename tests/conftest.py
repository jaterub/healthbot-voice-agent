from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from healthbot.data import demo
from healthbot.main import create_app
from healthbot.settings import Settings


@contextmanager
def new_database():
    """Tests never touch the demo data: each one works in a database of its own."""
    name = f"test_{uuid4().hex}"
    admin_kwargs = Settings().connection_kwargs
    with pytest.MonkeyPatch.context() as patch:
        with psycopg.connect(**admin_kwargs, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{name}"')
            patch.setenv("HEALTHBOT_DB_NAME", name)
            try:
                yield make_conninfo(**Settings().connection_kwargs)
            finally:
                admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def migrate():
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture
def empty_database():
    with new_database() as url:
        yield url


@pytest.fixture
def database(empty_database):
    migrate()
    return empty_database


@pytest.fixture
def demo_database(database):
    demo.load(Settings(environment="local"))
    return database


@pytest.fixture(scope="module")
def shared_demo_database():
    """One database for a whole file. Only for tests that do not depend on each other."""
    with new_database() as url:
        migrate()
        demo.load(Settings(environment="local"))
        yield url


@pytest.fixture
def local_settings(demo_database, tmp_path):
    return Settings(
        environment="local", demo_access=True, outbox_path=tmp_path / "outbox.sqlite3"
    )


@pytest.fixture
def client(local_settings):
    with TestClient(create_app(local_settings), base_url="http://localhost") as client:
        yield client
