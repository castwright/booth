# Castwright booth

The native desktop control app for [Castwright](https://github.com/castwright/castwright), the broadcast engine. It's a Qt app (PySide6 + QML) that talks to the engine over its API. It doesn't run any media itself.

Work in progress. It replaces the web-based Tauri desk in `castwright/castwright` once it does everything that one does.

## Run it from source

You need [uv](https://docs.astral.sh/uv/). Then:

```bash
uv sync
uv run castwright-booth
```

It asks for the engine the first time: paste the link `castwright-engine control-url` prints, or the address and the token. The address goes in the booth's config folder and the token in the system keyring, under `castwright-desk` keyed by the URL — the same entries the Tauri desk used, so a machine that ran that one connects straight away.

A booth started by a script skips the keyring:

```bash
CASTWRIGHT_BOOTH_URL=http://127.0.0.1:4466 \
CASTWRIGHT_BOOTH_TOKEN_FILE=~/engine-token \
uv run castwright-booth
```

`CASTWRIGHT_DESK_URL` and `CASTWRIGHT_DESK_TOKEN_FILE` still work too.

## It used to be called the desk

The app was the desk until December 2026, and the repo was `castwright/desk`. Wherever the old name holds something you'd lose, it stays: the keyring service (`castwright-desk`), the layout key (`castwright-desk-qt`), the macOS bundle ID and the Linux app id (`com.castwright.castwright-desk`). Settings and the config folder never had "desk" in them. The Debian package is `castwright-booth`, and it replaces a `castwright-desk` package when it installs; `/usr/bin/castwright-desk` stays as a link to `castwright-booth`. `castwright-desk` still starts it from source too.

## What's in it so far

- **The engine link** — the API's WebSocket, with its state and events, reconnecting on its own (1 s, doubling to 8 s). A token the engine turns down stops the retries and asks again.
- **Docks** — every panel is a Qt dock: tab it, split it, pop it out into its own window, double-click the title to put it back. The panels are placeholders for now.
- **Layouts per profile, on the engine** — `GET`/`PUT /profiles/{profile}/layout`. The booth keeps its layout under `castwright-desk-qt` in that document and leaves the rest alone, so it can't clash with the Tauri desk's. Move something in one booth and the others follow.
- **The scene editor** — the scene on a canvas at program resolution: drag to move, handles to resize (corners keep the shape; Shift frees them), Alt-drag a handle to crop, with snapping to the canvas and the other boxes (hold Ctrl to turn it off). A layer list to reorder, hide, lock and rename; exact numbers for position, size, crop, rotation, fit and opacity; filters; and new, duplicate, rename and delete for scenes. Every change is an engine edit, so undo and redo are the engine's and cover every client's changes.
- **The top bar** — engine and status, the profile switcher, and a hold to go live or to end. When the engine won't go live, its preflight problems are listed in its own words, with **Go live anyway** for the ones it lets you override.

## Tests

```bash
uv run pytest
```

The tests against a real engine are skipped unless `CASTWRIGHT_TEST_ENGINE` names a `castwright-engine` binary. They run it on loopback with a throwaway token and layouts folder, and colour cards only. On macOS the engine has no editor, so the scene editor's real-engine tests skip there and run on Linux:

```bash
CASTWRIGHT_TEST_ENGINE=~/.cache/cargo-target/release/castwright-engine uv run pytest
```

## Licence

[AGPL-3.0-or-later](LICENSE). Bundled third-party components are listed in [NOTICES](NOTICES).
