"""The names that stayed ``desk`` when the app became the booth.

Each one is somewhere a user's state lives: the keyring, the settings, the saved layout, the
installed bundle. Renaming any of them would sign people out, lose their settings or install a
second app beside the first, so these pin them.
"""

import runpy
import tomllib
from pathlib import Path

from PySide6.QtCore import QCoreApplication

import castwright_booth.app
from castwright_booth.app import APP_ID, make_app
from castwright_booth.connection import KEYRING_SERVICE, tauri_config_dirs
from castwright_booth.layouts import QT_KEY
from castwright_booth.urldocks import PROFILE_NAME

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())


def test_keyring_and_layout_names():
    assert KEYRING_SERVICE == "castwright-desk"
    assert QT_KEY == "castwright-desk-qt"
    assert PROFILE_NAME == "castwright-docks"
    assert tauri_config_dirs()[0].name == "com.castwright.desk"


def test_settings_and_config_folder_names(qapp):
    make_app([])
    # QSettings() and the config folder (connection.json) come from these, not the package.
    assert QCoreApplication.organizationName() == "Castwright"
    assert QCoreApplication.applicationName() == "Castwright"


def test_bundle_id_and_app_key():
    briefcase = PYPROJECT["tool"]["briefcase"]
    # Briefcase makes the bundle ID and the desktop file (the app id) from the key. The .deb it
    # names after the key too; scripts/deb-as-booth.py repacks that as castwright-booth.
    assert list(briefcase["app"]) == ["castwright-desk"]
    assert f"{briefcase['bundle']}.castwright-desk" == APP_ID == "com.castwright.castwright-desk"
    # It also runs the module named after the key, which hands over to the booth.
    assert "src/castwright_desk" in briefcase["app"]["castwright-desk"]["sources"]


def test_the_old_module_starts_the_booth(monkeypatch):
    called = []
    monkeypatch.setattr(castwright_booth.app, "main", lambda: called.append(1) or 0)
    try:
        runpy.run_module("castwright_desk", run_name="__main__")
    except SystemExit as e:
        assert e.code == 0
    assert called == [1]


def test_both_commands_are_installed():
    scripts = PYPROJECT["project"]["scripts"]
    assert scripts["castwright-booth"] == scripts["castwright-desk"] == "castwright_booth.app:main"
