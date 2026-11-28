from rootcause.core.config import Settings


def test_asyncpg_url_rewritten():
    s = Settings(database_url="postgresql://user:pass@localhost/db")
    assert s.database_url.startswith("postgresql+asyncpg://")


def test_asyncpg_url_unchanged_if_already_correct():
    url = "postgresql+asyncpg://user:pass@localhost/db"
    s = Settings(database_url=url)
    assert s.database_url == url


def test_defaults():
    s = Settings(_env_file=None)
    assert s.app_env == "development"
    assert s.is_local_dev
    assert s.cors_origin_list == ["http://localhost:3000", "http://127.0.0.1:3000"]
    assert s.api_secret_key == ""
    assert s.qdrant_collection == "rootcause_runbooks"


def test_cors_origin_list_trims_spaces_and_trailing_slashes():
    s = Settings(_env_file=None, cors_origins=" https://a.example/ , https://b.example ,")
    assert s.cors_origin_list == ["https://a.example", "https://b.example"]


def test_only_development_counts_as_local_dev():
    assert Settings(_env_file=None, app_env="Development").is_local_dev
    for env in ["production", "staging", "dev-but-public", ""]:
        assert not Settings(_env_file=None, app_env=env).is_local_dev
