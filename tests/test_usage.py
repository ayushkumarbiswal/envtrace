import ast
from textwrap import dedent

from envtrace.usage import detect, load_registry


def needs(src):
    n, notices = detect(ast.parse(dedent(src)), "app.py")
    return {x.name: x for x in n}, notices


def test_openai_implicit_key():
    n, _ = needs("""
    from openai import OpenAI
    client = OpenAI()
    """)
    assert n["OPENAI_API_KEY"].required
    assert not n["OPENAI_BASE_URL"].required


def test_explicit_argument_suppresses_sdk_variable():
    n, _ = needs("""
    import os, openai
    client = openai.OpenAI(api_key=os.environ["MY_KEY"])
    """)
    assert "OPENAI_API_KEY" not in n


def test_azure_vs_openai_names():
    n, _ = needs("""
    from openai import AzureOpenAI
    c = AzureOpenAI(api_version="2024-10-21")
    """)
    assert {"AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT"} <= set(n)
    assert "OPENAI_API_VERSION" not in n  # passed explicitly
    assert "OPENAI_API_KEY" not in n


def test_azure_ad_token_provider_drops_key():
    n, _ = needs("""
    from openai import AzureOpenAI
    c = AzureOpenAI(azure_ad_token_provider=get_token)
    """)
    assert "AZURE_OPENAI_API_KEY" not in n


def test_aliased_imports_and_google_namespace():
    n, _ = needs("""
    from google import genai
    import boto3 as b3
    from langchain_openai import AzureChatOpenAI as Chat
    g = genai.Client()
    s3 = b3.client("s3")
    llm = Chat(azure_deployment="gpt-4o")
    """)
    assert n["GEMINI_API_KEY"].alternatives == ["GOOGLE_API_KEY"]
    assert n["AWS_DEFAULT_REGION"].required and not n["AWS_ACCESS_KEY_ID"].required
    assert {"AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "OPENAI_API_VERSION"} <= set(n)


def test_litellm_routes_by_model_prefix():
    n, notices = needs("""
    import litellm
    from litellm import completion
    a = completion(model="azure/gpt-4o", messages=[])
    b = litellm.completion("anthropic/claude-sonnet-4", messages=[])
    c = completion(model=os.environ["MODEL"], messages=[])
    """)
    assert {"AZURE_API_KEY", "AZURE_API_BASE", "AZURE_API_VERSION", "ANTHROPIC_API_KEY"} <= set(n)
    assert "OPENAI_API_KEY" not in n
    assert len(notices) == 1 and "not a literal" in notices[0].message


def test_postgres_only_without_arguments():
    n, _ = needs("""
    import psycopg
    a = psycopg.connect()
    """)
    assert "PGHOST" in n
    n, _ = needs("""
    import psycopg2
    a = psycopg2.connect(os.environ["DATABASE_URL"])
    """)
    assert "PGHOST" not in n


def test_google_cloud_clients_by_suffix():
    n, _ = needs("""
    from google.cloud import storage
    c = storage.Client()
    """)
    assert "GOOGLE_APPLICATION_CREDENTIALS" in n


def test_unrelated_calls_are_ignored():
    n, _ = needs("""
    from mylib import OpenAI
    import client
    OpenAI()
    client.Client()
    """)
    assert n == {}


def test_registry_shape():
    for integ in load_registry()["integrations"]:
        assert integ["id"] and integ["label"] and integ["module"]
        assert "vars" in integ or "model_routing" in integ
        assert (
            integ.get("names")
            or integ.get("suffix")
            or integ.get("call_prefixes")
            or integ.get("import_prefixes")
        )


def test_new_trigger_kinds():
    n, _ = needs("""
    import openai
    import chainlit as cl
    from crewai import Agent
    from langchain.chat_models import ChatOpenAI, init_chat_model
    from crewai_tools import SerperDevTool
    r = openai.chat.completions.create(model="gpt-4o", messages=[])
    @cl.password_auth_callback
    def auth(u, p): ...
    a = Agent(role="x", goal="y", backstory="z")
    b = Agent(role="x", goal="y", backstory="z", llm=my_llm)
    m = init_chat_model("claude-sonnet-4", model_provider="anthropic")
    t = SerperDevTool()
    """)
    assert {"OPENAI_API_KEY", "CHAINLIT_AUTH_SECRET", "ANTHROPIC_API_KEY", "SERPER_API_KEY"} <= set(
        n
    )
    assert not n["LANGSMITH_API_KEY"].required  # switched on by importing langchain
