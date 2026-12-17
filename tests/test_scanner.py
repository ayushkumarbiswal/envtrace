from textwrap import dedent

from envtrace import scan_source


def names(src, **kw):
    return {(r.name, r.how, r.has_default) for r in scan_source(dedent(src), **kw)}


def test_basic_forms():
    src = """
    import os
    a = os.getenv("A")
    b = os.getenv("B", "x")
    c = os.environ["C"]
    d = os.environ.get("D")
    e = os.environ.get("E", "1")
    os.environ.setdefault("F", "v")
    if "G" in os.environ: pass
    """
    assert names(src) == {
        ("A", "getenv", False),
        ("B", "getenv", True),
        ("C", "environ[]", False),
        ("D", "environ.get", False),
        ("E", "environ.get", True),
        ("F", "setdefault", True),
        ("G", "in", True),
    }


def test_aliases_and_constants():
    src = """
    from os import environ as E, getenv as g
    KEY = "OPENAI_API_KEY"
    class Client:
        ENDPOINT = "AZURE_OPENAI_ENDPOINT"
        def __init__(self):
            self.k = E.get(KEY)
            self.e = g(self.ENDPOINT)
    """
    reads = scan_source(dedent(src))
    assert {r.name for r in reads} == {"OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT"}
    assert all(r.scope == "Client.__init__" for r in reads)


def test_writes_are_not_reads():
    src = """
    import os
    os.environ["X"] = "1"
    """
    assert names(src) == set()


def test_patterns_casts_and_helpers():
    src = """
    import os
    def f(prefix):
        port = int(os.getenv("PORT", "8000"))
        dbg = os.getenv("DEBUG", "").lower() == "true"
        key = os.getenv(f"{prefix}_API_KEY")
        k2 = secret_from_env("AZURE_OPENAI_API_KEY", default=None)
        k3 = get_secret("AZURE_API_KEY")
    """
    reads = {r.name: r for r in scan_source(dedent(src))}
    assert reads["PORT"].cast == "int"
    assert reads["DEBUG"].cast == "bool"
    assert reads["*_API_KEY"].is_pattern
    assert reads["AZURE_OPENAI_API_KEY"].how == "helper"
    assert reads["AZURE_API_KEY"].how == "helper"


def test_prefilter_skips_unrelated_files():
    assert scan_source("x = 1\nprint('hello')\n") == []


def test_dynamic_reads_trigger_candidates():
    src = """
    import os
    class EnvProvider:
        ACCESS_KEY = "AWS_ACCESS_KEY_ID"
        def load(self, mapping):
            return os.environ.get(mapping["access_key"])
    """
    reads = scan_source(dedent(src))
    assert ("AWS_ACCESS_KEY_ID", "candidate") in {(r.name, r.how) for r in reads}
    assert not any(r.required for r in reads if r.how == "candidate")


def test_os_reached_through_another_module():
    src = """
    from . import _client as _sdk_client
    def key():
        return _sdk_client.os.environ.get("OPENAI_API_KEY")
    def flag(_sdk):
        return _sdk._os.environ.get("OPENAI_BASE_URL") is not None
    """
    assert {r.name for r in scan_source(dedent(src))} == {"OPENAI_API_KEY", "OPENAI_BASE_URL"}


def test_helper_with_list_of_names():
    src = """
    key = secret_from_env(["AZURE_OPENAI_API_KEY", "OPENAI_API_KEY"], default=None)
    """
    assert {r.name for r in scan_source(dedent(src))} == {"AZURE_OPENAI_API_KEY", "OPENAI_API_KEY"}


def test_environ_assigned_to_a_variable():
    src = """
    import os
    class ClientBase:
        def __init__(self, username=None, environment=None):
            environment = environment or os.environ
            self.username = username or environment.get("TWILIO_ACCOUNT_SID")
            self._env = os.environ
            self.token = self._env.get("TWILIO_AUTH_TOKEN")
    """
    assert {r.name for r in scan_source(dedent(src))} >= {"TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN"}


def test_constants_from_other_modules():
    src = """
    import os
    from . import environment_vars
    def default():
        return os.environ.get(environment_vars.CREDENTIALS, "")
    """
    extra = {"CREDENTIALS": "GOOGLE_APPLICATION_CREDENTIALS"}
    names = {r.name for r in scan_source(dedent(src), extra_consts=extra)}
    assert "GOOGLE_APPLICATION_CREDENTIALS" in names


def test_env_names_given_as_settings_and_lists():
    src = """
    PROVIDERS = [Provider(name="claude", api_key_env="ANTHROPIC_API_KEY")]
    REQUIRED_ENV_VARS = ["DATABASE_URL", "STRIPE_SECRET_KEY"]
    OPTIONAL_ENV_VARS = ("SENTRY_DSN",)
    COLORS = ["RED_ALERT", "BLUE_SKY"]
    """
    reads = {r.name: r for r in scan_source(dedent(src))}
    assert reads["ANTHROPIC_API_KEY"].required
    assert reads["STRIPE_SECRET_KEY"].required
    assert not reads["SENTRY_DSN"].required
    assert "RED_ALERT" not in reads
