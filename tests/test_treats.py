"""The treat menu panel (booth#93), against a fake engine speaking castwright#442's wire
format: loading the menu, editing treats, checking before sending, saving, and the relay's
answer."""

import base64

import pytest

from castwright_booth.panels import TreatsPanel
from castwright_booth.panels.treats import item_text, picture, problems, relay_text, slug
from test_panels import HELLO, Rig

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
MENU = {
    "title": "Treats for IamMrCupp",
    "inbox": "treats@example.com",
    "apps": [{"app": "doordash", "gift_card_url": "https://example.com/dd"}],
    "items": [
        {"id": "iced-latte-corner-coffee", "app": "doordash", "restaurant": "Corner Coffee",
         "name": "Iced latte", "price_cents": 900},
    ],
}  # fmt: skip


def with_relay(**relay):
    h = dict(HELLO)
    status = dict(h.get("status") or {})
    status["platforms"] = dict(status.get("platforms") or {}, relay=relay)
    h["status"] = status
    return h


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def panel(rig):
    p = rig.start(TreatsPanel(), with_relay(state="live", signed_in=True, menu="saved"))
    p.tabs.setCurrentIndex(1)
    rig.reply("treats.menu.get", {"menu": MENU})
    return p


def test_words_and_checks():
    assert slug("Iced Latte — Corner Coffee!") == "iced-latte-corner-coffee"
    assert item_text(MENU["items"][0]) == "Iced latte · Corner Coffee (DoorDash) · about $9"
    assert problems(MENU) == []
    bad = dict(MENU, inbox="nope", apps=[{"app": "doordash", "gift_card_url": "http://x"}])
    bad["items"] = [*MENU["items"], dict(MENU["items"][0], app="grubhub")]
    said = " ".join(problems(bad))
    assert "email address" in said and "https://" in said and "Grubhub" in said
    assert relay_text({"state": "live", "menu": "saved"})[0] == "The public page is up to date."
    text, key = relay_text({"state": "live", "menu": "refused", "menu_error": "inbox isn't"})
    assert "refused" in text and key == "danger"
    assert "offline" in relay_text({"state": "offline"})[0]
    assert "off on this engine" in relay_text({"disabled": True})[0]


def test_pictures_pass_through_or_are_refused(qtbot):
    got = picture(PNG)
    assert got == {"type": "image/png", "data": base64.b64encode(PNG).decode()}
    assert picture(b"not a picture at all") is None


def test_the_menu_loads_into_the_editor(panel):
    assert panel.title.text() == "Treats for IamMrCupp"
    assert panel.inbox.text() == "treats@example.com"
    assert panel.links["doordash"].text() == "https://example.com/dd"
    assert panel.links["grubhub"].text() == ""
    assert panel.list.count() == 1
    assert panel.relay.text() == "The public page is up to date."
    assert panel.save.isEnabled() and panel.save.text() == "Save menu"


def test_adding_a_treat_and_saving_sends_the_menu(panel, rig, tmp_path):
    pic = tmp_path / "latte.png"
    pic.write_bytes(PNG)
    panel.pick_file = lambda: str(pic)
    panel.add.click()
    assert panel.form.isVisible()
    panel.form.app.setCurrentIndex(panel.form.app.findData("doordash"))
    panel.form.restaurant.setText("Taco Spot")
    panel.form.name.setText("Burrito")
    panel.form.price.setValue(14.5)
    panel.form.pic_choose.click()
    panel.form.done.click()
    assert not panel.form.isVisible()
    assert panel.list.count() == 2
    assert panel.save.text() == "Save menu*"
    panel.save.click()
    sent = rig.calls("treats.menu.set")[-1]["params"]["menu"]
    assert sent["apps"] == MENU["apps"], "only apps with a link go out"
    new = sent["items"][1]
    image = {"type": "image/png", "data": base64.b64encode(PNG).decode()}
    assert new == {"id": "burrito-taco-spot", "app": "doordash", "restaurant": "Taco Spot",
                   "name": "Burrito", "price_cents": 1450, "image": image}  # fmt: skip
    rig.reply("treats.menu.set", {"menu": sent})
    assert panel.save.text() == "Save menu"


def test_a_treat_on_an_app_without_a_link_is_caught_before_sending(panel, rig):
    panel.add.click()
    panel.form.app.setCurrentIndex(panel.form.app.findData("grubhub"))
    panel.form.restaurant.setText("Noodle Bar")
    panel.form.name.setText("Ramen")
    panel.form.done.click()
    panel.save.click()
    assert rig.calls("treats.menu.set") == []
    assert "Grubhub" in panel.error.text()
    panel.links["grubhub"].setText("https://example.com/gh")
    panel.save.click()
    assert len(rig.calls("treats.menu.set")) == 1


def test_a_treat_needs_a_name_and_a_restaurant(panel):
    panel.add.click()
    panel.form.name.setText("Fries")
    panel.form.done.click()
    assert panel.form.isVisible()
    assert "restaurant" in panel.form.error.text()


def test_edit_keeps_the_id_and_remove_and_reorder_work(panel):
    panel.list.setCurrentRow(0)
    panel.edit()
    panel.form.name.setText("Hot latte")
    panel.form.done.click()
    assert panel.items[0]["id"] == "iced-latte-corner-coffee"
    assert panel.items[0]["name"] == "Hot latte"
    panel.put_item(None, {"app": "doordash", "restaurant": "Corner Coffee", "name": "Hot latte"})
    assert panel.items[1]["id"] == "hot-latte-corner-coffee"
    panel.list.setCurrentRow(1)
    panel.up.click()
    assert [i["name"] for i in panel.items] == ["Hot latte", "Hot latte"]
    assert panel.items[0]["id"] == "hot-latte-corner-coffee"
    panel.remove.click()
    assert len(panel.items) == 1


def test_the_relays_refusal_shows(panel, rig):
    relay = {"state": "live", "menu": "refused", "menu_error": "a picture is over 512 KiB"}
    rig.send({"event": "status", "data": {"platforms": {"relay": relay}}})
    assert "a picture is over 512 KiB" in panel.relay.text()


def test_an_engine_without_the_menu_says_so(rig):
    p = rig.start(TreatsPanel())
    rig.reply("treats.menu.get", error="unknown method `treats.menu.get`", code=404)
    assert "keeps no treat menu" in p.heading.text()
    assert not p.save.isEnabled() and not p.add.isEnabled()
