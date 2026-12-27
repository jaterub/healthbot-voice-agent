"""Loads the invented data. Safe to repeat: each start only adds what is missing."""
from pathlib import Path

import psycopg

from healthbot.settings import Settings


def load(settings: Settings) -> None:
    if settings.environment != "local":
        raise RuntimeError("Demo data is only for the local environment")
    sql = Path(__file__).with_name("demo_data.sql").read_text(encoding="utf-8")
    with psycopg.connect(**settings.connection_kwargs) as connection:
        connection.execute(sql)


if __name__ == "__main__":
    load(Settings())
