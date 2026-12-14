from contextlib import ExitStack
import os
import select
from pathlib import Path
import subprocess

import pytest

from app.companion import fleet_transaction as t


DISPLAY = t.Identity("usb-cores3", "102030405060")
WATCH = t.Identity("usb-stopwatch", "a0b0c0d0e0f0")


class Pipe:
    def __init__(self, child, identity):
        self.child = child
        self.seen = identity
        self.drop = None
        self.received = []
        self.force_reply = None

    def identity(self):
        return self.seen

    def exchange(self, data):
        verb = data.split(b" ", 2)[1].strip()
        self.received.append(verb)  # Never log the actual wire command.
        self.child.stdin.write(data)
        self.child.stdin.flush()
        if not select.select([self.child.stdout], [], [], 2)[0]:
            raise TimeoutError("synthetic serial timeout")
        reply = self.child.stdout.readline()
        if self.drop is not None and self.drop == verb:
            self.drop = None
            raise OSError("simulated lost acknowledgement")
        return self.force_reply or reply


@pytest.fixture(scope="module")
def firmware(tmp_path_factory):
    fw = os.getenv("M5OS_FLEET_FW_SOURCE")
    if not fw:
        pytest.skip("set M5OS_FLEET_FW_SOURCE to the reviewed M5BootLoader os/ directory")
    exe = tmp_path_factory.mktemp("fleet-firmware") / "fixture"
    subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", fw,
                    str(Path(__file__).parent / "fixtures/fleet_firmware_serial.cpp"), "-o", str(exe)],
                   check=True)
    return exe


@pytest.fixture
def pair_ports(firmware):
    with ExitStack() as stack:
        ports = []
        for role, identity in (("display", DISPLAY), ("watch", WATCH)):
            child = stack.enter_context(subprocess.Popen([firmware, role, identity.mac],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE))
            ports.append(Pipe(child, identity))
        yield ports


def test_stage_commit_and_clear_can_resume_when_ack_lost(pair_ports):
    d, w = pair_ports
    pair = t.prepare(DISPLAY, WATCH, d, w)
    assert pair.key.hex() not in repr(pair)
    w.drop = b"stage"
    result = t.apply(pair, d, w)
    assert not result.complete and result.retryable and not result.confirmed
    assert b"commit" not in d.received + w.received
    with pytest.raises(t.FleetError, match="pending"):
        t.prepare(DISPLAY, WATCH, d, w)
    w.drop = b"commit"
    assert t.apply(pair, d, w) == t.Outcome(False, ("display",), True)
    assert t.apply(pair, d, w).complete
    w.drop = b"clear"
    assert t.clear(pair, d, w) == t.Outcome(False, ("display",), True)
    assert t.clear(pair, d, w).complete
    assert t.prepare(DISPLAY, WATCH, d, w).generation == pair.generation + 1


def test_changed_identity_and_role_cannot_receive_stage_keys(pair_ports):
    d, w = pair_ports
    pair = t.prepare(DISPLAY, WATCH, d, w)
    w.seen = DISPLAY
    assert not t.apply(pair, d, w).complete
    w.seen = WATCH
    w.force_reply = b"fleet v=1 board=cores3 ok active=0 staged=0 floor=0\n"
    assert not t.apply(pair, d, w).complete
    assert b"stage" not in d.received + w.received


def test_clear_rejects_competing_rekey(pair_ports):
    d, w = pair_ports
    active = t.prepare(DISPLAY, WATCH, d, w)
    assert t.apply(active, d, w).complete
    next_pair = t.prepare(DISPLAY, WATCH, d, w)
    w.drop = b"stage"
    assert not t.apply(next_pair, d, w).complete
    assert not t.clear(active, d, w).complete
    assert b"clear" not in d.received + w.received
    assert t.apply(next_pair, d, w).complete


def test_status_parser_rejects_wrong_version_and_inconsistent_state(pair_ports):
    d, w = pair_ports
    for reply in (b"fleet v=2 board=stopwatch ok active=0 staged=0 floor=0\n",
                  b"fleet v=1 board=stopwatch ok active=9 staged=0 floor=0\n",
                  b"fleet v=1 board=stopwatch ok active=0 staged=0 floor=4294967296\n"):
        w.force_reply = reply
        with pytest.raises(t.FleetError, match="unexpected"):
            t.prepare(DISPLAY, WATCH, d, w)


def test_duplicate_hardware_cannot_start():
    with pytest.raises(t.FleetError, match="duplicate"):
        t.prepare(DISPLAY, DISPLAY, object(), object())
