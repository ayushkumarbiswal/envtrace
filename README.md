# envtrace

**Generate a `.env.example` for any Python project by reading its code.**

envtrace scans your project and lists every environment variable it needs — including the
ones that SDKs such as OpenAI, Azure OpenAI or Sentry read on their own, which never appear in
your code. You get an empty template to fill in with your own values.

It only reads code. It never opens your `.env` file or sends anything over the network.

```console
pip install envtrace
envtrace scan
```

## Why

Setting up a project usually means hunting for environment variable names: searching the code
for `os.getenv`, reading SDK docs, and finding out at run time that something was missed.
Similar services also use confusingly different names. Azure OpenAI through the `openai` SDK
needs `AZURE_OPENAI_API_KEY`, the same service through LiteLLM needs `AZURE_API_KEY`, and plain
OpenAI needs `OPENAI_API_KEY`.

envtrace works this out from the code, so the template matches what the project actually uses.

## Example

Take a small project:

```python
# app/settings.py
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    database_url: str
    secret_key: str
    debug: bool = False
```

```python
# app/ai.py
import sentry_sdk
from openai import AzureOpenAI

sentry_sdk.init()
client = AzureOpenAI(api_version="2024-10-21")
```

```yaml
# docker-compose.yml
services:
  db:
    image: postgres:16
    environment:
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
```

`envtrace scan` prints (header and documentation links trimmed):

```ini
# --- Required by your code and config files ---
# app/settings.py:5
DATABASE_URL=
# docker-compose.yml:5
POSTGRES_PASSWORD=
# app/settings.py:6
SECRET_KEY=

# --- Optional in your code and config files (they have a default) ---
# app/settings.py:7
# DEBUG=

# --- Azure OpenAI (openai SDK), read by the SDK itself (used at app/ai.py:5) ---
AZURE_OPENAI_API_KEY=
AZURE_OPENAI_ENDPOINT=
# AZURE_OPENAI_AD_TOKEN=

# --- Sentry, read by the SDK itself (used at app/ai.py:4) ---
# Sentry stays disabled without it
SENTRY_DSN=
# SENTRY_ENVIRONMENT=
# SENTRY_RELEASE=
```

A few things to notice:

- `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_ENDPOINT` and `SENTRY_DSN` are not in the code at all.
  The SDKs read them when `AzureOpenAI()` and `sentry_sdk.init()` run.
- `OPENAI_API_VERSION` is left out because the code passes `api_version` itself.
- Optional variables are commented out. An empty `DEBUG=` would replace the code's default with
  an empty string.

## Commands

| Command | What it does |
|---|---|
| `envtrace scan [PATH]` | Print the template. Nothing is written. `--json` for machine-readable output. |
| `envtrace write [PATH]` | Create `.env.example`, or add only the missing variables to an existing one. It never edits or deletes your lines. `-o FILE` to choose the file. |
| `envtrace check [PATH]` | Exit with code 1 if a required variable is missing from `.env.example`. Use it in CI. |

Test files are skipped by default; add `--include-tests` to scan them.

## Use it in CI

```yaml
- run: pip install envtrace
- run: envtrace check
```

When someone adds a variable to the code but forgets the template, the build fails:

```console
$ envtrace check
missing (required): SENTRY_DSN  [Sentry; app/ai.py:4]
missing (optional): AZURE_OPENAI_AD_TOKEN
missing (optional): DEBUG
missing (optional): SENTRY_ENVIRONMENT
missing (optional): SENTRY_RELEASE
```

Only the required one fails the build; optional ones are listed for information.

Variables read only inside an `if`, `match` or `except` branch (for example, one of several
selectable providers) are listed in the template but not enforced. Add `--strict` to enforce
them too.

## What it understands

**Your code**

- `os.getenv(...)`, `os.environ[...]` and `os.environ.get(...)`, including aliases and names
  stored in constants
- [pydantic-settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/),
  [django-environ](https://django-environ.readthedocs.io/),
  [environs](https://github.com/sloria/environs) and
  [python-decouple](https://github.com/HBNetwork/python-decouple)
- lists such as `REQUIRED_ENV_VARS = ["..."]` and settings such as `api_key_env="..."`

**Config files**

- `${VAR}` placeholders in `docker-compose.yml` and other YAML, TOML and INI files

**SDKs that read variables on their own**

OpenAI, Azure OpenAI, Anthropic, Google Gemini, Mistral, Groq, Cohere, Pinecone, Hugging Face,
LangChain, LangSmith, LlamaIndex, LiteLLM, CrewAI, Tavily, Chainlit, AWS (boto3), Azure Identity,
Google Cloud, Sentry, Twilio and PostgreSQL (libpq).

Each SDK entry is checked in CI against that SDK's source code, so a renamed variable breaks the
build instead of producing a wrong template. (PostgreSQL is the exception: its variables are read
by the C library libpq, so that entry follows the PostgreSQL documentation.)

## How accurate is it?

We ran envtrace on 63 open-source projects that ship their own hand-written `.env.example`,
from the Chainlit cookbook, CrewAI examples, gpt-researcher, graphiti, mem0, chat-langchain and
crawl4ai. It found 231 of the 277 variables their maintainers listed (**83%**). Frontend-only
variables such as `NEXT_PUBLIC_*` were left out of that count.

What it cannot do yet:

- **Values chosen at run time.** If a provider name comes from a YAML file and the code picks the
  key from it, envtrace cannot follow that.
- **Very large multi-provider apps.** When each provider lives in its own module, every
  provider's key is marked required. `check` only enforces the ones outside branches, but the
  template gets long.
- **Non-Python code.** Variables used only by a frontend or shell scripts are not scanned.

## Safety

- Reads source code only. It never reads the values in your `.env` files.
- Makes no network calls and has no dependencies.
- A test checks that secret values from a `.env` file never appear in any output.

## Contributing

To add an SDK or fix an entry, edit `src/envtrace/data/registry.json`. The
[contributing guide](https://github.com/ayushkumarbiswal/envtrace/blob/main/CONTRIBUTING.md)
explains the format and how entries are checked.

## License

[MIT](https://github.com/ayushkumarbiswal/envtrace/blob/main/LICENSE)
