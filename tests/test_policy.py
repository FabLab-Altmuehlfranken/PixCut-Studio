"""The staff settings that decide who sees what, who may log in as staff, what
needs approval, and the default cutline shape."""
import json

import pytest
from fastapi.testclient import TestClient

from pixcut_studio.config import ServerConfig, SettingsStore, StudioSettings
from pixcut_studio.printer.backend import SimulatedPrinter
from pixcut_studio.server import app as app_module
from pixcut_studio.server import auth
from pixcut_studio.server.app import create_app

PNG = (__import__("pathlib").Path(__file__).parent / "fixtures/meow-sticker.png").read_bytes()
CUT_SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="40mm" viewBox="0 0 40 40">'
           b'<rect x="8" y="8" width="24" height="24" fill="red"/>'
           b'<rect id="CutContour" x="5" y="5" width="30" height="30" fill="none" stroke="#ff00ff"/></svg>')


@pytest.fixture()
def people(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "LOGIN_DELAY_S", 0)
    app = create_app(ServerConfig(data_dir=tmp_path / "data", printer_backend="simulator"),
                     printer=SimulatedPrinter(seconds=0.1), start_worker=False)
    clients = [TestClient(app, client=(ip, 50000)) for ip in ("127.0.0.1", "192.168.1.50", "192.168.1.51")]
    with clients[0], clients[1], clients[2]:
        for c in clients:
            c.get("/api/info")
        yield clients


def configure(client, **settings):
    client.app.state.studio.settings.update(**settings)


def add(client, name="cat.png", data=PNG, folder="F"):
    res = client.post("/api/assets", files=[("files", (name, data))], data={"folder": folder, "owner": "Someone"}).json()[0]
    assert res["ok"], res
    return res["asset"]


def submit(client, asset_id):
    sheet = {"media": "sticker_4x7", "placements": [{"id": "p", "asset_id": asset_id, "x": 50, "y": 80, "width": 30}]}
    r = client.post("/api/jobs", json={"sheet": sheet, "name": "Job of Ann", "owner": "Ann", "note": "secret note"})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- approval
@pytest.mark.parametrize("approval, kiosk_status, remote_status", [
    ("all", "pending", "pending"), ("remote", "queued", "pending"), ("none", "queued", "queued")])
def test_approval(people, approval, kiosk_status, remote_status):
    kiosk, ann, _ = people
    configure(kiosk, approval=approval)
    for client, status in ((kiosk, kiosk_status), (ann, remote_status)):
        assert submit(client, add(client)["id"])["status"] == status
        assert client.get("/api/info").json()["require_approval"] is (status == "pending")


def test_old_settings_files_keep_their_approval_choice(tmp_path):
    for old, new in ((True, "all"), (False, "remote")):
        f = tmp_path / "settings.json"
        f.write_text(json.dumps({"kp": 40, "require_approval": old}))
        store = SettingsStore(f)
        assert store.get().approval == new and store.get().kp == 40
        store.update(kp=41)
        assert "require_approval" not in json.loads(f.read_text())
        assert SettingsStore(f).get().approval == new


# ---------------------------------------------------------------- visibility
def test_shared_uploads(people):
    kiosk, ann, bob = people
    private = add(ann, folder="Before")
    configure(kiosk, upload_visibility="shared")
    a = add(ann, folder="New")
    assert a["public"] and a["editable"] and a["mine"]
    assert ann.get("/api/info").json()["uploads_public"] is True
    ids = {x["id"]: x for x in bob.get("/api/assets").json()}
    assert a["id"] in ids and private["id"] not in ids  # existing images stay private
    assert ids[a["id"]]["editable"] is False and ids[a["id"]]["owner"] == ""
    assert bob.patch(f"/api/assets/{a['id']}", json={"name": "x"}).status_code == 403
    assert ann.patch(f"/api/assets/{a['id']}", json={"name": "x"}).status_code == 200
    # folders: Ann's own content only
    assert bob.patch("/api/folders", json={"old": "New", "new": "Bobs"}).status_code == 403
    assert ann.patch("/api/folders", json={"old": "New", "new": "Renamed"}).status_code == 200
    assert "Renamed" in {f["path"] for f in bob.get("/api/folders").json()}


