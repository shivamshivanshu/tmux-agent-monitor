"""Opt-in snapshots for individual tmux client terminals."""

import base64
import errno
import fcntl
import hashlib
import os
import re
import secrets
import shlex
import stat
import struct
import sys
import termios
import time
from bisect import bisect_right
from dataclasses import dataclass, replace
from typing import Literal, NotRequired, TypedDict

from . import codec, inventory, navigate
from .model import FeedMode, PaneRef, Phase, Row, WaitReason
from .tmux import Server, TmuxError, TmuxTimeout

PREFIX = b"\033]1337;SetUserVar=TMUX_AGENT_DESK_V1="
CLEAR = PREFIX + b"\a"
MAX_VALUE = 3072
DARWIN_TTY_CAPACITY = 1024
MAX_ROWS = 12
MAX_SEQ = 2**53 - 1


class FeedSummary(TypedDict):
    v: Literal[1]
    server: str
    seq: int
    waiting: int
    running: int
    unread: int
    oldest_running_s: int | None
    oldest_waiting_s: int | None
    oldest_unread_s: int | None


class AgentRow(TypedDict):
    id: str
    kind: str
    phase: str
    unread: bool
    reason: str | None
    elapsed_s: int
    notice_id: NotRequired[str]


class FeedDetail(FeedSummary):
    total: int
    rows: list[AgentRow]
    omitted: int


def reason(row: Row) -> str | None:
    state = row.state
    return state.rule if state.phase == Phase.WAITING and state.rule in WaitReason else None


def digest(value: object) -> str:
    return hashlib.sha256(codec.compact_json(value)).hexdigest()[:24]


def notice_id(server_id: str, row: Row) -> str:
    return digest((server_id, row.key, row.state.mark, row.state.since))


def signature(rows: list[Row]) -> str:
    return digest(sorted((r.key, r.state.kind, r.state.phase, r.state.since, r.state.unread, reason(r))
                         for r in rows))


def frames(rows: list[Row], server_id: str, seq: int, now: float, *,
           include_detail: bool = True, max_frame: int | None = None) -> dict[str, bytes]:
    def elapsed(row: Row) -> int:
        return min(2**31 - 1, max(0, int(now - row.state.since)))

    def value(payload: FeedSummary) -> bytes:
        return base64.b64encode(codec.compact_json(payload))

    ages: dict[str, list[int]] = {"W": [], "R": [], "D": []}
    for row in rows:
        bucket = ages.get(row.state.mark)
        if bucket is not None:
            bucket.append(elapsed(row))
    waiting, running, unread = ages["W"], ages["R"], ages["D"]
    counts = FeedSummary(v=1, server=server_id, seq=seq, waiting=len(waiting),
                         running=len(running), unread=len(unread), oldest_running_s=max(running, default=None),
                         oldest_waiting_s=max(waiting, default=None), oldest_unread_s=max(unread, default=None))
    summary = PREFIX + value(counts) + b"\a"
    if not include_detail:
        return {"summary": summary}

    items: list[AgentRow] = []
    for row in sorted(rows, key=navigate.priority)[:MAX_ROWS]:
        state = row.state
        item = AgentRow(id=digest((server_id, row.key)), kind=state.kind.value, phase=state.phase.value,
                        unread=state.mark == "D", reason=reason(row), elapsed_s=elapsed(row))
        if state.needs_attention:
            item["notice_id"] = notice_id(server_id, row)
        items.append(item)

    def encode(size: int) -> bytes:
        payload: FeedDetail = {**counts, "total": len(rows), "rows": items[:size], "omitted": len(rows) - size}
        return value(payload)

    limit = min(MAX_VALUE, max_frame - len(CLEAR)) if max_frame is not None else MAX_VALUE
    detail = encode(len(items))
    if len(detail) > limit:
        # Each row adds more bytes than the omitted count can lose.
        size = bisect_right(range(1, len(items)), limit, key=lambda n: len(encode(n)))
        if not size:
            return {"summary": summary, "detail": summary}
        detail = encode(size)
    return {"summary": summary, "detail": PREFIX + detail + b"\a"}


