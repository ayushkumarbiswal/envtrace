# envtrace

Find the environment variables a Python project needs — in its own code, its config files and
the SDKs it uses — and write an empty `.env.example` for developers to fill in.

```console
$ pip install envtrace
$ envtrace scan            # print the template
$ envtrace write           # create .env.example, or add what is missing to it
$ envtrace check           # exit 1 in CI when a required variable is not listed
```

**envtrace reads code, never secrets.** It does not open `.env` values, makes no network calls,
and has no dependencies.

## What it finds

**Your code**

- `os.getenv`, `os.environ[...]`, `os.environ.get`, including aliases and names kept in constants
- [pydantic-settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/) `BaseSettings`
  (prefixes, aliases, defaults), [django-environ](https://django-environ.readthedocs.io/),
  [environs](https://github.com/sloria/environs) and
  [python-decouple](https://github.com/HBNetwork/python-decouple)
- `${VAR}` placeholders in `docker-compose` and YAML/TOML/INI config files
- lists of names such as `REQUIRED_ENV_VARS = [...]` and settings like `api_key_env="..."`

**Variables SDKs read by themselves**

Calling `OpenAI()` makes the SDK read `OPENAI_API_KEY` even though your code never mentions it.
envtrace detects the clients you create and adds their variables — unless you pass the value
yourself (`OpenAI(api_key=...)`).

It also tells look-alikes apart: `AzureOpenAI()` needs `AZURE_OPENAI_API_KEY`,
`AZURE_OPENAI_ENDPOINT` and `OPENAI_API_VERSION`, while LiteLLM's `completion(model="azure/...")`
needs `AZURE_API_KEY`, `AZURE_API_BASE` and `AZURE_API_VERSION`.

Covered today: OpenAI, Azure OpenAI, Anthropic, Google Gemini, Mistral, Groq, Cohere, Pinecone,
Hugging Face, LangChain (OpenAI, Azure, Anthropic, Gemini, Hugging Face, `init_chat_model`),
LangSmith, LlamaIndex (OpenAI, Azure), LiteLLM, CrewAI, Tavily, Chainlit, AWS (boto3),
Azure Identity, Google Cloud, Sentry, Twilio and PostgreSQL (libpq).

Every SDK entry is checked in CI against the SDK's own source code, so a renamed variable fails
the build instead of producing a wrong template.

## The template

```ini
# --- Required by your code and config files ---
# app/config.py:5
DATABASE_URL=

# --- Optional in your code and config files (they have a default) ---
# app/main.py:9
# PORT=

# --- Azure OpenAI (openai SDK), read by the SDK itself (used at app/llm.py:8) ---
AZURE_OPENAI_API_KEY=
AZURE_OPENAI_ENDPOINT=
# OPENAI_API_VERSION is not listed: the code passes api_version itself
```

Optional variables are commented out on purpose: an empty `PORT=` would replace the code's default
with an empty string.

`envtrace write` never rewrites or deletes lines in an existing file. It appends what is missing
and reports names it no longer finds in the code.

## In CI

```yaml
- run: pip install envtrace
- run: envtrace check
```

`check` fails when a variable needed on every run is missing from `.env.example`. Variables read
only inside an `if`/`match`/`except` branch (for example, one of several selectable providers)
are listed but not enforced; add `--strict` to enforce them too. `--json` gives machine-readable
output.

## How well it works

Tested on 63 open-source projects that ship their own `.env.example` (Chainlit cookbook, CrewAI
examples, gpt-researcher, graphiti, mem0, chat-langchain, crawl4ai), envtrace found 231 of the 277
variables their maintainers listed (**83%**). Frontend-only `NEXT_PUBLIC_*`/`VITE_*` variables are
excluded from that count, and a documented alternative name counts as found.

Known gaps:

- Settings chosen at run time from data (for example, a provider name read from a YAML file and
  mapped to a key) cannot be resolved statically.
- Large multi-provider apps that keep each provider in its own module get every provider's key
  marked as required; `check` only enforces the ones outside branches, but the template is long.
- Variables used only by non-Python code (frontends, shell scripts) are not scanned.

## Contributing

New SDK entries live in `src/envtrace/data/registry.json`. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT
