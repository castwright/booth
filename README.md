<p align="center">
  <img src="assets/logos/icon.svg" alt="Booth" width="128">
</p>

# Castwright booth

The native desktop control app for [Castwright](https://github.com/castwright/castwright), the broadcast engine. It's a Qt app (PySide6, with a little QML for the program preview) that talks to the engine over its API. It doesn't run any media itself — the engine does that, and the booth runs a show from it: scenes, the mixer, going live, the accounts, the alerts.

It took over from the web-based Tauri desk, which is retired.

## Install

Installers are on the [releases page](https://github.com/castwright/booth/releases), with a `SHA256SUMS` for them. They're attached after a release is published, and some releases never got them — take the newest one that has the file for your system:

- **Linux** — `castwright-booth_<version>-1.ubuntu-resolute_amd64.deb`, for Ubuntu 26.04 (amd64):

  ```bash
  sudo apt install ./castwright-engine_*_amd64.deb ./castwright-booth_*.deb
  ```

  It installs `/usr/bin/castwright-booth`, keeps `/usr/bin/castwright-desk` as a link to it, and adds Castwright Booth to the app menu. It depends on the `castwright-engine` package: get its `.deb` from a [castwright release](https://github.com/castwright/castwright/releases) and install both in one command, as above.
- **macOS** — `castwright-booth-<version>.dmg`, universal (Apple silicon and Intel), macOS 13 or newer. Drag **Castwright Booth.app** to Applications. It's signed with a Developer ID and notarized, so it opens like any other app. v0.1.0 came before that: its app is `Castwright.app` and needs right-click → Open the first time.

The booth runs no media itself, so it needs an engine to connect to, on this machine or another.

The macOS app is built to carry its own engine: when a castwright release has a full macOS engine bundle, it goes in `Castwright Booth.app/Contents/Resources/engine/`. With no engine set up, the booth then starts that engine on `127.0.0.1:4466` with your `~/.config/castwright/castwright.toml`, connects to it, and stops it when you quit. Its log is `~/Library/Logs/Castwright/engine.log`. Castwright engine releases have shipped a full macOS bundle since 0.1.32. Booth v0.1.1 and earlier came before that: their `.dmg` holds only the booth, and it asks for an engine on another machine. The bundled engine needs macOS 15 or later, has no browser sources, and Mac work is paused (castwright/castwright#349), so it gets far less use than the Linux bench. `CASTWRIGHT_BOOTH_ENGINE` names an engine binary to start the same way.

Check a download before you install it:

```bash
sha256sum --ignore-missing -c SHA256SUMS
```

On macOS, `shasum -a 256 --ignore-missing -c SHA256SUMS`.

## Run it from source

You need [uv](https://docs.astral.sh/uv/). Then:

```bash
uv sync
uv run castwright-booth
```

With nothing saved, it connects to the engine on this machine — `127.0.0.1:4466`, with the token from the engine's own token file (`~/.local/state/castwright/api-token`). If the engine's down, it keeps retrying until it's back. With no token file (no engine has run here), it asks: paste the link `castwright-engine control-url` prints, or the address and the token. The address goes in the booth's config folder and the token in the system keyring, under `castwright-desk` keyed by the URL — the same entries the Tauri desk used, so a machine that ran that one connects straight away.

A booth started by a script skips the keyring:

```bash
CASTWRIGHT_BOOTH_URL=http://127.0.0.1:4466 \
CASTWRIGHT_BOOTH_TOKEN_FILE=~/engine-token \
uv run castwright-booth
```

`CASTWRIGHT_DESK_URL` and `CASTWRIGHT_DESK_TOKEN_FILE` still work too.

## It used to be called the desk

The app was the desk until December 2026, and the repo was `castwright/desk`. Wherever the old name holds something you'd lose, it stays: the keyring service (`castwright-desk`), the layout key (`castwright-desk-qt`), the macOS bundle ID and the Linux app id (`com.castwright.castwright-desk`). Settings and the config folder never had "desk" in them. The Debian package is `castwright-booth`, and it replaces a `castwright-desk` package when it installs; `/usr/bin/castwright-desk` stays as a link to `castwright-booth`. `castwright-desk` still starts it from source too.

## What's in it

- **The engine link** — the API's WebSocket, with its state and events, reconnecting on its own (1 s, doubling to 8 s). When a connection fails, it asks the engine (`GET /status` with the token) before blaming the token: only a 401 stops the retries and asks again, so an engine restart never reads as a wrong token. For this machine's engine, a 401 first rereads the engine's token file and reconnects if the token changed.
- **Docks** — every panel is a Qt dock: tab it, split it, pop it out into its own window, double-click the title to put it back. The Docks menu shows and hides them, and resets the layout. Web pages (chat, alerts) can be docks too; one loads its page only while it's showing.
- **Layouts per profile, on the engine** — `GET`/`PUT /profiles/{profile}/layout`. The booth keeps its layout under `castwright-desk-qt` in that document and leaves the rest alone. Move something in one booth and the others follow.
- **The top bar** — engine and status, the profile switcher, and a hold to go live or to end. When the engine won't go live, its preflight problems are listed in its own words, with **Go live anyway** when forcing gets past them — an offline source, not a missing stream key or an unreachable destination.
- **Pausing the recording** — while something's recording (going live, a deck key, another client), the top bar shows its time — `REC 0:12:34` — and **Pause recording**. Paused, it reads `Paused 0:12:34`, frozen, and the button says **Resume recording**. The paused stretch is left out of the file and streaming carries on. The time leaves paused stretches out, the same as the engine's `GetRecordStatus`, and so does the Stats dock. A pause from a Stream Deck or the obs-websocket shows up the same way. With nothing recording the button's off; on an engine without pausing it isn't there. Needs engine 0.1.122 or later; a token for a script or deck needs `record:control`.
- **Ad breaks** — while live on Twitch, a banner under the top bar: "Ad break: 1:12 left" while one runs, counting down each second ("(scheduled)" when Ads Manager ran it), and "Next ad in 8 min" between them, with **Snooze** and the snoozes left. It turns amber once the next break is under a minute away, and says when the sign-in needs signing in again for the ad scopes. Off air, without a Twitch sign-in, or on an engine from before ad breaks, nothing shows. Needs an engine with `ads.get` (castwright/castwright#870).
- **End stream** — on an engine with `[end_stream]` configured, holding to end runs the sequence (outro, credits, raid, then the outputs and the recording stop) instead of just stopping. A block under the top bar lists the steps with a mark for each, counts the current wait down, and has **Skip step** and **Cancel** — Cancel stops where it is and leaves you live. A `raid = "ask"` step asks for a channel login, with **Raid**, **Skip raid** and the time left before the engine skips it. A failed step shows its message in red and the sequence carries on. The outcome shows for a few seconds, then the block goes. Holding again mid-sequence ends the stream at once. Without a sequence, or on an engine from before it, ending just stops, as before. Needs an engine with `end-stream.get` (castwright/castwright#878).
- **Markers** — while live, **Marker** in the top bar (or Ctrl+Shift+M, Cmd+Shift+M on macOS, from anywhere in the booth) saves the moment for clips and VOD chapters, with an optional note, and asks Twitch for a marker of its own. Under the bar: where it marked and Twitch's part, or the engine's refusal in its own words. Off air it's off — there's no stream to mark. Needs engine 0.1.101 or later; a token for a script or deck only needs `markers:write`.
- **YouTube's waiting screen** — while live, a YouTube destination whose viewers are still on the waiting screen (or that failed) gets a line under the top bar with the engine's reason, and **Go live on YouTube** asks YouTube again and says what it did per destination. The booth checks `/live` every 5 seconds while one's on its way, and stops once they're all live. Needs engine 0.1.60 or later.
- **Program** — the live picture. On the engine's machine it reads the program over shared memory; from anywhere else it plays the engine's MJPEG preview. It stops while the dock's hidden, so a hidden preview costs the engine nothing.
- **Scenes** — a button per scene with a thumbnail and its name, the one on program marked **PGM**, and a badge on a scene whose sources aren't all live. Click to switch, by cut or fade.
- **The scene editor** — the scene on a canvas at program resolution: drag to move, handles to resize (corners keep the shape; Shift frees them), Alt-drag a handle to crop, with snapping to the canvas and the other boxes (hold Ctrl to turn it off). Behind the boxes is the scene as viewers will see it — the live program for the scene on program, a still about once a second for any other (a source that isn't running shows its fallback, and the editor says which). A layer list to reorder, hide, lock and rename — from the keyboard too: the arrows pick a layer, **Space** hides or shows it, **L** locks it, **F2** renames it; exact numbers for position, size, crop, rotation, fit and opacity; filters; audio sources from the engine's devices; the engine's overlay pages as browser sources; a camera's controls (a USB camera's exposure, white balance, focus and pan/tilt/zoom, or a Mevo's exposure, white balance, zoom and pan) as live sliders, saved when you let go; and new, duplicate, rename and delete for scenes. Every change is an engine edit, so undo and redo are the engine's and cover every client's changes.
- **Import from OBS** — pick an OBS scene collection, see what it would add, replace, rename and keep, then replace your scenes or merge it in. The engine does the conversion; one Undo takes it back.
- **Mixer** — a strip per audio source: meter, mute and a fader in dB — off, then −60 to −20 dB in 1 dB steps and on to +6 dB in 0.5 dB steps. A mic that drops out — a wireless transmitter gone, a receiver pulled, a USB mic unplugged — turns its strip red with the reason, and a **MIC LOST** banner sits under the top bar, ticking how long it's been gone, until audio's back. Needs an engine with `lost` on its strips; an older one shows nothing new. Talk into a muted mic while live or recording and a **Mic muted: you're talking** banner comes up with **Unmute** (engine 0.1.139 or later). Under the strips: headphones with a monitor mode per strip, the buses and which strips feed them, ducking, each mic's filter chain, and a guest send for someone on a call, with **Set up a guest send** when there isn't one yet.
- **Sources and Destinations** — each one's state and a line of health, with the encoders feeding the outputs while you're live. Hover a row to see why it's down.
- **Stats** — the OBS-style numbers: time on air and recording (paused time left out), CPU, memory, frame rate, render time, frames lost per output and encoder, GPU memory. **Reset** zeroes them for every booth.
- **Hit list** — every stream event from Twitch and YouTube in one list, newest first, to tick off once you've thanked them — click the tick box, or press Space; a click elsewhere on a row just selects it. Gift recipients fold under the gift. Ticks go through the engine, so the tablet and the Stream Deck see them too. Over the list, the alert queue: pause it, skip the alert on screen, replay a row's alert.
- **Stream totals** — this stream's numbers (viewers, follows, subs, members, gifts, bits, Super Chats, tips, raids), the gifter leaderboard, and goals you can make, edit and reset with a live progress bar.
- **Credits** — who the end-of-stream credits will list, and **Roll credits** and **Stop**.
- **Polls** — one poll on Twitch and YouTube at once: question, 2–4 options and a timer, live combined bars with each platform's split, **End now**, and the last few polls one tap from running again.
- **Predictions** — "Will it live?" on the job on the bench, paid in viewer points on Twitch and YouTube at once. **Open** asks the engine's configured question, or the one you type; viewers `!bet yes` or `!bet no` in chat and the totals, bettors and pot come in live. **Lock bets**, then settle it **Yes** or **No** to pay out, or **Refund** every stake — both ask first. The last few results stay underneath. Needs engine 0.1.107 or later with viewer points on.
- **Treats** — two tabs. **Queue** is the treats that still have to be ordered, pooled by restaurant so one delivery fee covers several. A pool is ready when it reaches its **Order at…** amount, or when the food run comes round. Add treats by hand, mark a pool **Ordered**, and swap a sold-out one or keep it as a tip. The engine keeps the queue, so closing the booth loses nothing. Placing the order is still up to you, on the delivery app. **Menu** is the treat menu's admin side: the page title, the treats inbox, a gift card link per app (DoorDash, Uber Eats, Grubhub), and the treats themselves, each with an app, restaurant, name, rough price and an optional picture. Problems are spelled out before anything's sent. **Save menu** sends it to the engine, and the relay's answer shows under the button. An engine too old for it turns the panel off.
- **Radio** — the engine's audio-only streams to Icecast and SHOUTcast, one row per `[[radio]]`: server, codec and bitrate, a state badge (Disconnected, Connecting, Live, Reconnecting with its try count, or Error with the engine's reason), listeners, uptime, bytes sent and Now Playing. **Start** and **Stop** run each one on its own — no video stream needed — and **Send** pushes a Now Playing line to the server while it's live. An engine with no radios, or one from before them, gets no Radio dock at all. Needs an engine with `/radio` (castwright/castwright#857); a token for a script or deck needs `live:control` to start, stop or send.
- **Uploads** — the engine uploads each stream's local recording after it ends: video to YouTube, audio to SoundCloud and Mixcloud. One row per job: the stream's date and the title it goes up with, the destination (site, `[[upload]]` id and privacy), and a state badge — Queued, Waiting (for the recording to stop, YouTube's quota, or another try), Paused while live, Preparing, Uploading with a bar, speed and time left, Done with **Open** for the uploaded item, Failed with the engine's reason, or Cancelled. **Retry** puts a failed or cancelled job back in line and **Cancel** stops one that hasn't ended. **Upload an earlier stream…** picks an ended stream from the engine's recaps (or takes its id) and every enabled destination or one of them — a destination that's off in the config still uploads when picked, handy for a first private test. An engine that can't upload, or has no `[[upload]]` and no jobs, gets no Uploads dock at all. Needs an engine with uploads (castwright/castwright#858); a token for a script or deck needs `admin` to retry, cancel or queue.
- **Accounts** — each platform's sign-in and connections. Twitch and YouTube sign in from here with a device code: the booth shows the code and the page to enter it on, and never sees the token. YouTube's daily API quota shows as a gauge. StreamElements and Streamlabs show their sign-in, socket and tip counts; their tokens go in on the engine's machine.
- **Chat** — Twitch and YouTube chat in one list, from the engine's chat stream: platform badge, the name in its colour with role marks, emotes as images, highlights and system lines set apart. Deletes, bans and clears take lines out as they happen. It follows new lines until you scroll up, then **New messages** jumps back. The reply box sends through the chat provider ([Chatwright](https://github.com/castwright/chatwright)); click a line to aim the reply at its platform. **Clear** (when the provider offers it) clears the overlay, the dock and this panel. Nothing is deleted on Twitch or YouTube. If no provider is set or it's down, the panel says so. Chat stays in memory: the booth never logs it or saves it.
- **Plugins** — Booth → Plugins… lists the engine's plugins with their version, licence and state, live. **Enable** shows what a plugin asks for in plain words before anything is granted; scopes that change what goes out are marked and start unticked, and going live is in red. A new version that asks for more stays off until you approve or deny it. Restart, disable, and the last lines of its log, with tokens and keys blanked. An attached plugin gets its token here, shown once. The **Providers** tab picks who supplies chat, events, viewers and subs per platform. **Event rules** sends a stream event to a plugin's action — an emote explosion on a tier 3 sub, a rain of emotes on a raid of 10 or more: pick the event and its filters, the plugin and action, and each param as a fixed value or one of the event's (`{count}`, `{user_login}`). The list says when a rule can't fire and why (its plugin isn't running), and **Test** fires a made-up event at a rule with nothing recorded or alerted. The rules save to the engine's config file and need engine 0.1.106 or later. **API tokens** makes and revokes the engine's extra tokens. Docks a running plugin offers are under Docks → Plugin docks; the layout keeps them as `plugin://` addresses, so they follow the plugin when its port changes.
- **Themes** — Booth → Theme… picks the booth's own look, imports a theme from a file or a URL, exports one, and edits tokens (colours, fonts, radii, spacing) with a live preview. Every theme goes through the engine's checker first. The theme overlays wear on stream is set separately, for every client.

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
