"""Reads the model files: which provider and model each alias points to."""

import tomllib
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator

from app.settings import ProviderMode, Settings

LOCAL_HOSTS = {"fake-provider", "localhost", "127.0.0.1", "::1"}


class ProviderConfig(BaseModel):
    kind: Literal["fake", "groq"]  # which adapter talks to it
    base_url: str


class ModelAlias(BaseModel):
    provider: str
    provider_model: str
    max_output_tokens: int = Field(gt=0)  # the most this model can write in one reply


class Catalog(BaseModel):
    providers: dict[str, ProviderConfig]
    models: dict[str, ModelAlias]

    @model_validator(mode="after")
    def every_alias_has_a_provider(self) -> "Catalog":
        for name, alias in self.models.items():
            if alias.provider not in self.providers:
                raise ValueError(f"model {name!r} uses unknown provider {alias.provider!r}")
        return self

    def require_local_addresses(self) -> None:
        for name, provider in self.providers.items():
            if urlsplit(provider.base_url).hostname not in LOCAL_HOSTS:
                raise ValueError(
                    f"PROVIDER_MODE is fake, but provider {name!r} points at {provider.base_url}"
                )


def load_catalog(*paths: Path) -> Catalog:
    """Read one or more files into one catalog. The same name in two files is an error."""
    merged: dict[str, dict] = {"providers": {}, "models": {}}
    for path in paths:
        content = tomllib.loads(path.read_text(encoding="utf-8"))
        for section, entries in merged.items():
            new = content.get(section, {})
            if repeated := entries.keys() & new.keys():
                raise ValueError(f"{path} repeats {section}: {', '.join(sorted(repeated))}")
            entries.update(new)
    return Catalog.model_validate(merged)


def catalog_for(settings: Settings) -> Catalog:
    if settings.provider_mode is ProviderMode.LIVE:
        return load_catalog(settings.models_file, settings.live_models_file)
    catalog = load_catalog(settings.models_file)
    catalog.require_local_addresses()
    return catalog
