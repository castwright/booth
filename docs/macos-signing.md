# Signing and notarizing the macOS app

A browser-downloaded `.dmg` gets quarantined, and Gatekeeper won't open an app
inside it unless the app is signed with a Developer ID and notarized by Apple.
The `macOS app` job in `.github/workflows/ci.yml` does both for releases and
runs by hand, when the secrets below are set. Pull requests never get the
certificate and stay ad-hoc signed, the way v0.1.0 shipped (right-click, Open
on first launch). So does a repo without the secrets.

What the job does with a certificate:

1. `briefcase build` makes a universal (arm64 + x86_64) `Castwright Booth.app`.
   `briefcase create` has already removed the PySide6 modules the booth
   doesn't use (`cleanup_paths` in `pyproject.toml`), so they never reach the
   signing list. `scripts/check-qt-links.py` then fails the job if anything
   left links something removed.
2. `scripts/macos-sign.py` signs every piece of code in it on its own, deepest
   first: dylibs, Python extension modules, Qt's frameworks, both copies of
   `QtWebEngineProcess.app`, `Python.framework`, then the app. Never
   `codesign --deep`. Everything gets the hardened runtime and a secure
   timestamp. `QtWebEngineProcess.app` gets
   `packaging/macos/QtWebEngineProcess.entitlements` (V8 needs JIT). The app
   gets the entitlements Briefcase writes from `pyproject.toml`.
3. The app starts headless, natively and under Rosetta, before it's packaged.
4. `scripts/macos-notarize.sh` has Apple notarize the app and staples its
   ticket to it. The app gets its own ticket so the copy dragged into
   Applications opens on a Mac that's offline at first launch. The image's
   ticket stays with the image.
5. `scripts/macos-dmg.py` builds and signs the `.dmg` around the stapled app.
   Nothing signs the app again: a new signature would void the ticket.
6. `scripts/macos-notarize.sh` notarizes and staples the `.dmg`.
7. The job fails unless `spctl` accepts the image and the app as
   `Notarized Developer ID`, and `stapler validate` finds a ticket on the app
   inside the image and on a copy taken out of it.

Two trips to Apple, a few minutes each. Stapling retries a few times, since
the ticket can lag a moment behind `Accepted`. This is the order benchhud
uses.

Signing without the notary secrets gives a signed but un-notarized build and a
warning in the run. Gatekeeper still refuses that one, so set all five.

## The secrets

Repository secrets on castwright/booth (Settings › Secrets and variables ›
Actions), set from the 1Password item **Apple Developer ID signing** in the
**Private** vault. Releases pick them up through `secrets: inherit` in
`release-please.yml` and `release-assets.yml`. IamMrCupp/benchhud and
burnwright use the same names.

| Secret | What it holds | Where it comes from |
|---|---|---|
| `APPLE_CERTIFICATE` | The Developer ID Application certificate and its private key, as a `.p12`, base64-encoded | developer.apple.com › Certificates, IDs & Profiles › Certificates › **Developer ID Application**, exported from Keychain Access with its key (File › Export Items… › `.p12`) |
| `APPLE_CERTIFICATE_PASSWORD` | The password set when exporting that `.p12` | Chosen at export |
| `APPLE_API_KEY` | The App Store Connect API key's ID (not the key itself) | appstoreconnect.apple.com › Users and Access › Integrations › App Store Connect API › **Team Keys**. A key with the **Developer** role; its Key ID is in the list |
| `APPLE_API_ISSUER` | The issuer ID for that key | The same page, above the key list (**Issuer ID**) |
| `APPLE_API_KEY_P8` | The key itself: the contents of `AuthKey_<KEYID>.p8`, raw or base64 | Downloaded once, when the key is made. Apple won't let you download it again |

The `.p12` should hold exactly one Developer ID Application identity. The job
loads it into a throwaway keychain and signs with the one it finds there, so
no Team ID secret is needed.

An API key instead of an Apple ID and app-specific password: it isn't tied to
a person's login or 2FA, and it can be revoked on its own. To rotate a
secret, set it again from the 1Password item with `gh secret set NAME -R
castwright/booth`, reading the value from stdin so it never hits the terminal.

## Checking it works

A full CI run by hand builds a signed, notarized `.dmg` as a workflow artifact
without touching any release. `--ref` can be a branch, to try a change first:

```bash
gh workflow run ci.yml -R castwright/booth --ref main
```

The `Gatekeeper accepts the .dmg and the app` step prints `spctl`'s verdicts.
To check it the way a venue Mac will, download the artifact (a browser
download gets quarantined, which is the point), mount it and run:

```bash
spctl -a -vv -t exec "/Volumes/Castwright Booth <version>/Castwright Booth.app"
```

It should say `accepted` and `source=Notarized Developer ID`. The next
release-please release attaches a notarized `.dmg` the same way.

## A signed build on your own Mac

The signing identity has to be in a keychain. If `security find-identity`
already lists a `Developer ID Application` identity, skip the import.

```bash
security find-identity -v -p codesigning
```

On a Mac without it, import the `.p12` from the **Apple Developer ID
signing** item into the login keychain. `security`
asks for the `.p12` password in a dialog, so it never touches the command line:

```bash
op document get "<p12 document>" --vault Private --out-file "$TMPDIR/devid.p12" && security import "$TMPDIR/devid.p12" -k ~/Library/Keychains/login.keychain-db -T /usr/bin/codesign; rm -f "$TMPDIR/devid.p12"
```

Then build, sign, notarize the app, package and notarize the image. Pass the identity's SHA-1 from
`security find-identity` (or its full name) as `--identity`. Leave `--identity`
off for an ad-hoc build that still runs under the hardened runtime.

```bash
uvx briefcase create macOS app --no-input && uvx briefcase build macOS app --no-input
```

```bash
python3 scripts/macos-sign.py "build/castwright-desk/macos/app/Castwright Booth.app" --identity <SHA-1> --entitlements build/castwright-desk/macos/app/Entitlements.plist --quiet
```

Notarize the app before building the image, then the image. `op run` hands
the notary key to the script as environment variables and masks them in its
output; swap `<field>` for the item's field names:

```bash
export APPLE_API_KEY="op://Private/Apple Developer ID signing/<field>" APPLE_API_ISSUER="op://Private/Apple Developer ID signing/<field>" APPLE_API_KEY_P8="op://Private/Apple Developer ID signing/<field>"
```

```bash
op run -- scripts/macos-notarize.sh "build/castwright-desk/macos/app/Castwright Booth.app"
```

Build the `.dmg` around the stapled app:

```bash
uvx --from briefcase python scripts/macos-dmg.py "build/castwright-desk/macos/app/Castwright Booth.app" dist/castwright-booth-local.dmg --volume-name "Castwright local" --identity <SHA-1>
```

Then notarize the image:

```bash
op run -- scripts/macos-notarize.sh dist/castwright-booth-local.dmg
```

`--dry-run` on `macos-sign.py` prints the signing order and signs nothing.

## Intel Macs

The app is universal: one `.dmg` runs on Apple silicon and Intel. PySide6
publishes universal2 wheels, so it costs nothing but size. The `.dmg` grows from
about 255 MB (arm64 only) to about 440 MB. CI checks every library has both
slices and starts the x86_64 slice under Rosetta.
