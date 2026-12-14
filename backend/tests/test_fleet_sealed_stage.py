from dataclasses import replace
import os
from pathlib import Path
import shlex
import subprocess

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
import pytest

from app.companion import fleet_attestation as a, fleet_sealed_stage as s, fleet_transaction as t


@pytest.fixture(scope="module")
def decoder(tmp_path_factory):
    fw = os.getenv("M5OS_FLEET_FW_SOURCE")
    if not fw or not Path(fw, "fleet_sealed_stage.cpp").exists():
        pytest.skip("sealed firmware prototype source not selected")
    exe = tmp_path_factory.mktemp("fleet-sealed-fw") / "fixture"
    subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", fw,
                    "-DM5OS_FLEET_SEALED_STAGE_EXPERIMENT",
                    *shlex.split(os.getenv("M5OS_MBEDTLS_HOST_FLAGS", "")),  # include flags first
                    str(Path(__file__).parent / "fixtures/fleet_sealed_decoder.cpp"),
                    str(Path(fw) / "fleet_sealed_stage.cpp"),
                    *shlex.split(os.getenv("M5OS_MBEDTLS_HOST_LIBS", "-lmbedcrypto")), "-o", str(exe)],
                   check=True)
    return exe


def make_case(role="display"):
    display = t.Identity("SYNTHETIC-USB-display", "1234567890ab")
    watch = t.Identity("SYNTHETIC-USB-watch", "4567890abc12")
    pair = t.Pair(41, "41" * 16, b"Z" * 32, display, watch)
    signer = ec.generate_private_key(ec.SECP256R1())
    identity, board = (display, "cores3") if role == "display" else (watch, "stopwatch")
    reg = a.Registration(8, "22"*16, identity, board, s.public_point(signer))
    host = s.StageSession(8, reg)
    receiver = ec.generate_private_key(ec.SECP256R1())
    receiver_point = s.public_point(receiver)
    receiver_nonce = b"R"*32
    host_point = host.host_point()
    context = s.transcript(reg, host.host_nonce, receiver_nonce, host_point, receiver_point)
    signature = signer.sign(context, ec.ECDSA(hashes.SHA256()))
    encoded = [reg.device_id, reg.identity.serial, role, reg.identity.mac,
               host.host_nonce.hex(), receiver_nonce.hex(), host_point.hex(), receiver_point.hex(),
               receiver.private_numbers().private_value.to_bytes(32, "big").hex()]
    return host, pair, receiver_nonce, receiver_point, signature, encoded


@pytest.fixture
def case():
    return make_case()


def _test_decode(decoder, encoded, envelope):
    result = subprocess.run([decoder], input="\n".join([*encoded, envelope.hex(), ""]),
                            text=True, check=True, capture_output=True, timeout=5)
    return result.stdout.strip()


@pytest.mark.parametrize("role", ["display", "watch"])
def test_python_sender_opens_with_mbedtls_and_consumes_the_stage(decoder, role):
    host, pair, nonce, point, signature, encoded = make_case(role)
    sealed = host.stage(role, pair, nonce, point, signature)
    assert pair.key.hex().encode() not in sealed and pair.key not in sealed
    assert _test_decode(decoder, encoded, sealed) == "staged on fixture"
    with pytest.raises(t.FleetError, match="consumed"):
        host.stage("display", pair, nonce, point, signature)


def test_changed_transcript_or_tag_rejects(decoder, case):
    host, pair, nonce, point, signature, encoded = case
    sealed = host.stage("display", pair, nonce, point, signature)
    for pos, value in [(0, "23"*16), (1, "other-USB"), (2, "watch"), (3, pair.watch.mac), (4, "ff"*32), (5, "cc"*32)]:
        fields = list(encoded)
        fields[pos] = value
        assert _test_decode(decoder, fields, sealed) == "rejected"
    assert _test_decode(decoder, encoded, sealed[:-1]+bytes([sealed[-1]^1])) == "rejected"


def test_sender_rejects_substituted_ephemeral_key_and_owner(case):
    host, pair, nonce, point, signature, _ = case
    substituted = s.public_point(ec.generate_private_key(ec.SECP256R1()))
    with pytest.raises(t.FleetError, match="offer_rejected"):
        host.stage("display", pair, nonce, substituted, signature)
    unauthorized = replace(host, owner_id=9)
    with pytest.raises(t.FleetError, match="registration"):
        unauthorized.stage("display", pair, nonce, point, signature)


def test_authenticated_clear_or_mismatched_role_is_not_a_stage(decoder, case):
    host, pair, nonce, point, _, encoded = case
    context = s.transcript(host.registration, host.host_nonce, nonce, host.host_point(), point)
    for command in (f"fleet clear {pair.display.mac} {pair.generation} {pair.pair_id}",
                    f"fleet stage {pair.display.mac} watch {pair.generation} {pair.pair_id} {pair.watch.mac} {pair.key.hex()}"):
        sealed = s._seal(host._private, point, context, command.encode())
        assert _test_decode(decoder, encoded, sealed) == "rejected"
