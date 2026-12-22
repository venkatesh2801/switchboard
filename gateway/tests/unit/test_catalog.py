from pathlib import Path

import pytest

from app.catalog import catalog_for, load_catalog
from app.settings import Settings

CONFIG = Path(__file__).parents[2] / "config"


def settings(**overrides):
    return Settings(
        database_url="unused",
        redis_url="unused",
        admin_token="an-admin-token-for-tests",
        **{"models_file": CONFIG / "models.toml", "live_models_file": CONFIG / "models.live.toml"}
        | overrides,
    )


def test_an_alias_to_a_missing_provider_stops_startup(tmp_path):
    path = tmp_path / "models.toml"
    path.write_text(
        '[providers]\n[models.a]\nprovider = "typo"\nprovider_model = "x"\nmax_output_tokens = 1\n'
    )
    with pytest.raises(ValueError, match="unknown provider 'typo'"):
        load_catalog(path)


def test_fake_mode_has_no_real_provider():
    catalog = catalog_for(settings())
    assert {provider.kind for provider in catalog.providers.values()} == {"fake"}
    assert "gpt-oss-20b" not in catalog.models


@pytest.mark.parametrize(
    "address", ["https://api.groq.com/openai/v1", "http://localhost.evil.com/v1", "localhost:9000"]
)
def test_fake_mode_refuses_an_address_that_is_not_local(tmp_path, address):
    path = tmp_path / "models.toml"
    path.write_text(f'[providers.p]\nkind = "fake"\nbase_url = "{address}"\n')
    with pytest.raises(ValueError, match="PROVIDER_MODE is fake"):
        catalog_for(settings(models_file=path))


def test_live_mode_adds_groq_to_the_fake_models():
    catalog = catalog_for(settings(provider_mode="live"))
    assert catalog.models["gpt-oss-20b"].provider_model == "openai/gpt-oss-20b"
    assert "fake-ok" in catalog.models


def test_the_same_name_in_both_files_stops_startup():
    path = CONFIG / "models.toml"
    with pytest.raises(ValueError, match="repeats providers"):
        load_catalog(path, path)
