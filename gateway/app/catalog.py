"""Reads models.toml: which provider and model each alias points to."""

import tomllib
from pathlib import Path

from pydantic import BaseModel, model_validator


class ProviderConfig(BaseModel):
    base_url: str


class ModelAlias(BaseModel):
    provider: str
    provider_model: str


class Catalog(BaseModel):
    providers: dict[str, ProviderConfig]
    models: dict[str, ModelAlias]

    @model_validator(mode="after")
    def every_alias_has_a_provider(self) -> "Catalog":
        for name, alias in self.models.items():
            if alias.provider not in self.providers:
                raise ValueError(f"model {name!r} uses unknown provider {alias.provider!r}")
        return self


def load_catalog(path: Path) -> Catalog:
    return Catalog.model_validate(tomllib.loads(path.read_text()))
