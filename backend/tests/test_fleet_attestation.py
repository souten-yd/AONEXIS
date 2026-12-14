from dataclasses import replace

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.companion import fleet_attestation as a
from app.companion import fleet_transaction as t


class Fake:
    def __init__(self):
        self.signing = ec.generate_private_key(ec.SECP256R1())
        self.handle = a.Handle((1, 2, 3), "synthetic-usb-slot")
        self.reg = a.Registration(
            1, "12" * 16, t.Identity(self.handle.serial, "234567890abc"), "cores3",
            self.signing.public_key().public_bytes(serialization.Encoding.X962,
                                                  serialization.PublicFormat.UncompressedPoint),
        )
        self.commands = []
        self.replay = False
        self.first = None
        self.swap = False

    def current_handle(self):
        return self.handle

    def exchange(self, command):
        self.commands.append(command.split()[1])
        if command.startswith(b"fleet prove "):
            if self.replay and self.first:
                return self.first
            nonce = bytes.fromhex(command.split()[2].decode())
            signature = self.signing.sign(a.proof_message(self.reg, nonce), ec.ECDSA(hashes.SHA256()))
            reply = b"fleet proof " + signature.hex().encode() + b"\n"
            if self.first is None:
                self.first = reply
            return reply
        if command == b"fleet status\n":
            if self.swap:
                self.handle = replace(self.handle, incarnation=(1, 2, 4))
            return b"fleet v=1 board=cores3 ok active=0 staged=0 floor=0\n"
        pytest.fail("non-read-only command reached synthetic USB")


def probe(port, reg=None, owner=1, role="display"):
    return a.verified_status(port, owner_id=owner, role=role, device_id=port.reg.device_id,
                             registration=reg or port.reg)


def test_valid_fresh_proof_on_both_sides_of_status():
    p = Fake()
    assert probe(p) == t.Status(0, 0, 0)
    assert p.commands == [b"prove", b"status", b"prove"]


def test_stale_proof_and_changed_handle_rejected():
    for replay, swap in [(True, False), (False, True)]:
        p = Fake()
        p.replay, p.swap = replay, swap
        with pytest.raises(t.FleetError, match="usb_probe_failed"):
            probe(p)


def test_unauthorized_owner_wrong_role_and_device_rejected_before_usb():
    p = Fake()
    for kwargs in ({"owner": 2}, {"role": "watch"},
                   {"reg": replace(p.reg, device_id="23" * 16)}):
        with pytest.raises(t.FleetError, match="unverified_usb_registration"):
            probe(p, **kwargs)
    assert not p.commands


def test_same_tty_serial_but_wrong_signing_key_or_mac_cannot_probe():
    p = Fake()
    for reg in (replace(p.reg, public_key=Fake().reg.public_key),
                replace(p.reg, identity=replace(p.reg.identity, mac="012345670001"))):
        with pytest.raises(t.FleetError, match="usb_probe_failed"):
            probe(p, reg)
    assert p.commands == [b"prove", b"prove"]


def test_probe_cannot_be_coerced_to_transport_a_fleet_secret():
    p = Fake()
    wrapped = a._ReadOnlyProbe(p, p.reg)
    for command in (b"fleet stage placeholder\n", b"fleet clear placeholder\n", b"fleet commit placeholder\n"):
        with pytest.raises(t.FleetError, match="usb_probe_read_only"):
            wrapped.exchange(command)
    assert not p.commands
