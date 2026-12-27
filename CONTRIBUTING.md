# Contributing to Reelpeer

Thanks for your interest in contributing to Reelpeer!

## Core Principles

- **Bring-your-own-sources only:** Reelpeer ships zero built-in torrent sites or scrapers. Pull
  requests adding site-specific scrapers, hardcoded indexer URLs, or copyrighted material will not
  be accepted.
- **Stdlib-only Python (3.8+):** The backend uses only the Python standard library — no `pip`
  dependencies, no `dict | dict`, no `match` syntax.
- **No frontend build step:** The web UI (`web/index.html`) is self-contained vanilla HTML, CSS,
  and JavaScript.
- **Secrets stay server-side:** Never return API keys, configured addon URLs, or PIN hashes to the
  browser.
- **XSS safety:** Always insert untrusted text via `textContent` (the `el()` helper), never
  `innerHTML`.

## Local Development & Tests

Run the unit test suite (stdlib only, no network required):

```bash
python3 -m unittest discover -s tests -v
```

Syntax-check Python and the inline web JavaScript:

```bash
python3 -m py_compile reelpeer/*.py tests/*.py
python3 -c 'import re, subprocess; html = open("web/index.html").read(); js = re.search(r"<script>(.*)</script>", html, re.S).group(1); subprocess.run(["node", "--check"], input=js, text=True, check=True)'
```

## Pull Requests

1. Fork the repository and create a feature branch from `main`.
2. Keep changes focused and add unit tests in `tests/test_core.py` for new backend behavior.
3. Make sure the CI workflow (`Tests & Smoke Build`) passes.
4. All contributions are licensed under **AGPL-3.0-only** (see [LICENSE](LICENSE)).
