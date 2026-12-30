"""Several printers sharing the queue: who gets which job, and how printers are recognised."""
import json
import re
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from pixcut_studio.config import CutPreset, ServerConfig, SettingsStore
from pixcut_studio.db import Database
from pixcut_studio.jobs import with_pressure
from pixcut_studio.printer import transport
from pixcut_studio.printer.backend import SimulatedPrinter
from pixcut_studio.printer.pool import FixedPrinters, Found, Printer, PrinterError, PrinterPool, choose
from pixcut_studio.server.app import create_app

FIX = Path(__file__).parent / "fixtures"
STICKER, PHOTO = "sticker_4x7", "photo_4x6"


# --- who gets a job --------------------------------------------------------------

def printer(id, priority=1, last=0.0, material="auto", code=None):
    return Printer(id, id, material, priority, True, last, status={"connected": True, "state": "ready", "media_size": code})


def test_highest_priority_first_then_longest_without_a_job():
    a, b, c = printer("a", 1, 5), printer("b", 1, 3), printer("c", 2, 9)
    assert choose([a, b, c], STICKER) is c
    assert choose([a, b], STICKER) is b  # c is busy: falls through to the others, in turns
    assert choose([], STICKER) is None


def test_paper():
    assert printer("a", material=PHOTO).accepts(PHOTO) and not printer("a", material=PHOTO).accepts(STICKER)
    # reported by the printer
    assert printer("a", code=5013).paper == STICKER and printer("a", code="5012").paper == PHOTO
    # a code that says nothing about the loaded paper, or none: gets everything
    assert printer("a", code=5009).paper is None and printer("a").accepts(PHOTO)
    # what staff chose beats what the printer reports
    assert printer("a", material=PHOTO, code=5013).paper == PHOTO
    assert printer("a", material="any", code=5013).accepts(PHOTO)


# --- the whole queue ---------------------------------------------------------------

class Kiosk:
    def __init__(self, tmp_path, printers, **cfg):
        self.sims = printers
        self.app = create_app(ServerConfig(data_dir=tmp_path / "data", printer_backend="simulator", **cfg), printers=printers)
        self.studio = self.app.state.studio
        self.studio.jobs.POLL_S = 0.05
        self.studio.printers.SCAN_S = 0
        self.http = TestClient(self.app, client=("127.0.0.1", 5000))
        self.remote = TestClient(self.app, client=("192.168.1.9", 5000))

    def __enter__(self):
        self.http.__enter__()
        self.http.post("/api/admin/setup", json={"pin": "1234"})
        self.http.put("/api/admin/settings", json={"approval": "none"})
        r = self.http.post("/api/assets", files=[("files", ("m.png", (FIX / "meow-sticker.png").read_bytes()))])
        self.asset = r.json()[0]["asset"]["id"]
        self.ids = [p["id"] for p in self.printers()]
        return self

    def __exit__(self, *exc):
        self.http.__exit__(*exc)

    def printers(self):
        return self.http.get("/api/printers").json()["printers"]

    def set(self, i, **patch):
        r = self.http.patch(f"/api/printers/{self.ids[i]}", json=patch)
        assert r.status_code == 200, r.text

    def send(self, media=STICKER, material="standard"):
        r = self.http.post("/api/jobs", json={"name": "x", "sheet": {"media": media, "material": material, "placements": [
            {"id": "p", "asset_id": self.asset, "x": 50, "y": 50, "width": 30, "rotation": 0}]}})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def job(self, id):
        return self.http.get(f"/api/jobs/{id}").json()

    def wait(self, id, status="done", message=None, timeout=8):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            j = self.job(id)
            if j["status"] == status and message in (None, j["message"]):
                return j
            time.sleep(0.01)
        raise AssertionError(f"job is {j['status']}: {j['message']}")

    def printed_on(self, id):
        return [p["name"] for p in self.printers()].index(self.wait(id)["printer"])


@pytest.fixture()
def kiosk(tmp_path):
    with Kiosk(tmp_path, [SimulatedPrinter(0.1), SimulatedPrinter(0.1)]) as k:
        yield k


def test_equal_priorities_take_turns(kiosk):
    first = [kiosk.printed_on(kiosk.send()) for _ in range(4)]
    assert first in ([0, 1, 0, 1], [1, 0, 1, 0])


