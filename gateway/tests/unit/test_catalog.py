import pytest

from app.catalog import load_catalog


def test_an_alias_to_a_missing_provider_stops_startup(tmp_path):
    path = tmp_path / "models.toml"
    path.write_text('[providers]\n[models.a]\nprovider = "typo"\nprovider_model = "x"\n')
    with pytest.raises(ValueError, match="unknown provider 'typo'"):
        load_catalog(path)