MAX_CLIENTS = 8
BUDGET = 0.25
RETRY_DELAY = 0.005
RETRY_RESERVE = 0.050
TTY = r"/dev/(?:pts/[0-9]{1,10}|tty[A-Za-z0-9]{1,16})"
CLIENT = re.compile(rf"{TTY}:[0-9]{{1,10}}:[0-9]{{1,20}}:{TTY}")
CLIENTS = ("list-clients", "-f", "#{==:#{client_control_mode},0}", "-F",
           "#{client_name}:#{client_pid}:#{client_created}:#{client_tty}")
ENABLED = "#{==:#{@am_wezterm_enabled},1}"
OPTION = "@am_wezterm"


def device(info: os.stat_result) -> str:
    if info.st_uid != os.getuid() or not stat.S_ISCHR(info.st_mode):
        raise TmuxError("unsafe client terminal")
    return f"{info.st_uid}:{info.st_dev}:{info.st_ino}:{info.st_rdev}"


@dataclass(frozen=True, slots=True)
class Attachment:
    mode: FeedMode | Literal["writing"]
    client: str
    device: str
    pending: bool = False
    alerts: bool = False

    @property
    def tty(self) -> str:
        return self.client.rsplit(":", 1)[1]


@dataclass(frozen=True, slots=True)
class Feed:
    server_id: str
    seq: int = 0
    ticks: int = 0
    signature: str = "-"
    clients: tuple[Attachment, ...] = ()

    def token(self, epoch: str) -> str:
        return " ".join((epoch, self.server_id, str(self.seq), str(self.ticks), self.signature,
                         *(f"{a.mode},{a.client},{a.device},{int(a.pending)}{'+' if a.alerts else ''}" for a in self.clients)))


def load(server: Server) -> Feed:
    return parse_feed(server.call("show", "-sqv", OPTION), server.epoch)


def parse_feed(token: str, expected_epoch: str) -> Feed:
    if not token:
        return Feed(secrets.token_hex(12))
    error = TmuxError("invalid WezTerm state, reload the monitor")
    if len(token) > 2048 or not re.fullmatch(
            r"[a-f0-9]{24} [a-f0-9]{24} [0-9]{1,16} [0-4] (-|[a-f0-9]{24})( [^ ]+)*", token):
        raise error
    epoch, sid, seq, ticks, signature, *entries = token.split(" ")
    if epoch != expected_epoch or int(seq) > MAX_SEQ or len(entries) > MAX_CLIENTS:
        raise error
    clients = []
    for item in entries:
        if not re.fullmatch(r"(summary|detail|writing)," + CLIENT.pattern
                            + r",[0-9]{1,20}(:[0-9]{1,20}){3},[01]\+?", item):
            raise error
        mode, client, identity, pending = item.split(",")
        clients.append(Attachment("writing" if mode == "writing" else FeedMode(mode), client, identity,
                                  pending.startswith("1"), pending.endswith("+")))
    feed = Feed(sid, int(seq), int(ticks), signature, tuple(clients))
    if (feed.token(epoch) != token or len({c.tty for c in clients}) != len(clients)
            or sum(c.alerts for c in clients) > 1):
        raise error
    # An interrupted write may have left an unterminated OSC on this terminal.
    return replace(feed, clients=tuple(a for a in clients if a.mode != "writing"))


def save(server: Server, feed: Feed) -> None:
    server.publish(shlex.join(["set", "-s", OPTION, feed.token(server.epoch)]),
                   "set -s @am_wezterm_enabled 1" if feed.clients else "set -su @am_wezterm_enabled")


def subscriptions(server: Server) -> tuple[Feed, tuple[Attachment, ...]]:
    # Format expansion can fall back to a pane option when the server has no consent.
    output = server.call(*CLIENTS, ";", "display", "-p", "feed", ";", "show", "-sqv", OPTION)
    clients, marker, token = ("\n" + output).partition("\nfeed")
    if not marker:
        raise TmuxError("missing WezTerm state")
    feed = parse_feed(token.removeprefix("\n"), server.epoch)
    live = clients.splitlines()
    result = []
    for entry in feed.clients:
        try:
            if live.count(entry.client) == 1 and device(os.lstat(entry.tty)) == entry.device:
                result.append(entry)
        except OSError, TmuxError:
            continue
    return feed, tuple(result)