def test_higher_priority_prints_first_and_overflow_goes_to_the_other(kiosk):
    kiosk.set(1, priority=5)
    assert [kiosk.printed_on(kiosk.send()) for _ in range(3)] == [1, 1, 1]
    kiosk.sims[1].seconds = 2
    a = kiosk.send()
    kiosk.wait(a, "printing")
    b = kiosk.send()
    assert kiosk.printed_on(b) == 0
    assert kiosk.job(a)["status"] == "printing"  # both ran at the same time
    assert kiosk.printed_on(a) == 1


def test_jobs_go_to_the_printer_with_their_paper(kiosk):
    kiosk.set(0, material=PHOTO, priority=9)
    kiosk.sims[1].media_size = 5013  # reports sticker paper itself
    assert kiosk.printed_on(kiosk.send(STICKER)) == 1
    assert kiosk.printed_on(kiosk.send(PHOTO)) == 0


def test_a_job_without_fitting_paper_waits_and_lets_others_pass(kiosk):
    kiosk.set(0, material=STICKER)
    kiosk.set(1, material=STICKER)
    photo = kiosk.send(PHOTO)
    kiosk.wait(photo, "queued", 'Waiting for a printer with this paper: Photo paper 4x6" (print only)')
    kiosk.wait(kiosk.send(STICKER))
    assert kiosk.job(photo)["status"] == "queued"
    kiosk.set(1, material=PHOTO)  # staff changed the paper
    assert kiosk.printed_on(photo) == 1


def test_printers_that_cannot_print_get_no_jobs(kiosk):
    asleep = {"connected": True, "state": "asleep", "label": "Asleep"}
    kiosk.sims[0].offline = asleep
    kiosk.set(0, priority=9)
    assert kiosk.printed_on(kiosk.send()) == 1
    kiosk.set(1, enabled=False)
    j = kiosk.send()
    kiosk.wait(j, "queued", "Waiting: the printer is not ready")
    kiosk.sims[0].offline = {"connected": False, "state": "disconnected", "label": "Not connected"}
    kiosk.wait(j, "queued", "Waiting: no printer is connected")
    kiosk.sims[0].offline = None  # switched on
    assert kiosk.printed_on(j) == 0


def test_place_in_line_counts_waiting_jobs_only(kiosk):
    for s in kiosk.sims:
        s.seconds = 1
    running = [kiosk.send(), kiosk.send()]
    for j in running:
        kiosk.wait(j, "printing")
    waiting = [kiosk.send(), kiosk.send()]
    assert [kiosk.job(j)["position"] for j in waiting] == [1, 2]
    assert kiosk.http.post(f"/api/jobs/{waiting[0]}/cancel").status_code == 200
    kiosk.wait(waiting[1])
    assert kiosk.job(waiting[0])["status"] == "cancelled"


def test_failed_job_can_go_to_the_other_printer(kiosk):
    kiosk.set(0, priority=5)
    kiosk.sims[0].fail_next = True
    j = kiosk.send()
    kiosk.wait(j, "failed")
    kiosk.set(0, enabled=False)
    assert kiosk.http.post(f"/api/jobs/{j}/retry").status_code == 200
    assert kiosk.printed_on(j) == 1


def test_shutdown_lets_every_running_print_finish(tmp_path):
    with Kiosk(tmp_path, [SimulatedPrinter(0.8), SimulatedPrinter(0.8)], shutdown_print_wait_s=10) as k:
        jobs = [k.send(), k.send()]
        for j in jobs:
            k.wait(j, "printing")
        waiting = k.send()
    assert [k.studio.jobs.get(j)["status"] for j in (*jobs, waiting)] == ["done", "done", "queued"]


def test_settings_are_for_staff_and_survive_a_restart(kiosk, tmp_path):
    url = f"/api/printers/{kiosk.ids[0]}"
    assert kiosk.remote.patch(url, json={"priority": 3}).status_code in (401, 403)
    assert kiosk.remote.delete(url).status_code in (401, 403)
    seen = kiosk.remote.get("/api/printers").json()["printers"][0]
    assert "serial" not in seen and "priority" not in seen and seen["name"] == "Printer"
    for bad in ({"priority": -1}, {"material": "steel"}, {"name": "  "}):
        assert kiosk.http.patch(url, json=bad).status_code in (400, 422)
    assert kiosk.http.patch("/api/printers/nope", json={"priority": 1}).status_code == 404
    assert kiosk.http.delete(url).status_code == 409  # still connected
    kiosk.set(0, name="Left", priority=7, material=PHOTO, enabled=False)
    again = PrinterPool(Database(tmp_path / "data/pixcut.db"), FixedPrinters(kiosk.sims)).list()[0]
    assert (again.name, again.priority, again.material, again.enabled) == ("Left", 7, PHOTO, False)


