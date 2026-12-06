# Castwright desk

The native desktop control app for [Castwright](https://github.com/castwright/castwright), the broadcast engine. It's a Qt app (PySide6 + QML) that talks to the engine over its API. It doesn't run any media itself.

Work in progress. It replaces the web-based desk in `castwright/castwright` once it does everything that one does.

## Run it from source

You need [uv](https://docs.astral.sh/uv/). Then:

```bash
uv sync
uv run castwright-desk
```

## Licence

[AGPL-3.0-or-later](LICENSE). Bundled third-party components are listed in [NOTICES](NOTICES).