def deliver(server: Server, feed: Feed, entry: Attachment, frame: bytes) -> int:
    reserved = replace(feed, clients=tuple(replace(a, mode="writing") if a == entry else a
                                           for a in feed.clients))

    def release() -> None:
        # A reservation left behind revokes the client, so clear it even when the shared deadline has passed.
        fresh = server.within(BUDGET)
        if fresh.call("display", "-p", ENABLED, ";", "show", "-sqv", OPTION) == "1\n" + reserved.token(server.epoch):
            save(fresh, feed)

    try:
        save(server, reserved)
        written = write_frame(server, reserved, entry, frame)
    except TmuxTimeout:
        # Every timed check comes before the write. A clear stays reserved because its client is opting out.
        if frame != CLEAR:
            release()
        raise
    if written in (0, len(frame)):
        release()
    return written


def write_frame(server: Server, reserved: Feed, entry: Attachment, frame: bytes) -> int:
    def attempt(fd: int) -> int | None:
        """Only known zero-byte backpressure returns None."""
        # Match the complete reservation and client after opening, including for clears.
        check = "#{&&:" + server.guard + "," + ENABLED + "}"
        reply = server.call(*CLIENTS, ";", "display", "-p", check, ";", "show", "-sqv", OPTION)
        clients, _, token = ("\n" + reply).partition("\n1\n")
        if token != reserved.token(server.epoch):
            raise TmuxError("WezTerm reservation changed")
        if (clients.splitlines().count(entry.client) != 1 or not os.isatty(fd)
                or device(os.fstat(fd)) != entry.device or device(os.lstat(entry.tty)) != entry.device):
            return 0
        if sys.platform == "darwin":
            queued, = struct.unpack("i", fcntl.ioctl(fd, termios.TIOCOUTQ, bytes(4)))
            if queued + len(frame) > DARWIN_TTY_CAPACITY:
                return None
        server.timeout()
        try:
            return os.write(fd, frame)
        except OSError as error:
            if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                return None
            raise

    try:
        fd = os.open(entry.tty, os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_NOFOLLOW)
        try:
            written = attempt(fd)
            if written is not None:
                return written
            if not frame.startswith(PREFIX) or server.timeout() < RETRY_DELAY + RETRY_RESERVE:
                return 0
            time.sleep(RETRY_DELAY)
            server.timeout()
            return attempt(fd) or 0
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
    except OSError:
        return 0


def clear(server: Server) -> None:
    server = replace(server, deadline=time.monotonic() + BUDGET)
    try:
        feed, clients = subscriptions(server)
        for entry in clients:
            if 0 < deliver(server, feed, entry, CLEAR) < len(CLEAR):
                feed = replace(feed, clients=tuple(a for a in feed.clients if a != entry))
    except TmuxError, OSError:
        pass


def client_prefix(client: inventory.Client) -> str:
    return f"{client.name}:{client.pid}:{client.created}:"