def test_database_from_before_is_upgraded(tmp_path):
    db = Database(tmp_path / "p.db")
    db.execute("DROP TABLE printers")
    db.execute("ALTER TABLE jobs DROP COLUMN printer_id")
    db.execute("ALTER TABLE jobs DROP COLUMN printer_name")
    db.execute("UPDATE meta SET value='2' WHERE key='schema'")
    db.insert("jobs", {"id": "a", "name": "old", "sheet": {}, "status": "done", "created_at": 1, "updated_at": 1})
    db._conn.close()
    for _ in range(2):
        db = Database(tmp_path / "p.db")
        assert db.one("SELECT * FROM jobs")["printer_name"] == ""
        assert db.query("SELECT * FROM printers") == []
    with sqlite3.connect(tmp_path / "p.db") as c:
        assert c.execute("SELECT value FROM meta WHERE key='schema'").fetchone() == ("4",)


# --- knife pressure ----------------------------------------------------------------------

def presets(k):
    return {p["name"]: p for p in k.http.get("/api/admin/presets").json()["presets"]}


def pressures(sim):
    return set(re.findall(r"KP(\d+)", sim.jobs[-1]["plt"]))


def test_a_job_goes_to_the_printer_with_its_material_and_is_cut_with_its_pressure(kiosk):
    assert kiosk.http.post("/api/admin/presets", json={"name": "Foil", "kp": 28, "perf_kp": 50}).status_code == 200
    foil = presets(kiosk)["Foil"]["id"]
    kiosk.set(0, preset=foil)
    kiosk.set(1, priority=9)
    for material, i, name, kp in ((foil, 0, "Foil", 28), ("standard", 1, "Vinyl (standard)", 42)):
        j = kiosk.send(material=material)
        assert kiosk.printed_on(j) == i
        assert pressures(kiosk.sims[i]) == {str(kp)}
        seen = kiosk.job(j)
        assert (seen["material"], seen["cut"]["kp_values"]) == (name, [kp])
    a, b = (s.jobs[-1]["plt"] for s in kiosk.sims)
    assert a.replace("KP28", "KP42") == b  # nothing but the pressure differs
    # photos are not cut, so the material does not matter
    kiosk.set(1, enabled=False)
    j = kiosk.send(PHOTO)
    assert kiosk.printed_on(j) == 0 and kiosk.job(j)["material"] == ""


def test_a_job_waits_until_its_material_is_loaded(kiosk):
    j = kiosk.send(material="oracal651")
    kiosk.wait(j, "queued", "Waiting for a printer with this material: Thin vinyl (Oracal 651)")
    assert kiosk.printed_on(kiosk.send()) in (0, 1)  # others pass
    kiosk.set(1, preset="oracal651")
    assert kiosk.printed_on(j) == 1


def test_materials_to_choose_from(kiosk):
    offered = lambda: {m["name"]: m["loaded"] for m in kiosk.remote.get("/api/info").json()["materials"]}
    assert offered() == {"Vinyl (standard)": True}
    kiosk.set(0, preset="oracal651")
    assert offered() == {"Vinyl (standard)": True, "Thin vinyl (Oracal 651)": True}
    kiosk.set(1, preset="oracal651")
    assert offered() == {"Vinyl (standard)": False, "Thin vinyl (Oracal 651)": True}
    kiosk.set(0, material=PHOTO)
    kiosk.set(1, preset="standard")
    kiosk.http.put("/api/admin/presets/oracal651", json={"name": "x", "kp": 36, "offered": True})
    assert offered() == {"Vinyl (standard)": True, "Thin vinyl (Oracal 651)": False}
    kiosk.http.delete("/api/admin/presets/oracal651")  # resets the pressures only
    p = presets(kiosk)["Thin vinyl (Oracal 651)"]
    assert (p["kp"], p["changed"], p["offered"]) == (35, False, True)


