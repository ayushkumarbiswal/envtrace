# Contributing to envtrace

## Development

```console
uv sync
uv run pytest
uv run ruff check src tests && uv run ruff format --check src tests
```

## Adding or fixing an SDK entry

Entries live in `src/envtrace/data/registry.json`. Each one says which calls switch it on and
which environment variables the SDK then reads:

```json
{
  "id": "groq",
  "label": "Groq",
  "dist": "groq",
  "module": "groq",
  "names": ["Groq", "AsyncGroq"],
  "docs": "https://github.com/groq/groq-python",
  "vars": [
    {"name": "GROQ_API_KEY", "required": true, "params": ["api_key"]},
    {"name": "GROQ_BASE_URL", "required": false, "params": ["base_url"]}
  ]
}
```

- `params`: constructor arguments that replace the variable. When the project passes one, the
  variable is left out of the template.
- `position`: index of a positional argument that does the same.
- `suppressed_by`: arguments that make the variable unnecessary (for example
  `azure_ad_token_provider` instead of an API key).
- `alternatives`: other names the SDK accepts.
- Other triggers: `suffix` (any call ending in a name, such as Google Cloud `*Client`),
  `call_prefixes` (module-level APIs such as `openai.chat.`), `import_prefixes` (variables
  read whenever a package is imported) and `model_routing` (provider chosen by a model string,
  as in LiteLLM).

**Every name must appear in the SDK's source.** `tests/test_registry_sources.py` checks this
against the installed package, so please run it with the SDK installed:

```console
ENVTRACE_SDK_SITE=/path/to/site-packages uv run pytest tests/test_registry_sources.py
```

If an SDK builds a name at run time, mark that variable `"verified_by": "docs"` and link the
documentation. `tools/discover.py <distribution>` lists what an installed SDK reads, which helps
draft a new entry.

## Principles

- Read code, never secret values. No network calls in the core.
- Prefer leaving a variable out over guessing: wrong templates cost more than short ones.
- Every change to detection needs a test.