def test_private_uploads_at_the_kiosk(people):
    kiosk, ann, _ = people
    configure(kiosk, upload_visibility="private")
    a = add(kiosk)
    assert a["public"] is False and a["editable"]
    assert ann.get("/api/assets").json() == []


def test_shared_drafts(people):
    kiosk, ann, bob = people
    d = ann.post("/api/drafts", json={"name": "Sheet", "owner": "Ann"}).json()
    assert bob.get(f"/api/drafts/{d['id']}").status_code == 404
    configure(kiosk, draft_visibility="shared")
    assert [(x["owner"], x["mine"]) for x in bob.get("/api/drafts").json()] == [("Ann", False)]
    assert bob.put(f"/api/drafts/{d['id']}", json={"version": 1, "name": "Ours"}).json()["name"] == "Ours"
    assert ann.get("/api/info").json()["names_shared"] is True


def test_shared_queue_shows_names_and_previews_but_not_notes(people):
    kiosk, ann, bob = people
    j = submit(ann, add(ann)["id"])
    assert bob.get(f"/api/jobs/{j['id']}/preview.png").status_code == 404
    configure(kiosk, queue_visibility="shared")
    seen = bob.get(f"/api/jobs/{j['id']}").json()
    assert seen["name"] == "Job of Ann" and seen["owner"] == "Ann" and seen["details"]
    assert seen["note"] == "" and seen["message"] == "" and seen["cut"] is None
    assert bob.get(f"/api/jobs/{j['id']}/preview.png").status_code == 200
    assert bob.post(f"/api/jobs/{j['id']}/cancel").status_code == 403


def test_kiosk_without_login_can_be_kept_from_private_things(people):
    kiosk, ann, _ = people
    a = add(ann)
    d = ann.post("/api/drafts", json={"name": "Sheet", "owner": "Ann"}).json()
    j = submit(ann, a["id"])
    configure(kiosk, kiosk_sees_all=False)
    assert kiosk.get(f"/api/assets/{a['id']}").status_code == 404
    assert kiosk.get("/api/drafts").json() == []
    assert kiosk.patch("/api/folders", json={"old": "F", "new": "G"}).status_code == 403
    assert kiosk.get(f"/api/jobs/{j['id']}").json()["name"] == ""
    # it still manages shared images
    shared = add(kiosk, folder="Shared")
    assert kiosk.patch(f"/api/assets/{shared['id']}", json={"name": "x"}).status_code == 200
    assert kiosk.patch("/api/folders", json={"old": "Shared", "new": "S2"}).status_code == 200
    # staff see everything while logged in
    kiosk.post("/api/admin/setup", json={"pin": "1234"})
    assert kiosk.get(f"/api/jobs/{j['id']}").json()["note"] == "secret note"
    assert kiosk.get(f"/api/jobs/{j['id']}/preview.png").status_code == 200
    assert [x["id"] for x in kiosk.get("/api/drafts").json()] == [d["id"]]
    kiosk.post("/api/admin/logout")
    assert kiosk.get("/api/drafts").json() == []


