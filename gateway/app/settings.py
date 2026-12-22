from pathlib import Path

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    models_file: Path = Path("config/models.toml")
