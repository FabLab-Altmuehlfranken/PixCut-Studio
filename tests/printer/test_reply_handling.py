"""How replies from the printer are read: slow, lost, interleaved and broken ones.

No USB hardware is touched. The fakes raise what pyusb really raises on a
timeout, which is an OSError and not Python's TimeoutError.
"""
import json
from types import SimpleNamespace

import pytest
import usb.core

from pixcut_studio.printer import orchestrator
from pixcut_studio.printer.framing import parse_balanced_json
from pixcut_studio.printer.orchestrator import JobConfig, PixcutClient, TransferError, run_job_session

ACK = b"cmd data EXTLEN=4075 OK"
SLOW = object()  # one read that times out
LOST = object()  # no reply to this request at all


def usb_timeout():
    return usb.core.USBTimeoutError("Operation timed out", -7, 110)


def unplugged():
    return usb.core.USBError("No such device (it may have been disconnected)", -4, 19)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Simulated time: reads and sleeps take no real time."""
    now = SimpleNamespace(t=1000.0)
    fake = SimpleNamespace(time=lambda: now.t, sleep=lambda s: setattr(now, "t", now.t + s))
    monkeypatch.setattr(orchestrator, "time", fake)
    return now


class Logger:
    keep_json = True

    def log_bytes(self, *a, **k): pass
    def log_json(self, *a, **k): pass
    def log_text_block(self, *a, **k): pass


class Printer:
    """Answers JSON requests with ``answer(request)`` and data chunks from ``acks``."""

    def __init__(self, clock, answer=None, acks=()):
        self.cfg = SimpleNamespace(out_ep=0x06, in_ep=0x86, data_out_ep=0x04, data_in_ep=0x84, timeout_ms=5000)
        self.clock, self.answer, self.acks = clock, answer, list(acks)
        self.pending, self.requests, self.chunks, self.reads = [], [], 0, 0

    def open(self): pass
    def close(self): pass

    def write(self, data, endpoint=None):
        if data.startswith(b"cmd json\n"):
            request = json.loads(data[len(b"cmd json\n"):])
            self.requests.append(request)
            for reply in self.answer(request):
                if isinstance(reply, dict):
                    reply = b"cmd json\n" + json.dumps({"id": request["id"], **reply}).encode()
                self.pending.append(reply)
        else:
            self.chunks += 1
        return len(data)

    def read(self, size=4096, timeout_ms=None, endpoint=None):
        self.reads += 1
        if self.reads > 1000:
            pytest.fail("busy loop")  # not an Exception, so the code under test cannot swallow it
        queue = self.acks if endpoint == self.cfg.data_in_ep else self.pending
        reply = queue.pop(0) if queue else SLOW
        if isinstance(reply, Exception):
            raise reply
        if reply is SLOW or reply is LOST:
            self.clock.t += (timeout_ms or self.cfg.timeout_ms) / 1000
            raise usb_timeout()
        return reply


# --- JSON replies -------------------------------------------------------------

def test_slow_reply_is_waited_for(clock):
    printer = Printer(clock, lambda r: [])
    printer.write = lambda data, endpoint=None: len(data)
    client = PixcutClient(printer, Logger())
    calls = []

    def read(size=4096, timeout_ms=None, endpoint=None):  # answers 7 s after the request
        calls.append(1)
        wait = (timeout_ms or 5000) / 1000
        if clock.t + wait < 1007:
            clock.t += wait
            raise usb_timeout()
        clock.t = 1007
        return b'cmd json\n{"id":5,"result":["20"]}'

    printer.read = read
    assert client._send_json({"id": 5, "method": "get-prop"})["result"] == ["20"]


def test_no_reply_raises_timeout_after_ten_seconds(clock):
    client = PixcutClient(Printer(clock, lambda r: []), Logger())
    with pytest.raises(TimeoutError):
        client._send_json({"method": "get-prop"})
    assert 10 <= clock.t - 1000 <= 11


def test_unplugging_is_reported_at_once(clock):
    client = PixcutClient(Printer(clock, lambda r: [unplugged()]), Logger())
    with pytest.raises(usb.core.USBError, match="No such device"):
        client._send_json({"method": "get-prop"})
    assert clock.t == 1000


def test_broken_json_does_not_hide_the_reply_behind_it(clock):
    client = PixcutClient(Printer(clock, lambda r: [b'{"id": 1, broken {"id": 7}}', {"result": ["20"]}]), Logger())
    assert client._send_json({"id": 7, "method": "get-prop"})["result"] == ["20"]


def test_parser_skips_a_whole_broken_object():
    good = b'{"a":1}'
    buf = b'{bad {"id":7}} ' + good
    assert parse_balanced_json(buf) == ({"a": 1}, len(buf))
    assert parse_balanced_json(b'{"a":') is None


# --- a whole job ---------------------------------------------------------------

def run_job(clock, tmp_path, monkeypatch, lose=lambda method, n: False):
    """A combo job on a healthy printer; ``lose`` drops the n-th reply to a kind of request."""
    monkeypatch.setattr(PixcutClient, "create_combo_job", lambda self, *a: (77, []))
    monkeypatch.setattr(PixcutClient, "upload_documents", lambda self, *a, **k: None)
    monkeypatch.setattr(PixcutClient, "preflight", lambda self: None)
    seen = {}

    def answer(request):
        kind = "big-data" if request["params"] == ["big-data"] else request["method"]
        n = seen[kind] = seen.get(kind, 0) + 1
        if lose(kind, n):
            return [LOST]
        done = seen.get("get-job-info", 0) >= 4
        if kind == "get-prop":
            return [{"result": ["20", 2000, 0] if done else ["40", 3030, 0]}]
        if kind == "get-job-info":
            info = {"job-state": 9 if done else 3, "job-sub-state": 9000 if done else 3030,
                    "cut-contours": 2, "cutting-progress": 2 if done else 1, "transfer-status": 0}
            return [{"result": [{"info": info}]}]
        return [{"result": []}]

    f = tmp_path / "x"
    f.write_bytes(b"x")
    return run_job_session(Printer(clock, answer), Logger(), jpg_path=f, plt_path=f,
                           job_cfg=JobConfig(heartbeat_interval_s=0))


def test_healthy_job_succeeds(clock, tmp_path, monkeypatch):
    assert "error" not in run_job(clock, tmp_path, monkeypatch)


@pytest.mark.parametrize("kind", ["get-prop", "get-job-info"])
def test_one_lost_status_reply_does_not_fail_the_print(clock, tmp_path, monkeypatch, kind):
    assert "error" not in run_job(clock, tmp_path, monkeypatch, lambda k, n: k == kind and n == 2)


def test_printer_that_stops_answering_still_fails_the_job(clock, tmp_path, monkeypatch):
    with pytest.raises(TimeoutError):
        run_job(clock, tmp_path, monkeypatch, lambda k, n: k == "get-prop" and n >= 2)


def test_finished_print_is_not_failed_by_the_diagnostic_query(clock, tmp_path, monkeypatch):
    result = run_job(clock, tmp_path, monkeypatch, lambda k, n: k == "big-data")
    assert "error" not in result and result["big_data"] is None


# --- chunk acknowledgements ----------------------------------------------------

def send_chunk(clock, *acks):
    printer = Printer(clock, acks=acks)
    client = PixcutClient(printer, Logger(), job_cfg=JobConfig(chunk_delay_ms=0))
    client._send_data_chunks(b"payload", 4075, 77, client.job_cfg)


EVENT = b'cmd json\n{"method":"event.heartbeat","params":{}}'


@pytest.mark.parametrize("acks", [
    [ACK],
    [EVENT + ACK],
    [EVENT, ACK],
    [ACK + EVENT],
    [ACK[:-1], b"K" + EVENT],
    [EVENT[:30], EVENT[30:] + ACK],
    [ACK + EVENT[:30]],
    [b"{broken}" + ACK],
], ids=["plain", "event+ack", "event,ack", "ack+event", "split ack+event", "split event+ack",
        "ack+partial event", "broken json+ack"])
def test_ack_is_found(clock, acks):
    send_chunk(clock, *acks)
    assert clock.t - 1000 < 10.5


@pytest.mark.parametrize("text", [b"TOKEN", b"SERIAL"])
def test_text_inside_an_event_is_no_ack(clock, text):
    event = b'{"method":"event.info","params":"' + text + b'"}'
    send_chunk(clock, event[:-2], event[-2:] + ACK)
    with pytest.raises(TransferError, match="ack"):
        send_chunk(clock, event[:-2])


def test_error_ack_and_error_event_abort(clock):
    with pytest.raises(TransferError, match="returned error"):
        send_chunk(clock, b"cmd data EXTLEN=11 ER")
    with pytest.raises(TransferError, match="reported an error"):
        send_chunk(clock, ACK + b'{"method":"event.rpt_err","params":{}}')


def test_unplugging_during_upload_aborts_at_once(clock):
    with pytest.raises(TransferError, match="No such device"):
        send_chunk(clock, *[unplugged() for _ in range(2000)])
    assert clock.t - 1000 < 1