# ---------------------------------------------------------------- staff access
def test_staff_access_from_other_devices(people):
    kiosk, ann, bob = people
    configure(kiosk, staff_access="any")
    # the first PIN is still chosen at the kiosk
    assert ann.post("/api/admin/setup", json={"pin": "1234"}).status_code == 403
    assert kiosk.post("/api/admin/setup", json={"pin": "1234"}).status_code == 200
    j = submit(bob, add(bob)["id"])
    assert ann.post(f"/api/jobs/{j['id']}/approve").status_code == 401  # PIN needed
    assert ann.get("/api/info").json()["staff_host"] is True

    configure(kiosk, staff_access="listed", staff_hosts=["192.168.1.50"])
    assert bob.post("/api/admin/login", json={"pin": "1234"}).status_code == 403
    assert bob.get("/api/info").json()["staff_host"] is False
    assert ann.post("/api/admin/login", json={"pin": "1234"}).status_code == 200
    info = ann.get("/api/info").json()
    assert info["staff"] and not info["kiosk"]
    assert ann.get(f"/api/jobs/{j['id']}").json()["note"] == "secret note"  # staff see what they approve
    assert ann.get("/api/removable").status_code == 403  # kiosk hardware stays at the kiosk
    assert ann.post(f"/api/jobs/{j['id']}/approve").json()["status"] == "queued"
    # taking the access away ends the open session
    configure(kiosk, staff_access="kiosk")
    assert ann.get("/api/admin/settings").status_code == 403
    assert ann.get(f"/api/jobs/{j['id']}").json()["note"] == ""


def test_remote_pin_guessing_is_limited_across_addresses(people):
    kiosk, ann, bob = people
    kiosk.post("/api/admin/setup", json={"pin": "1234"})
    configure(kiosk, staff_access="any")
    for i in range(auth.MAX_FAILS):
        assert (ann, bob)[i % 2].post("/api/admin/login", json={"pin": "0000"}).status_code == 401
    assert ann.post("/api/admin/login", json={"pin": "1234"}).status_code == 429
    assert bob.post("/api/admin/login", json={"pin": "1234"}).status_code == 429
    assert kiosk.post("/api/admin/login", json={"pin": "1234"}).status_code == 200


def test_parallel_pin_attempts_are_all_counted():
    s = auth.StaffSessions([])
    for _ in range(auth.MAX_FAILS):
        s.begin_attempt("remote")  # none of them has been answered yet
    with pytest.raises(auth.HTTPException) as exc:
        s.begin_attempt("remote")
    assert exc.value.status_code == 429


def test_settings_api_validates_access(people):
    kiosk = people[0]
    kiosk.post("/api/admin/setup", json={"pin": "1234"})
    r = kiosk.put("/api/admin/settings", json={"staff_hosts": ["nonsense"]})
    assert r.status_code == 400 and r.json()["detail"] == "not an IP address or network: nonsense"
    r = kiosk.put("/api/admin/settings", json={"staff_hosts": [" 10.0.5.0/24 ", ""], "staff_access": "listed"})
    assert r.json()["staff_hosts"] == ["10.0.5.0/24"]
    for bad in ({"approval": "sometimes"}, {"upload_visibility": "x"}, {"default_cut_shape": "triangle"}):
        assert kiosk.put("/api/admin/settings", json=bad).status_code == 400


# ---------------------------------------------------------------- default cutline shape
def test_default_cut_shape_applies_to_new_images_only(people):
    kiosk, ann, _ = people
    old = add(ann, folder="Old")
    assert old["settings"]["cut"] == {}
    configure(kiosk, default_cut_shape="circle")
    new = add(ann, folder="New")
    assert new["settings"]["cut"] == {"shape": "circle"}

    def cut(a):
        return ann.get(f"/api/assets/{a['id']}/cutline", params={"width": 40}).json()

    x0, y0, x1, y1 = cut(new)["bounds"]
    assert x1 - x0 == pytest.approx(y1 - y0, abs=0.1)
    assert cut(old)["path"] != cut(new)["path"]
    # copies and imported drafts keep the shape they had
    assert ann.post(f"/api/assets/{old['id']}/duplicate").json()["settings"]["cut"] == {}
    # an SVG's own cut layer still wins
    assert cut(add(ann, "s.svg", CUT_SVG))["source"] == "file"
    configure(kiosk, default_cut_shape="contour")
    assert ann.get(f"/api/assets/{new['id']}").json()["settings"]["cut"] == {"shape": "circle"}


def test_defaults_are_the_restrictive_ones():
    s = StudioSettings()
    assert (s.approval, s.upload_visibility, s.draft_visibility, s.queue_visibility, s.staff_access) == \
        ("all", "kiosk", "private", "private", "kiosk")
