"""End-to-end tests on small projects shaped like common real setups."""

from textwrap import dedent

import pytest

from envtrace.cli import main
from envtrace.project import analyze, keys_in_env_file

PROJECTS = {
    "fastapi_pydantic": {
        "app/config.py": """
            from pydantic_settings import BaseSettings
            class Settings(BaseSettings):
                database_url: str
                jwt_secret: str
                debug: bool = False
        """,
        "app/main.py": """
            from fastapi import FastAPI
            from openai import AsyncOpenAI
            app = FastAPI()
            client = AsyncOpenAI()
        """,
    },
    "django_environ": {
        "manage.py": """
            import os
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "site.settings")
        """,
        "site/settings.py": """
            import environ
            env = environ.Env(DEBUG=(bool, False))
            SECRET_KEY = env("SECRET_KEY")
            DATABASES = {"default": env.db()}
            EMAIL_HOST_PASSWORD = env.str("EMAIL_HOST_PASSWORD", default="")
        """,
    },
    "flask_decouple_stripe": {
        "app.py": """
            import stripe
            from decouple import config
            from flask import Flask
            stripe.api_key = config("STRIPE_SECRET_KEY")
            WEBHOOK = config("STRIPE_WEBHOOK_SECRET")
            app = Flask(__name__)
        """,
    },
    "langchain_rag_azure": {
        "rag.py": """
            import os
            from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings
            from pinecone import Pinecone
            llm = AzureChatOpenAI(azure_deployment=os.environ["CHAT_DEPLOYMENT"])
            emb = AzureOpenAIEmbeddings(azure_deployment="text-embedding-3-small")
            pc = Pinecone()
        """,
    },
    "litellm_gateway": {
        "gateway.py": """
            from litellm import completion
            def ask(q):
                return completion(model="azure/gpt-4o", messages=[{"role": "user", "content": q}])
        """,
    },
}

EXPECTED_REQUIRED = {
    "fastapi_pydantic": {"DATABASE_URL", "JWT_SECRET", "OPENAI_API_KEY"},
    "django_environ": {"SECRET_KEY", "DATABASE_URL"},
    "flask_decouple_stripe": {"STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET"},
    "langchain_rag_azure": {
        "CHAT_DEPLOYMENT",
        "AZURE_OPENAI_API_KEY",
        "AZURE_OPENAI_ENDPOINT",
        "OPENAI_API_VERSION",
        "PINECONE_API_KEY",
    },
    "litellm_gateway": {"AZURE_API_KEY", "AZURE_API_BASE", "AZURE_API_VERSION"},
}


def make(tmp_path, name):
    for rel, src in PROJECTS[name].items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(dedent(src))
    return tmp_path


@pytest.mark.parametrize("name", sorted(PROJECTS))
def test_required_variables_for_common_setups(tmp_path, name):
    report = analyze(make(tmp_path, name))
    assert {v.name for v in report.required()} == EXPECTED_REQUIRED[name]
    assert "DJANGO_SETTINGS_MODULE" not in report.variables


def test_write_creates_then_only_appends(tmp_path, capsys):
    root = make(tmp_path, "fastapi_pydantic")
    out = tmp_path / ".env.example"
    assert main(["write", str(root), "-o", str(out)]) == 0
    first = out.read_text()
    assert "DATABASE_URL=\n" in first and "# DEBUG=" in first
    # A developer edits the file, then the code gains a new variable.
    out.write_text(first + "\n# my own note\nLEGACY_FLAG=\n")
    (root / "app" / "extra.py").write_text('import os\nX = os.environ["NEW_VAR"]\n')
    assert main(["write", str(root), "-o", str(out)]) == 0
    second = out.read_text()
    assert second.startswith(first)  # nothing rewritten or removed
    assert "# my own note" in second and "NEW_VAR=" in second
    assert second.count("DATABASE_URL=") == 1
    assert "LEGACY_FLAG" in capsys.readouterr().out  # reported, not deleted


def test_check_exit_codes(tmp_path):
    root = make(tmp_path, "langchain_rag_azure")
    target = tmp_path / ".env.example"
    assert main(["check", str(root), "--against", str(target)]) == 2  # file missing
    main(["write", str(root), "-o", str(target)])
    assert main(["check", str(root), "--against", str(target)]) == 0
    target.write_text("AZURE_OPENAI_API_KEY=\n")
    assert main(["check", str(root), "--against", str(target)]) == 1


def test_check_accepts_documented_alternatives(tmp_path):
    (tmp_path / "g.py").write_text("from google import genai\nc = genai.Client()\n")
    target = tmp_path / ".env.example"
    target.write_text("GOOGLE_API_KEY=\n")
    assert main(["check", str(tmp_path), "--against", str(target)]) == 0


def test_secret_values_never_appear_in_output(tmp_path, capsys):
    root = make(tmp_path, "fastapi_pydantic")
    secret = "sk-proj-THIS-MUST-NEVER-BE-PRINTED-123456"
    env = tmp_path / ".env"
    env.write_text(f"OPENAI_API_KEY={secret}\nDATABASE_URL=postgres://u:{secret}@h/db\n")
    example = tmp_path / ".env.example"
    for argv in (
        ["scan", str(root)],
        ["scan", str(root), "--json"],
        ["write", str(root), "-o", str(example)],
        ["check", str(root), "--against", str(env)],
        ["check", str(root), "--against", str(env), "--json"],
    ):
        main(argv)
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err
    assert secret not in example.read_text()
    assert keys_in_env_file(env) == {"OPENAI_API_KEY", "DATABASE_URL"}


def test_config_file_placeholders(tmp_path):
    (tmp_path / "docker-compose.yml").write_text(
        dedent("""
        services:
          db:
            environment:
              POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
              POSTGRES_PORT: ${POSTGRES_PORT:-5432}
          app:
            image: app:${APP_TAG-latest}
        # ${COMMENTED_OUT}
    """)
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.yaml").write_text(
        "api_key: ${OPENAI_API_KEY}\nmodel: ${MODEL_NAME:gpt-4o}\n"
    )
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "ci.yml").write_text("token: ${{ secrets.GH }}\nx: ${GH_ONLY}\n")
    v = analyze(tmp_path).variables
    assert v["POSTGRES_PASSWORD"].required and v["OPENAI_API_KEY"].required
    assert not v["POSTGRES_PORT"].required and not v["APP_TAG"].required
    assert not v["MODEL_NAME"].required
    assert "COMMENTED_OUT" not in v and "GH_ONLY" not in v


def test_conditional_variables_only_fail_strict_check(tmp_path):
    (tmp_path / "app.py").write_text(
        dedent("""
        import os
        from openai import OpenAI
        DB = os.environ["DATABASE_URL"]
        client = OpenAI()
        def key_for(provider):
            if provider == "cohere":
                return os.environ["COHERE_API_KEY"]
            return None
    """)
    )
    target = tmp_path / ".env.example"
    target.write_text("DATABASE_URL=\nOPENAI_API_KEY=\n")
    report = analyze(tmp_path)
    assert {v.name for v in report.required()} == {"DATABASE_URL", "OPENAI_API_KEY"}
    assert "COHERE_API_KEY" in {v.name for v in report.required(strict=True)}
    assert main(["check", str(tmp_path), "--against", str(target)]) == 0
    assert main(["check", str(tmp_path), "--against", str(target), "--strict"]) == 1
