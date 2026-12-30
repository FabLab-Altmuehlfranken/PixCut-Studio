import threading
import time

import pytest

from pixcut_studio.cpu import CpuBusy, CpuLimiter


def test_limits_concurrency_and_queues_in_order():
    cpu = CpuLimiter(workers=2)
    running, peak, order = [0], [0], []
    lock = threading.Lock()

    def work(i):
        with cpu.slot():
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
                order.append(i)
            time.sleep(0.05)
            with lock:
                running[0] -= 1

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
        time.sleep(0.005)
    for t in threads:
        t.join(5)
    assert peak[0] == 2
    assert order == sorted(order)  # first come, first served
    assert cpu.status() == {"workers": 2, "busy": 0, "waiting": 0}


def test_nested_slots_do_not_deadlock():
    cpu = CpuLimiter(workers=1)
    with cpu.slot():
        with cpu.slot():
            assert cpu.run(lambda: 42) == 42
    assert cpu.status()["busy"] == 0


def test_map_uses_free_slots_and_falls_back_when_busy():
    cpu = CpuLimiter(workers=4)
    seen = set()

    def f(x):
        seen.add(threading.get_ident())
        time.sleep(0.02)
        return x * 2

    assert cpu.map(f, range(8)) == [x * 2 for x in range(8)]
    assert len(seen) > 1
    assert cpu.status()["busy"] == 0
    # with every other slot taken, map runs serially on the caller's slot
    release = threading.Event()
    hold = [threading.Thread(target=lambda: cpu.run(release.wait)) for _ in range(3)]
    for t in hold:
        t.start()
    time.sleep(0.05)
    seen.clear()
    assert cpu.map(f, range(4)) == [0, 2, 4, 6]
    assert len(seen) == 1
    release.set()
    for t in hold:
        t.join(5)
    assert cpu.status()["busy"] == 0


def test_gives_up_after_wait_limit():
    cpu = CpuLimiter(workers=1, max_wait_s=0.1)
    release = threading.Event()
    t = threading.Thread(target=lambda: cpu.run(release.wait))
    t.start()
    time.sleep(0.05)
    with pytest.raises(CpuBusy):
        cpu.run(lambda: None)
    release.set()
    t.join(5)
    assert cpu.status() == {"workers": 1, "busy": 0, "waiting": 0}
