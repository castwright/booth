import json

import pytest

from castwright_booth.connection import (
    KEYRING_SERVICE,
    Connection,
    ConnectionStore,
    SavedConnectionError,
    from_env,
    parse_connection,
)


@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("192.168.7.112:4466", "http://192.168.7.112:4466"),
        ("http://bench:4466/", "http://bench:4466"),
        ("https://desk.example/ws?x=1", "https://desk.example"),
        ("  HTTP://Bench:4466  ", "http://Bench:4466"),
    ],
)
def test_addresses_are_cut_to_the_engine_root(text, url):
    assert parse_connection(text).url == url


def test_the_control_url_link_carries_its_token():
    c = parse_connection("http://127.0.0.1:4466/#token=s3cret")
    assert c == Connection("http://127.0.0.1:4466", "s3cret")
    # A typed token wins over the link's.
    assert parse_connection("http://127.0.0.1:4466/#token=s3cret", " typed ").token == "typed"


@pytest.mark.parametrize("text", ["", "   ", "ftp://bench", "http://", "http://bench:port"])
def test_not_an_engine_address(text):
    assert parse_connection(text) is None


def test_ws_url_puts_the_token_in_the_query():
    c = Connection("http://127.0.0.1:4499", "a b&c")
    assert c.ws_url() == "ws://127.0.0.1:4499/ws?token=a%20b%26c"
    assert Connection("https://e:1", "t").ws_url() == "wss://e:1/ws?token=t"


def test_the_environment_skips_the_keyring(tmp_path, keyring_fake):
    token = tmp_path / "token"
    token.write_text("bench-token\n")
    env = {
        "CASTWRIGHT_BOOTH_URL": "http://127.0.0.1:4499/",
        "CASTWRIGHT_BOOTH_TOKEN_FILE": str(token),
    }
    assert from_env(env) == Connection("http://127.0.0.1:4499", "bench-token")
    store = ConnectionStore(tmp_path / "cfg", keyring_fake)
    assert store.load(env) == Connection("http://127.0.0.1:4499", "bench-token")
    assert keyring_fake.entries == {}


def test_the_names_from_before_the_rename_still_work(tmp_path):
    token = tmp_path / "token"
    token.write_text("old\n")
    old = {"CASTWRIGHT_DESK_URL": "http://e:1", "CASTWRIGHT_DESK_TOKEN_FILE": str(token)}
    assert from_env(old) == Connection("http://e:1", "old")
    # The booth's names win, and the token file comes from the same pair as the URL.
    both = {**old, "CASTWRIGHT_BOOTH_URL": "http://b:2"}
    assert from_env(both) == Connection("http://b:2", "")


def test_a_missing_token_file_says_so(tmp_path):
    env = {"CASTWRIGHT_BOOTH_URL": "http://e:1", "CASTWRIGHT_BOOTH_TOKEN_FILE": str(tmp_path / "x")}
    with pytest.raises(SavedConnectionError, match="x"):
        from_env(env)


def test_no_url_in_the_environment_means_none():
    assert from_env({"CASTWRIGHT_BOOTH_TOKEN_FILE": "/nope"}) is None
    assert from_env({"CASTWRIGHT_DESK_TOKEN_FILE": "/nope"}) is None


def test_save_then_load_keeps_the_token_in_the_keyring(tmp_path, keyring_fake):
    store = ConnectionStore(tmp_path / "cfg", keyring_fake)
    assert store.load({}) is None
    store.save(Connection("http://bench:4466", "tok"))
    # The token is in the keyring, under the same entry the Tauri desk used, not on disk.
    assert keyring_fake.entries == {(KEYRING_SERVICE, "http://bench:4466"): "tok"}
    assert json.loads(store.path.read_text()) == {"url": "http://bench:4466"}
    assert store.load({}) == Connection("http://bench:4466", "tok")


def test_saving_no_token_removes_the_keyring_entry(tmp_path, keyring_fake):
    store = ConnectionStore(tmp_path / "cfg", keyring_fake)
    store.save(Connection("http://bench:4466", "tok"))
    store.save(Connection("http://bench:4466", ""))
    store.save(Connection("http://bench:4466", ""))  # nothing to delete: fine
    assert keyring_fake.entries == {}
    assert store.load({}) == Connection("http://bench:4466", "")


def test_the_tauri_desks_saved_engine_is_picked_up(tmp_path, keyring_fake):
    tauri = tmp_path / "com.castwright.desk"
    tauri.mkdir()
    (tauri / "connection.json").write_text('{"url": "http://bench:4466"}')
    keyring_fake.set_password(KEYRING_SERVICE, "http://bench:4466", "old")
    store = ConnectionStore(tmp_path / "cfg", keyring_fake, legacy_dirs=(tauri,))
    assert store.load({}) == Connection("http://bench:4466", "old")


def test_a_keyring_that_fails_says_so(tmp_path):
    class Locked:
        def get_password(self, *_):
            raise RuntimeError("locked")

        def set_password(self, *_):
            raise RuntimeError("locked")

    store = ConnectionStore(tmp_path / "cfg", Locked())
    with pytest.raises(SavedConnectionError, match="keyring: locked"):
        store.save(Connection("http://bench:4466", "tok"))
    (tmp_path / "cfg").mkdir()
    store.path.write_text('{"url": "http://bench:4466"}')
    with pytest.raises(SavedConnectionError, match="keyring: locked"):
        store.load({})


def test_a_broken_config_file_says_where(tmp_path, keyring_fake):
    store = ConnectionStore(tmp_path, keyring_fake)
    store.path.write_text("{not json")
    with pytest.raises(SavedConnectionError, match=r"connection\.json"):
        store.load({})
