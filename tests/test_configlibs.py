from textwrap import dedent

from envtrace import scan_source


def reads(src):
    return {r.name: r for r in scan_source(dedent(src))}


def test_pydantic_settings_prefix_aliases_defaults():
    r = reads("""
    from pydantic import Field, SecretStr, AliasChoices
    from pydantic_settings import BaseSettings, SettingsConfigDict

    class Settings(BaseSettings):
        model_config = SettingsConfigDict(env_prefix="APP_", env_file=".env")
        database_url: str
        debug: bool = False
        port: int = 8000
        openai_api_key: SecretStr = Field(..., validation_alias="OPENAI_API_KEY")
        region: str | None = None
        token: str = Field(validation_alias=AliasChoices("SVC_TOKEN", "LEGACY_TOKEN"))

    class Child(Settings):
        extra: str
    """)
    assert r["APP_DATABASE_URL"].required
    assert not r["APP_DEBUG"].required and r["APP_DEBUG"].cast == "bool"
    assert r["APP_PORT"].cast == "int"
    assert r["OPENAI_API_KEY"].required
    assert not r["APP_REGION"].required
    assert {"SVC_TOKEN", "LEGACY_TOKEN"} <= set(r)
    assert "APP_EXTRA" in r  # subclass of a settings class
    assert "MODEL_CONFIG" not in r and "APP_MODEL_CONFIG" not in r


def test_pydantic_v1_config_prefix():
    r = reads("""
    from pydantic import BaseSettings
    class S(BaseSettings):
        api_key: str
        class Config:
            env_prefix = "SVC_"
    """)
    assert "SVC_API_KEY" in r


def test_django_environ():
    r = reads("""
    import environ
    env = environ.Env(DEBUG=(bool, False), ALLOWED_HOSTS=(list,))
    SECRET_KEY = env("SECRET_KEY")
    DATABASES = {"default": env.db()}
    REDIS = env.str("REDIS_URL", default="redis://localhost")
    WORKERS = env.int("WORKERS", 4)
    """)
    assert r["SECRET_KEY"].required
    assert r["DATABASE_URL"].required
    assert not r["DEBUG"].required and r["DEBUG"].cast == "bool"
    assert r["ALLOWED_HOSTS"].required
    assert not r["REDIS_URL"].required
    assert r["WORKERS"].cast == "int" and not r["WORKERS"].required


def test_environs():
    r = reads("""
    from environs import Env
    env = Env()
    env.read_env()
    STRIPE_SECRET_KEY = env.str("STRIPE_SECRET_KEY")
    TIMEOUT = env.float("TIMEOUT", 5.0)
    """)
    assert r["STRIPE_SECRET_KEY"].required
    assert r["TIMEOUT"].cast == "float" and not r["TIMEOUT"].required


def test_python_decouple():
    r = reads("""
    from decouple import config, Csv
    SECRET_KEY = config("SECRET_KEY")
    DEBUG = config("DEBUG", default=False, cast=bool)
    HOSTS = config("ALLOWED_HOSTS", cast=Csv())
    """)
    assert r["SECRET_KEY"].required
    assert not r["DEBUG"].required and r["DEBUG"].cast == "bool"
    assert r["ALLOWED_HOSTS"].required
