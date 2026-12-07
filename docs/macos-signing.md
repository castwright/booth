# Signing and notarizing the macOS app

A browser-downloaded `.dmg` gets quarantined, and Gatekeeper won't open an app
inside it unless the app is signed with a Developer ID and notarized by Apple.
The `macOS app` job in `.github/workflows/ci.yml` does both when the secrets
below are set. Without them it still builds, ad-hoc signed, the way v0.1.0
shipped (right-click, Open on first launch).

What the job does with a certificate:

1. `briefcase build` makes a universal (arm64 + x86_64) `Castwright.app`.
2. `scripts/macos-sign.py` signs every piece of code in it on its own, deepest
   first: dylibs, Python extension modules, Qt's frameworks, both copies of
   `QtWebEngineProcess.app`, `Python.framework`, then the app. Never
   `codesign --deep`. Everything gets the hardened runtime and a secure
   timestamp. `QtWebEngineProcess.app` gets
   `packaging/macos/QtWebEngineProcess.entitlements` (V8 needs JIT). The app
   gets the entitlements Briefcase writes from `pyproject.toml`.
3. The app starts headless, natively and under Rosetta, before it's packaged.
4. `scripts/macos-dmg.py` builds and signs the `.dmg`.
5. `scripts/macos-notarize.sh` submits it with `notarytool`, staples the
   ticket, and fails the job unless `spctl -a -vv -t exec` accepts the app.

Signing without the notary secrets gives a signed but un-notarized build and a
warning in the run. Gatekeeper still refuses that one, so set all five.

## The secrets

Repository secrets on castwright/desk (Settings › Secrets and variables ›
Actions). Releases pick them up through `secrets: inherit` in
`release-please.yml` and `release-assets.yml`. The names follow Tauri's, so the
same 1Password items can feed any Castwright repo that signs for macOS.

| Secret | What it holds | Where it comes from |
|---|---|---|
| `APPLE_CERTIFICATE` | The Developer ID Application certificate and its private key, as a `.p12`, base64-encoded | developer.apple.com › Certificates, IDs & Profiles › Certificates › **Developer ID Application**. Export it from Keychain Access (the certificate with its key, File › Export Items… › `.p12`) |
| `APPLE_CERTIFICATE_PASSWORD` | The password set when exporting that `.p12` | You chose it at export |
| `APPLE_API_KEY` | The App Store Connect API key's ID (not the key itself) | appstoreconnect.apple.com › Users and Access › Integrations › App Store Connect API › **Team Keys**. Make a key with the **Developer** role; its Key ID is in the list |
| `APPLE_API_ISSUER` | The issuer ID for that key | The same page, above the key list (**Issuer ID**) |
| `APPLE_API_KEY_P8` | The key itself: the contents of `AuthKey_<KEYID>.p8` | Downloaded once, when the key is made. Apple won't let you download it again |

The `.p12` should hold exactly one Developer ID Application identity. The job
loads it into a throwaway keychain and signs with the one it finds there, so
no Team ID secret is needed.

An API key instead of an Apple ID and app-specific password: it isn't tied to
a person's login or 2FA, and it can be revoked on its own.

## Setting them from 1Password

Run these yourself. Each one pipes the value from `op` straight into
`gh secret set`, which reads it from stdin, so it never lands in your shell
history, the terminal or a file. Swap the `<vault>`, `<item>` and `<field>`
placeholders for wherever each value lives. `-n` stops `op read` adding a
newline to the value. Setting a secret again replaces it, which is also how to
rotate one.

```bash
op read -n "op://<vault>/<item>/<field>" | gh secret set APPLE_CERTIFICATE_PASSWORD -R castwright/desk
```

```bash
op read -n "op://<vault>/<item>/<field>" | gh secret set APPLE_API_KEY -R castwright/desk
```

```bash
op read -n "op://<vault>/<item>/<field>" | gh secret set APPLE_API_ISSUER -R castwright/desk
```

The `.p8`, if it's a 1Password Document:

```bash
op document get "<item>" --vault "<vault>" | gh secret set APPLE_API_KEY_P8 -R castwright/desk
```

…or a file attached to an item:

```bash
op read "op://<vault>/<item>/<file name>.p8" | gh secret set APPLE_API_KEY_P8 -R castwright/desk
```

The `.p12` is binary, so base64 it on the way (macOS `base64` doesn't wrap
lines). As a Document:

```bash
op document get "<item>" --vault "<vault>" | base64 | gh secret set APPLE_CERTIFICATE -R castwright/desk
```

…or as an attachment:

```bash
op read "op://<vault>/<item>/<file name>.p12" | base64 | gh secret set APPLE_CERTIFICATE -R castwright/desk
```

Check the names landed (values are never shown):

```bash
gh secret list -R castwright/desk
```

## Checking it works

A full CI run by hand builds a signed, notarized `.dmg` as a workflow artifact
without touching any release:

```bash
gh workflow run ci.yml -R castwright/desk --ref main
```

The `Notarize and staple` step ends with `spctl` printing
`accepted` / `source=Notarized Developer ID` for the app. The next release-please
release attaches a notarized `.dmg` the same way.

## A signed build on your own Mac

The signing identity has to be in a keychain. If `security find-identity`
already lists a `Developer ID Application` identity, skip the import.

```bash
security find-identity -v -p codesigning
```

On a Mac without it, import the `.p12` into the login keychain. `security`
asks for the `.p12` password in a dialog, so it never touches the command line:

```bash
op document get "<item>" --vault "<vault>" --out-file "$TMPDIR/devid.p12" && security import "$TMPDIR/devid.p12" -k ~/Library/Keychains/login.keychain-db -T /usr/bin/codesign; rm -f "$TMPDIR/devid.p12"
```

Then build, sign, package and notarize. Pass the identity's SHA-1 from
`security find-identity` (or its full name) as `--identity`. Leave `--identity`
off for an ad-hoc build that still runs under the hardened runtime.

```bash
uvx briefcase create macOS app --no-input && uvx briefcase build macOS app --no-input
```

```bash
python3 scripts/macos-sign.py build/castwright-desk/macos/app/Castwright.app --identity <SHA-1> --entitlements build/castwright-desk/macos/app/Entitlements.plist --quiet
```

```bash
uvx --from briefcase python scripts/macos-dmg.py build/castwright-desk/macos/app/Castwright.app dist/Castwright-local.dmg --volume-name "Castwright local" --identity <SHA-1>
```

`op run` hands the notary key to the script as environment variables and masks
them in its output:

```bash
APPLE_API_KEY="op://<vault>/<item>/<field>" APPLE_API_ISSUER="op://<vault>/<item>/<field>" APPLE_API_KEY_P8="op://<vault>/<item>/<field>" op run -- scripts/macos-notarize.sh dist/Castwright-local.dmg
```

`--dry-run` on `macos-sign.py` prints the signing order and signs nothing.

## Intel Macs

The app is universal: one `.dmg` runs on Apple silicon and Intel. PySide6
publishes universal2 wheels, so it costs nothing but size. The `.dmg` grows from
about 255 MB (arm64 only) to about 440 MB. CI checks every library has both
slices and starts the x86_64 slice under Rosetta.