def test_a_sheet_with_a_deleted_material_is_refused(kiosk):
    kiosk.http.post("/api/admin/presets", json={"name": "Foil", "kp": 28})
    foil = presets(kiosk)["Foil"]["id"]
    j = kiosk.send(material=foil)
    assert kiosk.http.delete(f"/api/admin/presets/{foil}").status_code == 409  # a job waits for it
    kiosk.http.post(f"/api/jobs/{j}/cancel")
    assert kiosk.http.delete(f"/api/admin/presets/{foil}").status_code == 200
    sheet = {"material": foil, "placements": [{"id": "p", "asset_id": kiosk.asset, "x": 50, "y": 50, "width": 30}]}
    assert "material no longer exists" in kiosk.http.post("/api/jobs", json={"sheet": sheet}).json()["detail"]
    codes = lambda: [i["code"] for i in kiosk.http.post("/api/sheet/check", json={"sheet": sheet}).json()["issues"]]
    assert codes() == ["unknown_material"]
    del sheet["material"]  # a draft from before
    assert codes() == []


def test_perforation_pressure(kiosk):
    kiosk.http.put("/api/admin/settings", json={"perf_enabled": True})
    kiosk.http.post("/api/admin/presets", json={"name": "Swapped", "kp": 53, "perf_kp": 42})
    kiosk.http.post("/api/admin/presets", json={"name": "Same", "kp": 40, "perf_kp": 40})
    kiosk.set(1, enabled=False)
    plts = []
    for name in ("Vinyl (standard)", "Swapped", "Same"):
        material = presets(kiosk)[name]["id"]
        kiosk.set(0, preset=material)
        kiosk.wait(kiosk.send(material=material))
        plts.append(kiosk.sims[0].jobs[-1]["plt"])
    normal, swapped, same = plts
    assert normal.split()[2] == "KP53" and swapped.split()[2] == "KP42"
    assert normal.replace("KP53", "x").replace("KP42", "KP53").replace("x", "KP42") == swapped
    assert set(re.findall(r"KP\d+", same)) == {"KP40"}


def test_a_waiting_and_a_retried_job_use_the_current_pressure(kiosk):
    kiosk.set(1, enabled=False)
    kiosk.set(0, enabled=False)
    j = kiosk.send()
    assert kiosk.job(j)["cut"]["kp_values"] == []
    assert kiosk.http.put("/api/admin/presets/standard", json={"name": "ignored", "kp": 44, "perf_kp": 53}).status_code == 200
    kiosk.sims[0].fail_next = True
    kiosk.set(0, enabled=True)
    kiosk.wait(j, "failed")
    assert pressures(kiosk.sims[0]) == {"44"}
    kiosk.http.put("/api/admin/presets/standard", json={"name": "ignored", "kp": 41})
    kiosk.http.post(f"/api/jobs/{j}/retry")
    kiosk.wait(j)
    assert pressures(kiosk.sims[0]) == {"41"}


def test_presets_can_be_added_changed_reset_and_deleted(kiosk):
    url = "/api/admin/presets"
    std = presets(kiosk)["Vinyl (standard)"]
    assert (std["id"], std["kp"], std["perf_kp"], std["changed"]) == ("standard", 42, 53, False)
    kiosk.http.put(f"{url}/standard", json={"name": "x", "kp": 45, "perf_kp": 53})
    std = presets(kiosk)["Vinyl (standard)"]
    assert (std["kp"], std["changed"], std["default"]) == (45, True, {"kp": 42, "perf_kp": 53})
    kiosk.http.delete(f"{url}/standard")
    assert presets(kiosk)["Vinyl (standard)"]["kp"] == 42

    for bad in ({"name": "a", "kp": 0}, {"name": "a", "kp": 61}, {"name": " ", "kp": 40}, {"name": "vinyl (STANDARD)", "kp": 40}):
        assert kiosk.http.post(url, json=bad).status_code in (400, 422)
    kiosk.http.post(url, json={"name": "Foil", "kp": 28})
    foil = presets(kiosk)["Foil"]["id"]
    kiosk.set(0, preset=foil)
    r = kiosk.http.delete(f"{url}/{foil}")
    assert r.status_code == 409 and "Printer" in r.json()["detail"]
    kiosk.set(0, preset="standard")
    assert kiosk.http.delete(f"{url}/{foil}").status_code == 200 and "Foil" not in presets(kiosk)
    assert kiosk.http.delete(f"{url}/{foil}").status_code == 404
    assert kiosk.http.patch(f"/api/printers/{kiosk.ids[0]}", json={"preset": foil}).status_code == 400
    assert kiosk.remote.get(url).status_code in (401, 403)
    assert kiosk.remote.post(url, json={"name": "b", "kp": 40}).status_code in (401, 403)


