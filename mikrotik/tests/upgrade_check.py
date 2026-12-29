#!/usr/bin/env python3
"""Upgrade a disposable baseline CHR to the candidate and check its configuration.

Runs inside the tester container, started by run.sh when compare.sh sets
CHR_UPGRADE_DIR. The only target it accepts is the lab's compose service
`chr`: there is no host option, and lab_guard runs before the first write.

Exit codes: 0 passed, 1 the upgrade failed, 2 environment failure, 3 usage.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import http.server
import os
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from chr_comparison import upgrade_record, write_json
from lab_guard import UnsafeLabTarget, assert_disposable_chr, validate_lab_environment
from routeros_version import Usage3Parser, validate_version

try:
    # A trap: the router answered and refused the command. Connection and
    # protocol errors are other classes.
    from routeros_api.exceptions import RouterOsApiCommunicationError as CommandError
except ImportError:  # the host-side unit tests run without the client library

    class CommandError(Exception):  # type: ignore[no-redef]
        pass

# What an operator sets by hand and an upgrade must not lose or rewrite. Every
# row is inert: the rule and the scheduler are disabled, the bridge has no
# ports, and the addresses are documentation ranges.
#   (label, menu path, property that identifies the row, values)
SEED = (
    ("bridge pu_ut_bridge", "/interface/bridge", "name", {"name": "pu_ut_bridge"}),
    (
        "address-list entry pu_ut_address",
        "/ip/firewall/address-list",
        "comment",
        {"list": "pu_ut_list", "address": "192.0.2.10", "comment": "pu_ut_address"},
    ),
    (
        "firewall filter pu_ut_rule",
        "/ip/firewall/filter",
        "comment",
        {
            "chain": "forward",
            "action": "drop",
            "src-address": "192.0.2.0/24",
            "disabled": "yes",
            "comment": "pu_ut_rule",
        },
    ),
    (
        "dns static pu_ut_dns",
        "/ip/dns/static",
        "comment",
        {"name": "pu-ut-upgrade.invalid", "address": "192.0.2.20", "comment": "pu_ut_dns"},
    ),
    (
        "script pu_ut_script",
        "/system/script",
        "name",
        {"name": "pu_ut_script", "source": ':log info "pu_ut upgrade check"'},
    ),
    (
        "scheduler pu_ut_scheduler",
        "/system/scheduler",
        "name",
        {
            "name": "pu_ut_scheduler",
            "interval": "1d",
            "on-event": ':log info "pu_ut upgrade check"',
            "disabled": "yes",
        },
    ),
)
IDENTITY = "pu_ut_upgrade"
CONNECT_TIMEOUT = 180.0
FETCH_TIMEOUT = 600.0
# Matches the healthcheck budget: under TCG a RouterOS boot takes minutes.
REBOOT_TIMEOUT = 1200.0
POLL_SECONDS = 2.0


class Failure(Exception):
    def __init__(self, state: str, reason: str):
        super().__init__(reason)
        self.state = state
        self.reason = reason


def _text(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key, "")
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else str(value)


def _rows(api: Any, path: str) -> list[dict[str, Any]]:
    return list(api.get_binary_resource(path).get())


def _encode(values: Mapping[str, str]) -> dict[str, bytes]:
    # get_binary_resource sends arguments as they are, so they must be bytes.
    return {key: value.encode("utf-8") for key, value in values.items()}


def seed(api: Any) -> None:
    api.get_binary_resource("/system/identity").call("set", _encode({"name": IDENTITY}))
    for _label, path, _key, values in SEED:
        api.get_binary_resource(path).call("add", _encode(values))


def _menu(api: Any, path: str) -> list[dict[str, Any]]:
    """The rows of one menu, none when the router refuses to print it."""
    try:
        return _rows(api, path)
    except CommandError:
        return []


def snapshot(api: Any) -> dict[str, dict[str, str] | None]:
    """The user-set properties of each seeded row, None where a row is gone."""
    identity = _menu(api, "/system/identity")
    name = _text(identity[0], "name") if len(identity) == 1 else ""
    found: dict[str, dict[str, str] | None] = {
        "identity": {"name": name} if name == IDENTITY else None
    }
    for label, path, key, values in SEED:
        matches = [row for row in _menu(api, path) if _text(row, key) == values[key]]
        found[label] = (
            {prop: _text(matches[0], prop) for prop in values} if len(matches) == 1 else None
        )
    return found


def diff_snapshots(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> tuple[list[str], list[str]]:
    lost = [label for label in before if after.get(label) is None]
    # A renamed identity is a change to the one singleton, not a missing row.
    changed = [
        label for label in before if after.get(label) is not None and after[label] != before[label]
    ]
    return lost, changed


def uptime_seconds(value: str) -> int | None:
    """RouterOS prints uptime as 1w2d3h4m5s, leaving out zero parts."""
    units = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
    total, number = 0, ""
    for char in value:
        if char.isdigit():
            number += char
        elif char in units and number:
            total += int(number) * units[char]
            number = ""
        else:
            return None
    return total if value and not number else None


def _is_version(reported: str, expected: str) -> bool:
    return reported == expected or reported.startswith(expected + " (")


def _resource(api: Any) -> Mapping[str, Any]:
    rows = _rows(api, "/system/resource")
    if len(rows) != 1:
        raise OSError("cannot read the RouterOS system resource")
    return rows[0]


@contextlib.contextmanager
def connect_router() -> Iterator[Any]:
    """One API session with the lab CHR. The guest may be slow, so no fixed wait."""
    import routeros_api

    validate_lab_environment(os.environ)
    pool = routeros_api.RouterOsApiPool(
        os.environ["ROUTEROS_HOST"],
        username=os.environ.get("ROUTEROS_USER", "admin"),
        password=os.environ.get("ROUTEROS_PASSWORD", ""),
        port=int(os.environ["ROUTEROS_PORT"]),
        plaintext_login=True,
        use_ssl=False,
    )
    pool.set_timeout(20)
    try:
        api = pool.get_api()
        api.set_timeout = pool.set_timeout
        yield api
    finally:
        with contextlib.suppress(Exception):
            pool.disconnect()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass


@contextlib.contextmanager
def serve_package(package: Path) -> Iterator[str]:
    """Serve the npk from the tester; the guest reaches it through QEMU user NAT."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        # No packet is sent: this only selects the address facing the lab network.
        probe.connect((socket.gethostbyname("chr"), 8728))
        address = probe.getsockname()[0]
    handler = functools.partial(_QuietHandler, directory=str(package.parent))
    server = http.server.ThreadingHTTPServer((address, 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://%s:%d/%s" % (address, server.server_address[1], package.name)
    finally:
        server.shutdown()
        server.server_close()


def _wait_for_api(
    connect: Callable[[], Any], clock: Callable[[], float], sleep: Callable[[float], None]
) -> None:
    deadline = clock() + CONNECT_TIMEOUT
    while True:
        try:
            with connect() as api:
                _resource(api)
            return
        except Exception:
            if clock() >= deadline:
                raise
            sleep(POLL_SECONDS)


def _wait_for_candidate(
    connect: Callable[[], Any],
    to_version: str,
    started: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> None:
    """Return once the CHR answers with the candidate version.

    Uptime shorter than the time since the reboot command proves the router
    restarted, even if polling never caught the API being away.
    """
    still_up = False
    while clock() - started < REBOOT_TIMEOUT:
        sleep(POLL_SECONDS)
        try:
            with connect() as api:
                info = _resource(api)
        except Exception:
            still_up = False
            continue
        version = _text(info, "version").strip()
        if _is_version(version, to_version):
            return
        uptime = uptime_seconds(_text(info, "uptime"))
        if uptime is not None and uptime < clock() - started:
            raise Failure("failed", "the CHR rebooted but did not run the candidate version")
        still_up = True
    # One dropped poll is not a restart: what counts is how the router looked last.
    if still_up:
        raise Failure("environment-failure", "the CHR did not restart when asked to")
    raise Failure("failed", "the CHR did not return with the candidate version in time")


def run_upgrade(
    package: Path,
    to_version: str,
    env: Mapping[str, str],
    connect: Callable[[], Any] = connect_router,
    serve: Callable[[Path], Any] = serve_package,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    from_version = env.get("EXPECT_ROUTEROS_VERSION", "")
    phase = "connect"
    digest = None
    lost: list[str] = []
    changed: list[str] = []

    def result(state: str, reason: str | None = None) -> dict[str, Any]:
        return upgrade_record(
            state,
            from_version,
            to_version,
            phase=phase,
            reason=reason,
            digest=digest,
            lost=lost,
            changed=changed,
        )

    try:
        validate_lab_environment(env)
        size = package.stat().st_size
        digest = hashlib.sha256(package.read_bytes()).hexdigest()
        _wait_for_api(connect, clock, sleep)
        with connect() as api:
            phase = "guard"
            assert_disposable_chr(api, env)
            phase = "seed"
            seed(api)
            before = snapshot(api)
            if None in before.values():
                raise Failure("environment-failure", "the seeded configuration did not read back")
            phase = "transfer"
            api.set_timeout(FETCH_TIMEOUT)
            with serve(package) as url:
                api.get_binary_resource("/tool").call(
                    "fetch", _encode({"url": url, "dst-path": package.name})
                )
            stored = [row for row in _rows(api, "/file") if _text(row, "name") == package.name]
            if len(stored) != 1 or _text(stored[0], "size") != str(size):
                raise Failure("environment-failure", "the package did not arrive whole on the CHR")
            phase = "reboot"
            api.set_timeout(20)
            started = clock()
            # The connection may drop before the reply arrives. The wait below
            # decides whether the router restarted.
            with contextlib.suppress(Exception):
                api.get_binary_resource("/system").call("reboot")
        _wait_for_candidate(connect, to_version, started, clock, sleep)
        phase = "verify"
        # Look again before reporting a difference or a dropped connection: the
        # router can lag behind its first boot.
        for attempt in range(3):
            if attempt:
                sleep(10)
            try:
                with connect() as api:
                    lost, changed = diff_snapshots(before, snapshot(api))
            except Exception:
                if attempt == 2:
                    raise
                continue
            if not lost and not changed:
                return result("passed")
        return result("failed", "configuration was lost or changed by the upgrade")
    except Failure as exc:
        return result(exc.state, exc.reason)
    except UnsafeLabTarget:
        return result("environment-failure", "the lab guard refused the target")
    except Exception as exc:
        # The type only: a RouterOS error message can quote configuration.
        return result("environment-failure", "unexpected %s" % type(exc).__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = Usage3Parser(description=__doc__)
    parser.add_argument("--package", required=True, help="candidate npk mounted into the tester")
    parser.add_argument("--to-version", required=True)
    parser.add_argument("--output", required=True, help="upgrade.json to write")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = run_upgrade(Path(args.package), validate_version(args.to_version), os.environ)
    write_json(Path(args.output), result)
    print("[upgrade] %s -> %s: %s" % (result["fromVersion"], args.to_version, result["state"]))
    if result["reason"]:
        print("[upgrade] phase %s: %s" % (result["phase"], result["reason"]))
    for label in ("lost", "changed"):
        for item in result[label]:
            print("[upgrade] %s: %s" % (label, item))
    return {"passed": 0, "failed": 1}.get(result["state"], 2)


if __name__ == "__main__":
    sys.exit(main())
