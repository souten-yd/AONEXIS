"""Prototype encrypted stage payload. No production caller or registration."""
from dataclasses import dataclass, field
import hashlib
import secrets

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.companion.fleet_attestation import Registration, proof_message
from app.companion.fleet_transaction import BOARDS, FleetError, MAX_GEN, Pair

DOMAIN = b"ControlDeck/M5OS fleet USB sealed stage/v1\x00"
INFO = b"ControlDeck/M5OS fleet USB AES-256-GCM stage key/v1"


def public_point(private: ec.EllipticCurvePrivateKey) -> bytes:
    return private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def transcript(reg: Registration, host_nonce: bytes, device_nonce: bytes,
               host_point: bytes, device_point: bytes) -> bytes:
    proof_message(reg, host_nonce)  # same registration and host nonce format
    if (not any(host_nonce) or len(device_nonce) != 32 or not any(device_nonce)
            or any(len(p) != 65 or p[0] != 4 for p in (host_point, device_point))
            or host_point == device_point):
        raise FleetError("invalid_sealed_stage_offer")
    fields = (reg.device_id.encode("ascii"), reg.identity.serial.encode("ascii"), reg.board.encode("ascii"),
              bytes.fromhex(reg.identity.mac), host_nonce, device_nonce, host_point, device_point)
    return DOMAIN + b"".join(bytes((len(part),)) + part for part in fields)


def _seal(private: ec.EllipticCurvePrivateKey, device_point: bytes, context: bytes, payload: bytes) -> bytes:
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), device_point)
    shared = private.exchange(ec.ECDH(), peer)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=hashlib.sha256(context).digest(), info=INFO).derive(shared)
    iv = secrets.token_bytes(12)
    return iv + AESGCM(key).encrypt(iv, payload, context)


@dataclass
class StageSession:
    """Host ephemeral state for exactly one encrypted stage, including failure."""

    owner_id: int
    registration: Registration = field(repr=False)
    _private: ec.EllipticCurvePrivateKey | None = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1()), init=False, repr=False)
    host_nonce: bytes = field(default_factory=lambda: secrets.token_bytes(32), init=False)

    def host_point(self) -> bytes:
        if self._private is None:
            raise FleetError("sealed_stage_session_consumed")
        return public_point(self._private)

    def stage(self, role: str, pair: Pair, device_nonce: bytes, device_point: bytes, signature: bytes) -> bytes:
        private, self._private = self._private, None
        if private is None:
            raise FleetError("sealed_stage_session_consumed")
        reg = self.registration
        if (self.owner_id <= 0 or self.owner_id != reg.owner_id or BOARDS.get(role) != reg.board
                or not 1 <= pair.generation <= MAX_GEN):
            raise FleetError("invalid_sealed_stage_registration")
        local, peer = (pair.display, pair.watch) if role == "display" else (pair.watch, pair.display)
        if local != reg.identity or not 8 <= len(signature) <= 72 or len(pair.key) != 32 or not any(pair.key):
            raise FleetError("invalid_sealed_stage_registration")
        try:
            if (len(reg.public_key) != 65 or reg.public_key[0] != 4
                    or len(pair.pair_id) != 32 or bytes.fromhex(pair.pair_id).hex() != pair.pair_id
                    or not int(pair.pair_id, 16) or len(peer.mac) != 12 or bytes.fromhex(peer.mac).hex() != peer.mac
                    or not int(peer.mac, 16) or peer.mac == local.mac or peer.serial == local.serial):
                raise ValueError
            context = transcript(reg, self.host_nonce, device_nonce, public_point(private), device_point)
            signer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), reg.public_key)
            signer.verify(signature, context, ec.ECDSA(hashes.SHA256()))
            payload = f"fleet stage {local.mac} {role} {pair.generation} {pair.pair_id} {peer.mac} {pair.key.hex()}".encode("ascii")
            return _seal(private, device_point, context, payload)
        except Exception:
            raise FleetError("sealed_stage_offer_rejected") from None