def test_pressure_limit_applies_to_presets(kiosk):
    put = lambda **s: kiosk.http.put("/api/admin/settings", json=s).status_code
    assert put(kp_max=41) == 400  # the standard preset has 42
    assert put(kp_max=50) == 200
    assert put(perf_enabled=True) == 400  # perforation needs 53
    assert put(presets={}) == 400
    assert kiosk.http.post("/api/admin/presets", json={"name": "a", "kp": 51, "perf_kp": 50}).status_code == 400


def test_a_pressure_above_the_limit_is_never_sent(kiosk):
    kiosk.studio.settings._settings.kp_max = 40  # e.g. a settings file edited by hand
    j = kiosk.wait(kiosk.send(), "failed")
    assert "knife pressure KP42" in j["message"] and not any(s.jobs for s in kiosk.sims)


def test_pressure_from_before_presets_is_kept(tmp_path):
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"kp": 39, "perf_kp": 51, "bleed_mm": 2}))
    for _ in range(2):
        s = SettingsStore(f)
        std = s.get().all_presets()["standard"]
        assert (std.name, std.kp, std.perf_kp, s.get().bleed_mm) == ("Vinyl (standard)", 39, 51, 2)
        s.update(kiosk_title="x")  # writes the new form
    assert "kp" not in json.loads(f.read_text())
    f.write_text(json.dumps({"kp": 42, "perf_kp": 53}))
    assert SettingsStore(f).get().presets == {}


def test_jobs_from_before_presets_get_the_printers_pressure():
    new = CutPreset(name="n", kp=30, perf_kp=50)
    assert with_pressure("IN KP39 U1,1 KP51 D2,2", {"kp": 39, "perf": {"kp": 51}}, new) == "IN KP30 U1,1 KP50 D2,2"
    assert with_pressure("IN KP39 U1,1", {"kp": 39, "perf": None}, new) == "IN KP30 U1,1"
    assert with_pressure("IN KP45 U1,1", {"kp": 45, "perf": {"kp": 45}}, new) == "IN KP45 U1,1"


# --- recognising printers ------------------------------------------------------------

class Source:
    name = "fake"

    def __init__(self):
        self.found = []

    def scan(self):
        if isinstance(self.found, Exception):
            raise self.found
        return [Found(serial, port, "PixCut S1") for serial, port in self.found]

    def backend(self, found, old):
        return old or SimulatedPrinter(0)


@pytest.fixture()
def pool(tmp_path):
    p = PrinterPool(Database(tmp_path / "p.db"), Source())
    p.SCAN_S = 0
    return p


def seen(pool, *found):
    pool.source.found = list(found)
    return {p.port: p for p in pool.list() if p.connected}


def test_serial_number_follows_a_printer_to_another_port(pool):
    a = seen(pool, ("A", "1-1"), ("B", "1-2"))
    pool.update(a["1-1"].id, name="Left")
    b = seen(pool, ("B", "1-1"), ("A", "1-3"))
    assert b["1-3"].name == "Left" and b["1-3"].id == a["1-1"].id and b["1-1"].id == a["1-2"].id


def test_without_serial_the_port_decides(pool):
    a = seen(pool, ("", "1-1"), ("", "1-2"))
    assert sorted(p.name for p in a.values()) == ["PixCut S1", "PixCut S1 2"]
    assert seen(pool, ("", "1-2"))["1-2"].id == a["1-2"].id
    assert [p.connected for p in pool.list()] == [False, True]
    assert seen(pool, ("", "1-9"))["1-9"].id not in {p.id for p in a.values()}


def test_same_serial_on_two_printers(pool):
    first = seen(pool, ("X", "1-1"))["1-1"]
    both = seen(pool, ("X", "1-2"), ("X", "1-1"))
    assert both["1-1"].id == first.id and both["1-2"].id != first.id
    again = seen(pool, ("X", "1-1"), ("X", "1-2"))
    assert {k: v.id for k, v in again.items()} == {k: v.id for k, v in both.items()}


def test_unplugged_printer_is_remembered_until_removed(pool):
    a = seen(pool, ("A", "1-1"))["1-1"]
    with pytest.raises(PrinterError):
        pool.forget(a.id)
    seen(pool)
    pool.forget(a.id)
    assert pool.list() == []


