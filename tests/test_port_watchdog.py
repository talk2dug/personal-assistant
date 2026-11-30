"""core/port_watchdog.py: exit when the listening port dies but the process lives on."""
import socket

from assistant.core import port_watchdog


def _run(results):
    """Run watch() against a scripted probe; return how many probes ran and whether it exited."""
    calls, dead = [], []
    script = iter(results)

    def probe(port):
        calls.append(port)
        try:
            return next(script)
        except StopIteration:
            raise SystemExit   # end of script: stop the loop

    try:
        port_watchdog.watch(8080, probe=probe, on_dead=lambda: dead.append(True), sleep=lambda s: None)
    except SystemExit:
        pass
    return len(calls), bool(dead)


def test_exits_after_three_misses_in_a_row():
    assert _run([True, False, False, False]) == (4, True)


def test_a_blip_is_forgiven():
    assert _run([True, False, False, True, False, False, True]) == (8, False)   # the 8th probe ends the script


def test_a_slow_start_is_not_a_death():
    assert _run([False, False, False, False, True]) == (6, False)


def test_port_answers_against_a_real_socket():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    assert port_watchdog.port_answers(port)
    server.close()
    assert not port_watchdog.port_answers(port, timeout=1)
