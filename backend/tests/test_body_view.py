"""
GET /shopify/body: the four numbers My Style's 3D body is drawn from, given only
to the customer they belong to. The drawing itself happens in her browser
(shopify/theme/assets/mystyle-body.js), so nothing about it reaches the engine.
"""

import main
from py_src.constants import STANDARD_SIZE_CHART
from py_src.modules.m2_sizing_integration import Measurements
from tests.test_shopify_store import LAUNCH, PRODUCTS, build_profile, client, configured, headers  # noqa: F401

FIELDS = ("bust", "waist", "hips", "height")


def her_body(client, customer):
    r = client.get("/shopify/body", headers=headers(customer))
    assert r.status_code == 200, r.text
    return r.json()["body"]


def start(client, customer):
    h = headers(customer)
    r = client.post("/shopify/session", json={"photo_consent": True, "measurement_consent": True}, headers=h)
    return h, r.json()["session_id"]


class TestWhoMaySeeThem:
    def test_signing_in_is_required(self, client):
        assert client.get("/shopify/body").status_code == 401
        assert client.get("/shopify/body", headers={"X-MyStyle-Customer": "garbage"}).status_code == 401

    def test_nothing_until_her_profile_is_finished(self, client):
        assert her_body(client, "7020") is None
        h, session_id = start(client, "7020")
        client.post("/shopify/measurements", json={"session_id": session_id, "bust": 92, "waist": 74, "hips": 99, "height": 165}, headers=h)
        assert her_body(client, "7020") is None

    def test_each_customer_gets_only_her_own(self, client):
        build_profile(client, "7021", size="S")
        build_profile(client, "7022", size="XL")
        for customer, size in (("7021", "S"), ("7022", "XL")):
            body = her_body(client, customer)
            assert set(body) == set(FIELDS)
            for f in ("bust", "waist", "hips"):
                assert body[f] == STANDARD_SIZE_CHART[size][f]

    def test_deleting_her_profile_removes_them(self, client):
        build_profile(client, "7023")
        assert client.delete("/shopify/profile", headers=headers("7023")).status_code == 200
        assert her_body(client, "7023") is None

    def test_the_profile_page_still_carries_no_measurements(self, client):
        _, profile = build_profile(client, "7024")
        shown = str({k: v for k, v in profile.items() if k != "profile_token"})
        assert "body_measurements" not in shown


class TestWhichNumbers:
    def test_the_ones_she_confirmed_not_the_photos_first_guess(self, client, monkeypatch):
        monkeypatch.setattr(main.intake_orchestrator.sizing, "extract_from_image", lambda **_: Measurements(
            bust=92.0, waist=74.0, hips=99.0, height=165.0, shoulder=33.0, provider="mediapipe_pose", provider_version="test"))
        h, session_id = start(client, "7030")
        jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 2000 + b"\xff\xd9"
        r = client.post("/intake/photo-measure", headers=h, files={"photo": ("me.jpg", jpeg, "image/jpeg")},
                        data={"session_id": session_id, "height_cm": "165", "usual_top_size": "S", "usual_bottom_size": "S"})
        assert r.status_code == 200, r.text
        confirmed = {"bust": 92.0, "waist": 71.0, "hips": 99.0, "height": 166.0}
        assert client.post("/shopify/measurements", json={"session_id": session_id, **confirmed}, headers=h).status_code == 200
        assert client.post("/shopify/preferences", headers=h, json={
            "session_id": session_id, "preferred_colors": [], "preferred_silhouettes": [], "occasions": [],
            "products": PRODUCTS, "launch": LAUNCH}).status_code == 200
        assert her_body(client, "7030") == confirmed

    def test_her_latest_finished_profile(self, client):
        build_profile(client, "7031", size="S")
        build_profile(client, "7031", size="L")
        assert her_body(client, "7031")["waist"] == STANDARD_SIZE_CHART["L"]["waist"]

    def test_they_come_back_with_the_encrypted_backup(self, client):
        _, profile = build_profile(client, "7032")
        before = her_body(client, "7032")
        h = headers("7032")
        assert client.delete("/shopify/profile", headers=h).status_code == 200
        r = client.post("/shopify/restore", headers=h, json={"profile_token": profile["profile_token"], "products": PRODUCTS, "launch": LAUNCH})
        assert r.status_code == 200, r.text
        assert her_body(client, "7032") == before
