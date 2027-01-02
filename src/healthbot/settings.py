import os
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HEALTHBOT_")

    # Safe default: forgetting to configure a deployment must not open demo access.
    environment: Literal["local", "production"] = "production"
    demo_access: bool = False

    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "healthbot"
    db_user: str = "healthbot"
    db_password: SecretStr

    # Empty: simulated model, without key or cost. Otherwise a LangChain name such as
    # "anthropic:claude-haiku-5-5", whose key is read from ANTHROPIC_API_KEY.
    model: str = ""

    # What is said in a conversation, kept after the patient agrees. Synthetic data only.
    keep_text: bool = False

    # Callbacks and emergency marks, kept outside the database on purpose.
    outbox_path: Path = Path("outbox.sqlite3")

    @model_validator(mode="after")
    def demo_options_only_in_local(self):
        in_cloud = "CONTAINER_APP_NAME" in os.environ  # set by Azure Container Apps
        if self.demo_access and (self.environment != "local" or in_cloud):
            raise ValueError("Demo access is only allowed in the local environment")
        if self.keep_text and (self.environment != "local" or in_cloud):
            raise ValueError("Keeping the text is only allowed in the local environment")
        return self

    @property
    def sqlalchemy_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.db_user,
            password=self.db_password.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )

    @property
    def connection_kwargs(self) -> dict:
        return {
            "host": self.db_host,
            "port": self.db_port,
            "dbname": self.db_name,
            "user": self.db_user,
            "password": self.db_password.get_secret_value(),
            "connect_timeout": 2,
        }
