"""Every message the server can show to users has a German text in the UI's catalog
(frontend/src/lib/de.server.json). The messages are collected from the source, so a
new or reworded one fails here until it is translated."""
import ast
import json
import re
from pathlib import Path

from pixcut_studio.config import BUILTIN_PRESETS
from pixcut_studio.geometry.media import MEDIA
from pixcut_studio.printer import orchestrator
from pixcut_studio.printer.orchestrator import PixcutClient

ROOT = Path(__file__).parents[1]
SRC = ROOT / "src/pixcut_studio"
CATALOG = json.loads((ROOT / "frontend/src/lib/de.server.json").read_text(encoding="utf-8"))
PLACEHOLDER = re.compile(r"\{\w+\}")
KNOWN = {PLACEHOLDER.sub("{}", k) for k in CATALOG}
# entries ending in {rest} cover every text that starts like them
OPEN_ENDED = tuple(PLACEHOLDER.sub("{}", k.removesuffix("{rest}")) for k in CATALOG if k.endswith("\n{rest}"))

FILES = ["access.py", "arrange.py", "config.py", "cpu.py", "drafts.py", "jobs.py", "library.py", "model.py", "sheet.py",
         "geometry/cutline.py", "geometry/imaging.py", "geometry/media.py", "geometry/plt.py", "geometry/svgsrc.py",
         "printer/backend.py", "printer/pool.py", "printer/transport.py", "printer/orchestrator.py", "server/app.py", "server/auth.py"]
# call -> index of the argument that holds the message
CALLS = {"HTTPException": 1, "LibraryError": 0, "JobError": 0, "CpuBusy": 0, "ValueError": 0, "RuntimeError": 0, "PrinterError": 0,
         "TimeoutError": 0, "PrintResult": 1, "progress": 0, "status_callback": 0}
RETURNS = {"_why_waiting"}  # functions that return a message
MESSAGE_KEYS = {"message", "label", "detail", "error"}
# Never shown in the UI: command line and developer messages, and errors that
# upload_documents() replaces with TRANSFER_FAILED_MESSAGE.
INTERNAL = {
    "print mode requires --jpg", "combo mode requires --jpg and --plt/--svg", "dummy transport closed",
    "combo-job failed: {}", "no job_id in response: {}", "JPEG is {} bytes; device limit is ~1 MiB.",
    "transfer_failed",  # always comes with TRANSFER_FAILED_MESSAGE, which is shown instead
    "Frontend not built. Run `npm run build` in frontend/.",
    "printer returned to idle {} times without job completion; last_info={}",  # max_idle_polls is off
}
# Texts put together from optional parts: the catalog has each variant.
VARIANTS = {
    "Some stickers are larger than this sheet's sticker size ({} {}).": [
        f"Some stickers are larger than this sheet's sticker size ({w} {{}})." for w in ("width × height", "width", "height")],
    "Printer is paused and needs user action before a new job can start{}.": [
        "Printer is paused and needs user action before a new job can start.",
        "Printer is paused and needs user action before a new job can start: {}."],
    "Printer is in an error state and cannot accept jobs{}.": [
        "Printer is in an error state and cannot accept jobs: {}.",
        "Printer is in an error state and cannot accept jobs (sub={} alerts={})."],
}


def texts(node):
    """The string(s) an expression can produce, with {} for inserted values."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return ["".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)]
    if isinstance(node, ast.IfExp):
        return texts(node.body) + texts(node.orelse)
    if isinstance(node, ast.BoolOp):
        return [t for v in node.values for t in texts(v)]
    if isinstance(node, ast.BinOp):
        return [a + b for a in texts(node.left) for b in texts(node.right) or ["{}"]]
    return []


def collect(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if name in CALLS and len(node.args) > CALLS[name]:
                yield from texts(node.args[CALLS[name]])
            if name == "append" and getattr(getattr(node.func, "value", None), "attr", "") in ("errors", "warnings"):
                yield from texts(node.args[0])
            for kw in node.keywords:
                if kw.arg == "message":
                    yield from texts(kw.value)
        elif isinstance(node, ast.FunctionDef) and node.name in RETURNS:
            for r in ast.walk(node):
                if isinstance(r, ast.Return):
                    yield from texts(r.value)
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value in MESSAGE_KEYS:
                    yield from texts(v)


def missing(messages):
    out = set()
    for m in messages:
        for v in VARIANTS.get(m, [m]):
            if v and v not in KNOWN and v not in INTERNAL and v != "{}" and not v.startswith(OPEN_ENDED):
                out.add(v)
    return sorted(out)


def test_server_messages_are_translated():
    found = [t for f in FILES for t in collect(SRC / f)]
    assert len(found) > 100  # the collector still works
    assert "Wrong PIN" in found and "Waiting for staff approval" in found
    assert missing(found) == []


def test_printer_texts_are_translated():
    o = orchestrator
    found = [*o.PRINTER_ERROR_CODES.values(), *o.ERROR_SUB_STATE_CODES.values(), *o.NOT_READY_PRINTER_STATES.values(),
             o.TRANSFER_FAILED_MESSAGE, "Starting"]
    client = PixcutClient.__new__(PixcutClient)
    for code in range(10_000):
        for name in (client._human_printer_state(code), client._human_printer_sub_state(code)):
            if name != str(code):
                found.append(name)
    for code in (5499, 8198, 8498, 9999):  # unknown codes with a generic text
        found.append(o._describe_alerts([code]).split(": ", 1)[1])
    found += [m.label for m in MEDIA.values()] + [p.name for p in BUILTIN_PRESETS.values()]
    assert missing(found) == []


def test_placeholders_match():
    for en, de in CATALOG.items():
        unknown = set(PLACEHOLDER.findall(de)) - set(PLACEHOLDER.findall(en))
        assert not unknown, f"{en!r}: {unknown}"
