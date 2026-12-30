import io
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pixcut_studio.config import ServerConfig
from pixcut_studio.printer.backend import SimulatedPrinter
from pixcut_studio.server.app import create_app

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture()
def env(tmp_path):
    printer = SimulatedPrinter(seconds=0.3)
    app = create_app(ServerConfig(data_dir=tmp_path / "data", printer_backend="simulator"), printer=printer)
    local = TestClient(app, client=("127.0.0.1", 50000))
    remote = TestClient(app, client=("192.168.1.50", 50000))
    with local, remote:
        yield app, local, remote, printer


def upload(client, name="meow-sticker.png", folder="Cats"):
    data = (FIX / name).read_bytes()
    r = client.post("/api/assets", files=[("files", (name, data))], data={"folder": folder, "owner": "ann"})
    assert r.status_code == 200, r.text
    res = r.json()[0]
    assert res["ok"], res
    return res["asset"]


def test_upload_dedupe_and_folders(env):
    _, local, remote, _ = env
    a = upload(remote)
    again = upload(remote)
    assert again["id"] == a["id"]
    assert a["default_width_mm"] > 0 and a["aspect"] > 0
    assert any(f["path"] == "Cats" and f["count"] == 1 for f in remote.get("/api/folders").json())
    r = remote.post("/api/assets", files=[("files", ("evil.png", b"not an image"))])
    assert r.json()[0]["ok"] is False
    assert remote.get(f"/api/assets/{a['id']}/thumb.webp").headers["content-type"] == "image/webp"
    cut = remote.get(f"/api/assets/{a['id']}/cutline", params={"width": 40}).json()
    assert cut["path"].startswith("M") and cut["source"] == "trace"
    # rename folder moves the asset
    assert remote.patch("/api/folders", json={"old": "Cats", "new": "Animals/Cats"}).status_code == 200
    assert remote.get(f"/api/assets/{a['id']}").json()["folder"] == "Animals/Cats"


def test_settings_change_and_preview(env):
    _, _, remote, _ = env
    a = upload(remote)
    settings = a["settings"]
    settings["cut"] = {"shape": "circle", "offset_mm": 3}
    prev = remote.post(f"/api/assets/{a['id']}/preview/cutline", json={"settings": settings}).json()
    assert prev["path"]
    r = remote.patch(f"/api/assets/{a['id']}", json={"settings": settings})
    assert r.status_code == 200 and r.json()["revision"] == 2
    bad = dict(settings, cut={"shape": "triangle"})
    assert remote.patch(f"/api/assets/{a['id']}", json={"settings": bad}).status_code == 400


def make_sheet(asset_id, n=4, width=35):
    return {
        "media": "sticker_4x7",
        "placements": [
            {"id": f"p{i}", "asset_id": asset_id, "x": 50, "y": 50, "width": width, "rotation": 0}
            for i in range(n)
        ],
    }


def test_arrange_resolves_overlaps(env):
    _, _, remote, _ = env
    a = upload(remote)
    sheet = make_sheet(a["id"])
    issues = remote.post("/api/sheet/check", json={"sheet": sheet}).json()["issues"]
    assert any(i["code"] == "overlap" for i in issues)
    res = remote.post("/api/sheet/arrange", json={"sheet": sheet, "time_budget_s": 1}).json()
    assert res["placed"] == 4 and not res["unplaced"]
    issues = remote.post("/api/sheet/check", json={"sheet": res["sheet"]}).json()["issues"]
    assert not [i for i in issues if i["code"] in ("overlap", "too_close", "out_of_bounds")], issues
    fill = remote.post("/api/sheet/arrange", json={"sheet": res["sheet"], "mode": "fill", "time_budget_s": 1}).json()
    assert fill["added"] > 0


