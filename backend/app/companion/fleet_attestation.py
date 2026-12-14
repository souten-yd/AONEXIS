"""Synthetic fleet USB v1 proof-of-possession verifier; no live API or opener."""
from dataclasses import dataclass
import re
import secrets
from typing import Protocol

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from app.companion.fleet_transaction import BOARDS, FleetError, Identity, Status, _status

DOMAIN = b"ControlDeck/M5OS fleet USB identity/v1\x00"
MAX_SIG_BYTES = 72


@dataclass(frozen=True)
class Registration:
    """Desired owner-approved public enrollment snapshot (not USB input)."""

    owner_id: int
    device_id: str
    identity: Identity
    board: str
    public_key: bytes  # SEC1 uncompressed P-256 point (65 bytes)


@dataclass(frozen=True)
class Handle:
    # Numbers are opaque to this layer. A future OS adapter must take them
    # from the held FD + USB incarnation, not just a mutable tty pathname.
    incarnation: tuple[int, int, int]
    serial: str


class ProbePort(Protocol):
    def current_handle(self) -> Handle: ...
    def exchange(self, command: bytes) -> bytes: ...


def proof_message(reg: Registration, nonce: bytes) -> bytes:
    """Canonical transcript. Real firmware must use its stored/observed fields."""
    device_id, usb, board, mac = reg.device_id, reg.identity.serial, reg.board, reg.identity.mac
    if (not re.fullmatch(r"[0-9a-f]{32}", device_id)
            or not re.fullmatch(r"[!-~]{1,96}", usb)
            or board not in BOARDS.values()
            or not re.fullmatch(r"(?!0{12}$)[0-9a-f]{12}", mac) or len(nonce) != 32):
        raise FleetError("invalid_usb_registration")
    fields = (device_id.encode("ascii"), usb.encode("ascii"), board.encode("ascii"), bytes.fromhex(mac), nonce)
    return DOMAIN + b"".join(bytes((len(item),)) + item for item in fields)


class _ReadOnlyProbe:
    def __init__(self, port: ProbePort, registration: Registration) -> None:
        self.port = port
        self.reg = registration
        self.handle = port.current_handle()
        self._check()

    def _check(self) -> None:
        if self.handle.serial != self.reg.identity.serial or self.port.current_handle() != self.handle:
            raise FleetError("unverified_usb_handle")

    def identity(self) -> Identity:
        self._check()
        nonce = secrets.token_bytes(32)
        message = proof_message(self.reg, nonce)
        key_bytes = self.reg.public_key
        if len(key_bytes) != 65 or key_bytes[0] != 4:
            raise FleetError("invalid_usb_registration")
        try:
            public_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), key_bytes)
            reply = self.port.exchange(b"fleet prove " + nonce.hex().encode("ascii") + b"\n")
            self._check()
            if not isinstance(reply, bytes) or len(reply) > len(b"fleet proof ") + 2 * MAX_SIG_BYTES + 2:
                raise ValueError
            match = re.fullmatch(rb"fleet proof ((?:[0-9a-f]{2}){8,72})\r?\n", reply)
            if match is None:
                raise ValueError
            signature = bytes.fromhex(match[1].decode("ascii"))
            if len(signature) > MAX_SIG_BYTES:
                raise ValueError
            public_key.verify(signature, message, ec.ECDSA(hashes.SHA256()))
        except Exception:
            raise FleetError("usb_proof_failed") from None
        return self.reg.identity

    def exchange(self, command: bytes) -> bytes:
        # An active bridge could relay authentic proofs and read plaintext
        # commands. Never use this prototype to carry a shared fleet secret.
        if command != b"fleet status\n":
            raise FleetError("usb_probe_read_only")
        self._check()
        result = self.port.exchange(command)
        self._check()
        return result


def verified_status(port: ProbePort, *, owner_id: int, role: str, device_id: str,
                    registration: Registration) -> Status:
    """Owner/role/device-bound proof, before and after status on one handle."""
    if (owner_id <= 0 or registration.owner_id != owner_id or registration.device_id != device_id
            or BOARDS.get(role) != registration.board):
        raise FleetError("unverified_usb_registration")
    try:
        return _status(_ReadOnlyProbe(port, registration), registration.identity, role)
    except Exception:
        raise FleetError("usb_probe_failed") from None