def test_failing_search_is_reported(pool):
    pool.source.found = RuntimeError("USB backend not found (check libusb installation).")
    assert pool.list() == [] and "libusb" in pool.error


# --- USB ---------------------------------------------------------------------------------

def usb_device(vid, pid, bus, address, ports, **strings):
    return SimpleNamespace(idVendor=vid, idProduct=pid, bus=bus, address=address, port_numbers=ports,
                           iProduct=2, iManufacturer=1, iSerialNumber=3, strings=strings)


def test_find_all_usb_printers(monkeypatch):
    devices = [
        usb_device(0x302C, 0x3101, 1, 7, (4, 2), product="PixCut S1", serial="A"),
        usb_device(0x302C, 0x3101, 1, 5, (1,), product="PixCut S1"),
        usb_device(0x1234, 0x0001, 2, 3, (2,), manufacturer="Liene", product="New model", serial="N"),
        usb_device(0x046D, 0xC31C, 1, 2, (3,), manufacturer="Logitech", product="Keyboard"),
    ]
    monkeypatch.setattr(transport.usb.core, "find", lambda find_all=False, **k: iter(devices))
    monkeypatch.setattr(transport, "_usb_text", lambda dev, port, name, index: dev.strings.get(name, ""))
    found = transport.find_printers()
    assert [(d.serial, d.port, d.product) for d in found] == [
        ("", "1-1", "PixCut S1"), ("A", "1-4.2", "PixCut S1"), ("N", "2-2", "New model")]
    assert (found[1].config.bus, found[1].config.address, found[1].config.data_in_ep) == (1, 7, 0x84)
    assert [d.port for d in transport.find_printers(0x1234, 1)] == ["2-2"]


def test_the_right_one_of_two_printers_is_opened(monkeypatch):
    asked = {}

    def find(**kw):
        asked.update(kw)

    monkeypatch.setattr(transport.usb.core, "find", find)
    with pytest.raises(RuntimeError, match="Device not found"):
        transport.USBTransport(transport.USBConfig(0x302C, 0x3101, bus=1, address=7)).open()
    assert asked["bus"] == 1 and asked["address"] == 7


def test_usb_printers_through_the_pool(tmp_path, monkeypatch):
    """Status and print of two USB printers reach the right device."""
    from pixcut_studio.geometry.media import MEDIA
    from pixcut_studio.printer import orchestrator
    from pixcut_studio.printer.pool import UsbPrinters

    devices = [usb_device(0x302C, 0x3101, 1, a, (a,), product="PixCut S1", serial=s) for a, s in ((4, "A"), (5, "B"))]
    monkeypatch.setattr(transport.usb.core, "find", lambda find_all=False, **k: iter(devices))
    monkeypatch.setattr(transport, "_usb_text", lambda dev, port, name, index: dev.strings.get(name, ""))

    class Usb:
        def __init__(self, cfg):
            self.cfg = cfg

        def open(self): pass
        def close(self): pass
        def write(self, data, endpoint=None): return len(data)

        def read(self, size=4096, timeout_ms=None, endpoint=None):
            code = {4: 5009, 5: 5012}[self.cfg.address]
            return b'{"id":%d,"result":["20",2000,0,{"media-size":%d}]}' % (self.last_id, code)

    monkeypatch.setattr(transport, "USBTransport", Usb)
    send = orchestrator.PixcutClient._send_json

    def remember_id(self, obj, **kw):
        obj = {**obj, "id": 1}
        self.transport.last_id = 1
        return send(self, obj, **kw)

    monkeypatch.setattr(orchestrator.PixcutClient, "_send_json", remember_id)
    printed = []
    monkeypatch.setattr(orchestrator, "run_job_session",
                        lambda transport, **kw: printed.append((transport.cfg.address, kw["mode"])) or {"job_id": 9})

    pool = PrinterPool(Database(tmp_path / "p.db"), UsbPrinters(log_dir=tmp_path / "logs"))
    a, b = pool.list(max_age=1.0)
    assert (a.ready, a.paper, b.ready, b.paper) == (True, None, True, PHOTO)
    result = pool.backend(b.id).print_job(tmp_path / "x.jpg", None, MEDIA[PHOTO], lambda *_: None)
    assert result.ok and printed == [(5, "print")]
    assert not pool.backend(b.id).printing