def test_staff_gate(env):
    _, local, remote, _ = env
    a = upload(remote)
    sheet = remote.post("/api/sheet/arrange", json={"sheet": make_sheet(a["id"], 2), "time_budget_s": 1}).json()["sheet"]
    job = remote.post("/api/jobs", json={"sheet": sheet, "name": "test", "owner": "bob"}).json()
    assert job["status"] == "pending"

    # remote clients can never become staff, even with the right PIN
    assert remote.post("/api/admin/setup", json={"pin": "1234"}).status_code == 403
    assert remote.post(f"/api/jobs/{job['id']}/approve").status_code == 403
    # proxy headers are ignored
    assert remote.post("/api/admin/setup", json={"pin": "1234"}, headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403

    # local but not logged in
    assert local.post(f"/api/jobs/{job['id']}/approve").status_code == 401
    assert local.post("/api/admin/setup", json={"pin": "1234"}).status_code == 200
    assert local.post("/api/admin/setup", json={"pin": "9999"}).status_code == 409
    local.post("/api/admin/logout")
    assert local.post("/api/admin/login", json={"pin": "0000"}).status_code == 401
    assert local.post("/api/admin/login", json={"pin": "1234"}).status_code == 200
    assert local.get("/api/info").json()["staff"] is True
    # a cookie stolen to a remote host is useless
    remote.cookies.update(local.cookies)
    assert remote.post(f"/api/jobs/{job['id']}/approve").status_code == 403
    remote.cookies.clear()

    # submitter may cancel their own pending job, others may not
    assert remote.post(f"/api/jobs/{job['id']}/cancel", params={"owner": "eve"}).status_code == 403


def test_job_lifecycle_prints_serially(env):
    _, local, remote, printer = env
    a = upload(remote)
    sheet = remote.post("/api/sheet/arrange", json={"sheet": make_sheet(a["id"], 3), "time_budget_s": 1}).json()["sheet"]
    j1 = remote.post("/api/jobs", json={"sheet": sheet, "name": "one", "owner": "bob"}).json()
    j2 = remote.post("/api/jobs", json={"sheet": sheet, "name": "two", "owner": "bob"}).json()
    assert remote.get(f"/api/jobs/{j1['id']}/preview.png").status_code == 200
    assert remote.get(f"/api/jobs/{j1['id']}/files/cut.plt").status_code == 403

    local.post("/api/admin/setup", json={"pin": "1234"})
    assert local.get(f"/api/jobs/{j1['id']}/files/cut.plt").text.startswith("IN VER0.1.0 KP42")
    for j in (j1, j2):
        assert local.post(f"/api/jobs/{j['id']}/approve").json()["status"] in ("queued", "printing")
    deadline = time.time() + 10
    while time.time() < deadline:
        # one request = one consistent snapshot of both jobs
        by_id = {j["id"]: j["status"] for j in remote.get("/api/jobs").json()}
        states = [by_id[j["id"]] for j in (j1, j2)]
        assert states.count("printing") <= 1
        if states == ["done", "done"]:
            break
        time.sleep(0.05)
    assert states == ["done", "done"]
    assert len(printer.jobs) == 2
    assert printer.jobs[0]["jpg_size"] == (1216, 2128)  # registration padding applied
    assert printer.jobs[0]["plt"].startswith("IN VER0.1.0")


def test_job_refused_when_out_of_bounds(env):
    _, _, remote, _ = env
    a = upload(remote)
    sheet = make_sheet(a["id"], 1)
    sheet["placements"][0]["x"] = 2  # hangs off the left edge
    r = remote.post("/api/jobs", json={"sheet": sheet, "name": "bad"})
    assert r.status_code == 422 and "edge" in r.json()["detail"]


def test_failed_job_retry(env):
    _, local, remote, printer = env
    a = upload(remote)
    sheet = remote.post("/api/sheet/arrange", json={"sheet": make_sheet(a["id"], 1), "time_budget_s": 1}).json()["sheet"]
    printer.fail_next = True
    j = remote.post("/api/jobs", json={"sheet": sheet}).json()
    local.post("/api/admin/setup", json={"pin": "1234"})
    local.post(f"/api/jobs/{j['id']}/approve")
    for _ in range(200):
        st = remote.get(f"/api/jobs/{j['id']}").json()
        if st["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert st["status"] == "failed" and "jam" in st["message"]
    assert local.post(f"/api/jobs/{j['id']}/retry").status_code == 200
    for _ in range(200):
        if remote.get(f"/api/jobs/{j['id']}").json()["status"] == "done":
            break
        time.sleep(0.05)
    assert remote.get(f"/api/jobs/{j['id']}").json()["status"] == "done"


def test_draft_versioning_and_export_import(env, tmp_path):
    _, _, remote, _ = env
    a = upload(remote)
    d = remote.post("/api/drafts", json={"name": "Mine", "owner": "ann", "sheet": make_sheet(a["id"], 2)}).json()
    up = remote.put(f"/api/drafts/{d['id']}", json={"version": d["version"], "name": "Renamed"})
    assert up.status_code == 200 and up.json()["version"] == 2
    stale = remote.put(f"/api/drafts/{d['id']}", json={"version": 1, "name": "Lost update"})
    assert stale.status_code == 409 and stale.json()["current"]["name"] == "Renamed"

    blob = remote.get(f"/api/drafts/{d['id']}/export").content
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        assert "pixcut.json" in z.namelist()
    imp = remote.post("/api/drafts/import", files={"file": ("x.pixcut", blob)}, data={"owner": "zoe"}).json()
    assert len(imp["sheet"]["placements"]) == 2
    # identical image + settings is reused instead of duplicated
    assert imp["sheet"]["placements"][0]["asset_id"] == a["id"]

    assert remote.delete(f"/api/assets/{a['id']}").status_code == 409  # in use
    assert remote.delete(f"/api/assets/{a['id']}", params={"force": True}).status_code == 200


def test_names_of_copies_and_imports_follow_the_ui_language(env):
    _, _, remote, _ = env
    a = upload(remote)
    d = remote.post("/api/drafts", json={"name": "Bogen", "sheet": make_sheet(a["id"], 1)}).json()
    blob = remote.get(f"/api/drafts/{d['id']}/export").content
    for path, name in ((f"/api/drafts/{d['id']}", d["name"]), (f"/api/assets/{a['id']}", a["name"])):
        assert remote.post(f"{path}/duplicate").json()["name"] == f"{name} copy"
        assert remote.post(f"{path}/duplicate", params={"copy_label": "Kopie"}).json()["name"] == f"{name} Kopie"
        assert remote.post(f"{path}/duplicate", params={"copy_label": "a/b"}).status_code == 422
    for x in remote.get("/api/assets").json():
        remote.delete(f"/api/assets/{x['id']}", params={"force": True})
    remote.post("/api/drafts/import", files={"file": ("x.pixcut", blob)}, data={"folder_label": "Importiert"})
    assert [x["folder"] for x in remote.get("/api/assets", params={"recursive": True}).json()] == ["Importiert/Bogen"]


def test_svg_with_cut_layer(env):
    _, _, remote, _ = env
    svg = b"""<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="20mm" viewBox="0 0 40 20">
      <rect x="5" y="5" width="30" height="10" fill="#0a0"/>
      <g id="cut"><rect x="2" y="2" width="36" height="16" rx="3" fill="none" stroke="#f0f"/></g></svg>"""
    r = remote.post("/api/assets", files=[("files", ("logo.svg", svg))]).json()[0]
    assert r["ok"], r
    a = r["asset"]
    assert a["kind"] == "svg" and a["file_cut"] and abs(a["natural_width_mm"] - 40) < 0.01
    cut = remote.get(f"/api/assets/{a['id']}/cutline", params={"width": 40}).json()
    assert cut["source"] == "file"
    assert abs(cut["bounds"][0] - 2) < 0.1 and abs(cut["bounds"][2] - 38) < 0.1


def test_attach_cutfile_to_raster(env):
    _, _, remote, _ = env
    r = remote.post("/api/assets", files=[("files", ("meow.jpg", (FIX / "meow.jpg").read_bytes()))]).json()[0]
    a = r["asset"]
    up = remote.post(f"/api/assets/{a['id']}/cutfile", files={"file": ("meow.svg", (FIX / "meow.svg").read_bytes())})
    assert up.status_code == 200, up.text
    assert up.json()["file_cut"]
    cut = remote.get(f"/api/assets/{a['id']}/cutline", params={"width": 101.6}).json()
    assert cut["source"] == "file" and cut["path"].count("M") == 2  # two cats


def test_border_scales_with_size_and_warns_when_thin(env):
    _, _, remote, _ = env
    a = upload(remote)
    ref = a["default_width_mm"]
    big = remote.get(f"/api/assets/{a['id']}/cutline", params={"width": ref * 2}).json()["bounds"]
    small = remote.get(f"/api/assets/{a['id']}/cutline", params={"width": ref / 2}).json()["bounds"]
    # the outline (border included) scales with the sticker
    assert (big[2] - big[0]) / (small[2] - small[0]) == pytest.approx(4.0, rel=0.03)
    ok = make_sheet(a["id"], n=1, width=ref)
    ok["placements"][0].update(x=50, y=80)
    codes = [i["code"] for i in remote.post("/api/sheet/check", json={"sheet": ok}).json()["issues"]]
    assert "thin_border" not in codes
    tiny = make_sheet(a["id"], n=1, width=ref / 3)  # 1 mm border -> 0.33 mm
    tiny["placements"][0].update(x=50, y=80)
    issues = remote.post("/api/sheet/check", json={"sheet": tiny}).json()["issues"]
    assert any(i["code"] == "thin_border" for i in issues)


def test_sheet_sticker_size_limits_are_checked(env):
    _, _, remote, _ = env
    a = upload(remote)
    aspect = a["aspect"]
    sheet = make_sheet(a["id"], n=1, width=40)
    sheet["placements"][0].update(x=50, y=80)
    sheet["sticker_max_width_mm"] = 30
    issues = remote.post("/api/sheet/check", json={"sheet": sheet}).json()["issues"]
    assert any(i["code"] == "too_large" and i["placements"] == ["p0"] for i in issues)
    # height limit only: a sticker whose height fits is fine
    sheet["sticker_max_width_mm"] = None
    sheet["sticker_max_height_mm"] = 40 * aspect + 1
    codes = [i["code"] for i in remote.post("/api/sheet/check", json={"sheet": sheet}).json()["issues"]]
    assert "too_large" not in codes
    # both: must fit inside both
    sheet["sticker_max_width_mm"] = 39
    codes = [i["code"] for i in remote.post("/api/sheet/check", json={"sheet": sheet}).json()["issues"]]
    assert "too_large" in codes
    bad = dict(sheet, sticker_max_width_mm=-5)
    assert remote.post("/api/sheet/check", json={"sheet": bad}).status_code == 422


# ---------------------------------------------------------------------------
# Ownership and privacy
# ---------------------------------------------------------------------------

@pytest.fixture()
def people(tmp_path):
    """The kiosk plus two separate browsers on other devices."""
    printer = SimulatedPrinter(seconds=0.2)
    app = create_app(ServerConfig(data_dir=tmp_path / "data", printer_backend="simulator"), printer=printer)
    kiosk = TestClient(app, client=("127.0.0.1", 50000))
    ann = TestClient(app, client=("192.168.1.50", 50000))
    bob = TestClient(app, client=("192.168.1.51", 50001))
    with kiosk, ann, bob:
        for c in (kiosk, ann, bob):
            assert c.get("/api/info").status_code == 200  # receives its owner key
        assert ann.cookies.get("pixcut_id") != bob.cookies.get("pixcut_id")
        yield kiosk, ann, bob


def upload_as(client, name, owner, folder="Mine"):
    data = (FIX / name).read_bytes()
    r = client.post("/api/assets", files=[("files", (name, data))], data={"folder": folder, "owner": owner})
    res = r.json()[0]
    assert res["ok"], res
    return res["asset"]


def test_remote_uploads_are_private_kiosk_uploads_public(people):
    kiosk, ann, bob = people
    mine = upload_as(ann, "meow-sticker.png", "Ann Secret")
    shared = upload_as(kiosk, "meow-sticker.png", "Staff", folder="Shared")
    assert mine["public"] is False and mine["mine"] and mine["editable"]
    assert shared["public"] is True

    bob_ids = {a["id"] for a in bob.get("/api/assets").json()}
    assert shared["id"] in bob_ids and mine["id"] not in bob_ids
    assert {a["id"] for a in kiosk.get("/api/assets").json()} >= {mine["id"], shared["id"]}
    # every route that takes an id refuses Bob, as if the image didn't exist
    aid = mine["id"]
    for path in ["", "/thumb.webp", "/preview.webp", "/source.webp", "/original", "/usage", "/cutline?width=30"]:
        assert bob.get(f"/api/assets/{aid}{path}").status_code == 404, path
    assert bob.patch(f"/api/assets/{aid}", json={"name": "x"}).status_code == 404
    assert bob.delete(f"/api/assets/{aid}").status_code == 404
    assert bob.post(f"/api/assets/{aid}/duplicate").status_code == 404
    assert bob.post(f"/api/assets/{aid}/preview/cutline", json={"settings": mine["settings"]}).status_code == 404
    # nor through a sheet
    sheet = make_sheet(aid, 1)
    assert bob.post("/api/sheet/render", json={"sheet": sheet}).status_code in (200, 422)
    issues = bob.post("/api/sheet/check", json={"sheet": sheet}).json()["issues"]
    assert any(i["code"] == "missing_asset" for i in issues)
    assert bob.post("/api/jobs", json={"sheet": sheet}).status_code == 422
    # Bob uploading the same file gets his own copy, never Ann's
    bobs = upload_as(bob, "meow-sticker.png", "Bob", folder="Mine")
    assert bobs["id"] != aid
    # Bob may use the shared image but not change it; a duplicate is his
    assert bob.patch(f"/api/assets/{shared['id']}", json={"name": "x"}).status_code == 403
    dup = bob.post(f"/api/assets/{shared['id']}/duplicate").json()
    assert dup["public"] is False and dup["mine"]
    # only the kiosk can share an image with everyone
    assert ann.patch(f"/api/assets/{aid}", json={"public": True}).status_code == 403
    assert kiosk.patch(f"/api/assets/{aid}", json={"public": True}).json()["public"] is True
    assert aid in {a["id"] for a in bob.get("/api/assets").json()}


def test_folders_and_counts_only_show_what_you_may_see(people):
    kiosk, ann, bob = people
    upload_as(ann, "meow-sticker.png", "Ann", folder="Ann Private Stuff")
    assert ann.post("/api/folders", json={"path": "Ann Empty"}).status_code == 200
    bob_folders = {f["path"] for f in bob.get("/api/folders").json()}
    assert not any(p.startswith("Ann") for p in bob_folders)
    assert {"Ann Private Stuff", "Ann Empty"} <= {f["path"] for f in ann.get("/api/folders").json()}
    assert bob.patch("/api/folders", json={"old": "Ann Empty", "new": "Bob"}).status_code == 403
    assert bob.delete("/api/folders", params={"path": "Ann Empty"}).status_code == 403


def test_drafts_are_private_and_all_drafts_kiosk_only(people):
    kiosk, ann, bob = people
    d = ann.post("/api/drafts", json={"name": "Ann's sheet", "owner": "Ann Secret"}).json()
    assert d["mine"] and "owner_key" not in d
    assert bob.get("/api/drafts").json() == []
    assert [x["id"] for x in ann.get("/api/drafts").json()] == [d["id"]]
    for method, path in [("get", ""), ("get", "/export"), ("delete", ""), ("post", "/duplicate")]:
        assert getattr(bob, method)(f"/api/drafts/{d['id']}{path}").status_code == 404, path
    assert bob.put(f"/api/drafts/{d['id']}", json={"version": 1, "name": "x"}).status_code == 404
    # the kiosk sees every draft, with names
    all_drafts = kiosk.get("/api/drafts").json()
    assert [(x["id"], x["owner"]) for x in all_drafts] == [(d["id"], "Ann Secret")]
    assert kiosk.get("/api/drafts", params={"mine": True}).json() == []
    # importing at a remote device makes the images private to the importer
    a = upload_as(ann, "meow-sticker.png", "Ann")
    d2 = ann.post("/api/drafts", json={"name": "with image", "sheet": make_sheet(a["id"], 1)}).json()
    blob = ann.get(f"/api/drafts/{d2['id']}/export").content
    imp = bob.post("/api/drafts/import", files={"file": ("x.pixcut", blob)}).json()
    new_id = imp["sheet"]["placements"][0]["asset_id"]
    assert new_id != a["id"]  # Ann's private image is not reused for Bob
    assert bob.get(f"/api/assets/{new_id}").json()["mine"] is True


def test_no_other_users_names_are_visible_remotely(people):
    kiosk, ann, bob = people
    a = upload_as(ann, "meow-sticker.png", "Ann Secret")
    sheet = ann.post("/api/sheet/arrange", json={"sheet": make_sheet(a["id"], 1), "time_budget_s": 0.5}).json()["sheet"]
    ann.post("/api/drafts", json={"name": "Ann's draft", "owner": "Ann Secret", "sheet": sheet})
    job = ann.post("/api/jobs", json={"sheet": sheet, "name": "Ann's job", "owner": "Ann Secret",
                                     "note": "for Ann"}).json()
    assert job["mine"] and job["owner"] == "Ann Secret"
    upload_as(kiosk, "meow-sticker.png", "Staff Person", folder="Shared")
    # Bob sees the job in the queue, but nothing that identifies Ann
    seen = [bob.get(p).text for p in ["/api/jobs", f"/api/jobs/{job['id']}", "/api/assets", "/api/drafts",
                                      "/api/folders", "/api/info"]]
    for text in seen:
        assert "Ann" not in text and "Staff Person" not in text
    assert bob.get(f"/api/jobs/{job['id']}/preview.png").status_code == 404
    # only the submitting browser (or staff) can cancel, whatever name is given
    assert bob.post(f"/api/jobs/{job['id']}/cancel", params={"owner": "Ann Secret"}).status_code == 403
    assert ann.post(f"/api/jobs/{job['id']}/cancel").status_code == 200
    # the kiosk sees names (staff need them to approve)
    assert "Ann Secret" in kiosk.get("/api/jobs").text


def test_owner_key_cookie_is_httponly_and_validated(people):
    kiosk, ann, bob = people
    c = TestClient(kiosk.app, client=("192.168.1.60", 50000))
    r = c.get("/api/info")
    cookie = r.headers["set-cookie"]
    assert "pixcut_id=" in cookie and "HttpOnly" in cookie
    # a malformed key is replaced, never used
    c.cookies.set("pixcut_id", "' OR 1=1 --")
    assert "pixcut_id=" in c.get("/api/info").headers.get("set-cookie", "")


def test_renaming_a_private_folder_keeps_new_parents_private(people):
    kiosk, ann, bob = people
    upload_as(ann, "meow-sticker.png", "Ann", folder="Cats")
    assert ann.patch("/api/folders", json={"old": "Cats", "new": "Ann Secret/Cats"}).status_code == 200
    assert {"Ann Secret", "Ann Secret/Cats"} <= {f["path"] for f in ann.get("/api/folders").json()}
    assert not any(f["path"].startswith("Ann") for f in bob.get("/api/folders").json())


def test_rejection_reason_only_reaches_the_submitter(people):
    kiosk, ann, bob = people
    a = upload_as(ann, "meow-sticker.png", "Ann")
    sheet = ann.post("/api/sheet/arrange", json={"sheet": make_sheet(a["id"], 1), "time_budget_s": 0.5}).json()["sheet"]
    job = ann.post("/api/jobs", json={"sheet": sheet, "name": "x"}).json()
    kiosk.post("/api/admin/setup", json={"pin": "1234"})
    assert kiosk.post(f"/api/jobs/{job['id']}/reject", json={"reason": "Ann, too blurry"}).status_code == 200
    assert ann.get(f"/api/jobs/{job['id']}").json()["message"] == "Ann, too blurry"
    assert bob.get(f"/api/jobs/{job['id']}").json()["message"] == ""


def test_cached_requests_do_not_wait_for_busy_cpu(people):
    import threading

    from pixcut_studio.cpu import CPU

    kiosk, ann, bob = people
    a = upload_as(ann, "meow-sticker.png", "Ann")
    assert ann.get(f"/api/assets/{a['id']}/thumb.webp").status_code == 200  # now cached
    assert ann.get(f"/api/assets/{a['id']}/cutline", params={"width": 40}).status_code == 200
    release = threading.Event()
    holders = [threading.Thread(target=lambda: CPU.run(release.wait)) for _ in range(CPU.workers)]
    for t in holders:
        t.start()
    try:
        time.sleep(0.1)
        assert CPU.status()["busy"] == CPU.workers
        t0 = time.time()
        assert ann.get(f"/api/assets/{a['id']}/thumb.webp").status_code == 200
        assert ann.get(f"/api/assets/{a['id']}/cutline", params={"width": 40}).status_code == 200
        assert ann.get("/api/info").status_code == 200
        assert ann.get("/api/drafts").status_code == 200
        assert time.time() - t0 < 1.0
    finally:
        release.set()
        for t in holders:
            t.join(5)


def test_info_names_license_and_source(env):
    _, local, remote, _ = env
    info = remote.get("/api/info").json()
    assert info["license"] == "AGPL-3.0-or-later"
    assert info["source_url"] == "https://github.com/FabLab-Altmuehlfranken/PixCut-Studio"


def _shutdown_during_print(tmp_path, print_s, wait_s):
    printer = SimulatedPrinter(seconds=print_s)
    cfg = ServerConfig(data_dir=tmp_path / "data", printer_backend="simulator", shutdown_print_wait_s=wait_s)
    app = create_app(cfg, printer=printer)
    local = TestClient(app, client=("127.0.0.1", 50000))
    with local:
        a = upload(local)
        sheet = local.post("/api/sheet/arrange", json={"sheet": make_sheet(a["id"], 1), "time_budget_s": 0.5}).json()["sheet"]
        job = local.post("/api/jobs", json={"sheet": sheet, "name": "x"}).json()
        local.post("/api/admin/setup", json={"pin": "1234"})
        assert local.post(f"/api/jobs/{job['id']}/approve").status_code == 200
        end = time.time() + 10
        while local.get(f"/api/jobs/{job['id']}").json()["status"] != "printing" and time.time() < end:
            time.sleep(0.05)
    # leaving the client ran the app's shutdown
    return app.state.studio.jobs.get(job["id"])["status"]


def test_shutdown_waits_for_the_running_print(tmp_path):
    # longer than the old fixed 10 s wait
    assert _shutdown_during_print(tmp_path, print_s=11.0, wait_s=60) == "done"


def test_shutdown_wait_is_configurable(tmp_path):
    assert _shutdown_during_print(tmp_path, print_s=3.0, wait_s=0) == "printing"


def test_staff_session_expires_unless_used(env, monkeypatch):
    from pixcut_studio.server import auth
    local = env[1]
    assert local.post("/api/admin/setup", json={"pin": "1234"}).status_code == 200
    clock = [time.time()]
    monkeypatch.setattr(auth, "_now", lambda: clock[0])
    # status polls don't keep the session alive ...
    for _ in range(4):
        clock[0] += auth.SESSION_TTL_S / 4 - 1
        assert local.get("/api/info").json()["staff"] is True
    clock[0] += 10
    assert local.get("/api/info").json()["staff"] is False
    assert local.get("/api/admin/settings").status_code == 401
    # ... staff actions do
    assert local.post("/api/admin/login", json={"pin": "1234"}).status_code == 200
    for _ in range(4):
        clock[0] += auth.SESSION_TTL_S - 5
        assert local.get("/api/admin/settings").status_code == 200
    assert local.post("/api/admin/logout").status_code == 200
    assert local.get("/api/info").json()["staff"] is False
