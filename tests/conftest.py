from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from healthbot.main import create_app
from healthbot.settings import Settings


@pytest.fixture
def empty_database(monkeypatch):
    """A new database for each test, so tests never touch the demo data."""
    name = f"test_{uuid4().hex}"
    with psycopg.connect(**Settings().connection_kwargs, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        monkeypatch.setenv("HEALTHBOT_DB_NAME", name)
        yield name
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
def database(empty_database):
    command.upgrade(Config("alembic.ini"), "head")
    return empty_database


@pytest.fixture
def local_settings(database):
    return Settings(environment="local", demo_access=True)


@pytest.fixture
def client(local_settings):
    with TestClient(create_app(local_settings), base_url="http://localhost") as client:
        yield client