def configure(server: Server, mode: FeedMode | Literal["off"], name: str | None) -> str:
    if mode != "off" and mode not in FeedMode:
        raise TmuxError("invalid WezTerm mode")
    client = navigate.resolve(server, name)
    with server.writer():
        navigate.verify_client(server, client)
        prefix = client_prefix(client)
        matches = [c for c in server.call(*CLIENTS).splitlines() if c.startswith(prefix) and CLIENT.fullmatch(c)]
        if len(matches) != 1:
            raise TmuxError("client changed or unsafe terminal")
        identity, = matches
        tty = identity[len(prefix):]
        terminal = device(os.lstat(tty))
        feed, current = subscriptions(server)
        prior = next((a for a in current if a.client == identity), None)
        if prior and prior.mode == mode and server.call("display", "-p", ENABLED) == "1":
            return mode + " queued" if prior.pending or feed.signature == "-" else mode
        others = tuple(a for a in current if a.tty != tty)
        short = False
        if prior and (mode == "off" or (prior.mode == FeedMode.DETAIL and mode == FeedMode.SUMMARY)):
            try:
                short = 0 < deliver(server, feed, prior, CLEAR) < len(CLEAR)
            except TmuxError:
                if mode == "off" and server.current() and not any(a.tty == tty for a in load(server).clients):
                    return "off"
                raise
        if mode == "off" or short:
            updated = replace(feed, clients=others)
        else:
            if len(others) >= MAX_CLIENTS:
                raise TmuxError("too many WezTerm clients")
            selected = Attachment(mode, identity, terminal, alerts=prior.alerts if prior else False)
            updated = replace(feed, clients=(*others, selected), signature="-")
        save(server, updated)
        if load(server) != updated or server.call("display", "-p", ENABLED) != str(int(bool(updated.clients))):
            raise TmuxError("WezTerm consent change failed")
        if short:
            raise TmuxError("short terminal write, disabled WezTerm for this client")
        if mode == "off":
            return "off"
        sent = publish(server, 0)
        if not any(a.client == identity and a.mode == mode for a in load(server).clients):
            raise TmuxError("WezTerm client unavailable or revoked")
        return mode if identity in sent else mode + " queued"


def scan_panes(server: Server) -> tuple[bool, list[PaneRef]]:
    settled = "#{&&:#{m/r:^[0-9]+$,#{@am_last_scan}},#{&&:#{==:#{@am_cursor},},#{==:#{@am_scan_clean},1}}}"
    output = server.call("display", "-p", settled, ";", "list-panes", "-a", "-F", inventory.FORMAT)
    clean, _, panes = output.partition("\n")
    return clean == "1" and bool(panes), inventory.parse_panes(panes, strict=True)


def committed_rows(refs: list[PaneRef]) -> list[Row] | None:
    rows = []
    for ref in refs:
        if ref.dead:
            continue
        state = codec.decode(ref.record)
        if (ref.record and not state) or ref.mark != (state.mark if state else ""):
            return None
        if state:
            rows.append(Row(ref, state))
    return rows


def snapshot(server: Server) -> list[Row] | None:
    settled, refs = scan_panes(server)
    return committed_rows(refs) if settled else None


def publish(server: Server, period: int) -> set[str]:
    """Called under the writer. Count periodic ticks independently of sends."""
    sent: set[str] = set()
    bounded = replace(server, deadline=time.monotonic() + BUDGET)
    try:
        feed, clients = subscriptions(bounded)
        ticks = feed.ticks + bool(period)
        due = bool(period and ticks >= period)
        updated = replace(feed, clients=clients, ticks=0 if due else ticks,
                          signature="-" if due else feed.signature)
        if updated != feed:
            save(bounded, updated)
            feed = updated
        if not clients:
            return sent
        rows = snapshot(bounded)
        if rows is None:
            return sent
        current = signature(rows)
        recipients = [a for a in clients if a.pending or current != feed.signature]
        if not recipients:
            return sent
        if feed.seq == MAX_SEQ:
            feed = replace(feed, server_id=secrets.token_hex(12), seq=0)
        feed = replace(feed, seq=feed.seq + 1, signature="-")
        save(bounded, feed)
        output = frames(rows, feed.server_id, feed.seq, time.time(),
                        include_detail=any(a.mode == FeedMode.DETAIL for a in recipients),
                        max_frame=DARWIN_TTY_CAPACITY if sys.platform == "darwin" else None)
        for entry in recipients:
            frame = output[entry.mode]
            written = deliver(bounded, feed, entry, frame)
            if written == len(frame):
                sent.add(entry.client)
            elif written:
                feed = replace(feed, clients=tuple(a for a in feed.clients if a != entry))
        remaining = tuple(replace(a, pending=a.client not in sent) if a in recipients else a
                          for a in feed.clients)
        save(bounded, replace(feed, clients=remaining, signature=current))
    except OSError, TmuxError, ValueError:
        pass
    return sent
