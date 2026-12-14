"""Fleet USB v1 transaction core. No live opener, API, logging, or persistence.

An adapter must supply authenticated serial/eFuse evidence for the *opened*
handle, not from a TTY name or from the unauthenticated status reply.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
import secrets
from typing import Protocol

BOARDS = {"display": "cores3", "watch": "stopwatch"}
MAX_GEN = 2**32 - 1
REPLY = re.compile(
    rb"fleet v=1 board=(cores3|stopwatch) (ok|unchanged) "
    rb"active=(0|[1-9][0-9]{0,9}) staged=(0|[1-9][0-9]{0,9}) floor=(0|[1-9][0-9]{0,9})\r?\n"
)


class FleetError(Exception):
    """A fixed diagnostic; never includes raw device data or wire commands."""


@dataclass(frozen=True)
class Identity:
    serial: str
    mac: str


class OpenedPort(Protocol):
    def identity(self) -> Identity: ...
    def exchange(self, command: bytes) -> bytes: ...


@dataclass(frozen=True)
class Status:
    active: int
    staged: int
    floor: int


@dataclass(frozen=True)
class Pair:
    generation: int
    pair_id: str = field(repr=False)
    key: bytes = field(repr=False)
    display: Identity
    watch: Identity


@dataclass(frozen=True)
class Outcome:
    complete: bool
    confirmed: tuple[str, ...]
    retryable: bool


def _identity(identity: Identity) -> None:
    if not identity.serial or not re.fullmatch(r"[0-9a-f]{12}", identity.mac) or not int(identity.mac, 16):
        raise FleetError("unverified_identity")


def _exchange(port: OpenedPort, expected: Identity, role: str, command: bytes) -> Status:
    try:
        if port.identity() != expected:
            raise FleetError("identity_changed")
        reply = port.exchange(command)
        if port.identity() != expected:
            raise FleetError("identity_changed")
    except Exception:
        # Do not propagate transport exception strings (they may echo input).
        raise FleetError("serial_exchange_failed") from None
    match = REPLY.fullmatch(reply) if isinstance(reply, bytes) and len(reply) <= 112 else None
    if match is None or match[1].decode() != BOARDS[role]:
        raise FleetError("unexpected_firmware_reply")
    active, staged, floor = map(int, match.groups()[2:])
    if max(active, staged, floor) > MAX_GEN or active not in (0, floor) or (staged and staged <= floor):
        raise FleetError("unexpected_firmware_state")
    return Status(active, staged, floor)


def _ports(display: Identity, watch: Identity, display_port: OpenedPort, watch_port: OpenedPort):
    _identity(display)
    _identity(watch)
    if display.serial == watch.serial or display.mac == watch.mac or display_port is watch_port:
        raise FleetError("duplicate_device")
    return (("display", display, watch, display_port), ("watch", watch, display, watch_port))


def _status(port: OpenedPort, identity: Identity, role: str) -> Status:
    return _exchange(port, identity, role, b"fleet status\n")


def prepare(display: Identity, watch: Identity, display_port: OpenedPort, watch_port: OpenedPort) -> Pair:
    ports = _ports(display, watch, display_port, watch_port)
    statuses = [_status(port, device, role) for role, device, _, port in ports]
    if any(s.staged for s in statuses):
        raise FleetError("pending_pair_requires_recovery")
    generation = max(s.floor for s in statuses) + 1
    if generation > MAX_GEN:
        raise FleetError("generation_exhausted")
    return Pair(generation, secrets.token_hex(16), secrets.token_bytes(32), display, watch)


def apply(pair: Pair, display_port: OpenedPort, watch_port: OpenedPort) -> Outcome:
    """Stage both before committing either. Reuse the exact same Pair on retry."""
    ports = _ports(pair.display, pair.watch, display_port, watch_port)
    confirmed = []
    try:
        statuses = [_status(port, device, role) for role, device, _, port in ports]
        if any(s.floor > pair.generation or s.staged not in (0, pair.generation) for s in statuses):
            raise FleetError("different_pair_pending")
        for role, device, peer, port in ports:
            cmd = f"fleet stage {device.mac} {role} {pair.generation} {pair.pair_id} {peer.mac} {pair.key.hex()}\n"
            state = _exchange(port, device, role, cmd.encode("ascii"))
            if state.active == pair.generation:
                confirmed.append(role)
            elif state.staged != pair.generation:
                raise FleetError("stage_not_confirmed")
        for role, device, _, port in ports:
            state = _exchange(port, device, role, f"fleet commit {device.mac} {pair.generation} {pair.pair_id}\n".encode("ascii"))
            if state.active != pair.generation or state.staged:
                raise FleetError("commit_not_confirmed")
            if role not in confirmed:
                confirmed.append(role)
    except FleetError:
        # A missing ack does not establish the device's state.
        return Outcome(False, tuple(confirmed), True)
    return Outcome(True, tuple(confirmed), False)


def clear(pair: Pair, display_port: OpenedPort, watch_port: OpenedPort) -> Outcome:
    """Clear this confirmed pair. Never discard a different staged rekey."""
    ports = _ports(pair.display, pair.watch, display_port, watch_port)
    confirmed = []
    try:
        statuses = [_status(port, device, role) for role, device, _, port in ports]
        if any(s.floor != pair.generation or s.staged for s in statuses):
            raise FleetError("different_pair_pending")
        # First authenticate the still-active records against the exact existing
        # pair using firmware's idempotent stage branch. With equal floor it
        # cannot write; a different pair at the same generation returns stale.
        for (role, device, peer, port), previous in zip(ports, statuses):
            if previous.active:
                cmd = f"fleet stage {device.mac} {role} {pair.generation} {pair.pair_id} {peer.mac} {pair.key.hex()}\n"
                status = _exchange(port, device, role, cmd.encode("ascii"))
                if status != previous:
                    raise FleetError("clear_pair_unconfirmed")
        for role, device, _, port in ports:
            state = _exchange(port, device, role, f"fleet clear {device.mac} {pair.generation} {pair.pair_id}\n".encode("ascii"))
            if state != Status(0, 0, pair.generation):
                raise FleetError("clear_not_confirmed")
            confirmed.append(role)
    except FleetError:
        return Outcome(False, tuple(confirmed), True)
    return Outcome(True, tuple(confirmed), False)
