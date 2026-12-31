#!/usr/bin/env python3
"""Find and record the RouterOS version exercised by the CHR test suite."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import BinaryIO

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
VERSION_FILE = HERE / "routeros-version.env"
CHANNEL_FEEDS = {
    "stable": "https://download.mikrotik.com/routeros/latest-stable.rss",
    "long-term": "https://download.mikrotik.com/routeros/latest-long-term.rss",
}
PROMOTABLE_CHANNEL = "stable"
# Files the bump rewrites when the pin moves.
#
# Nothing under .github/workflows/ may be listed here. GITHUB_TOKEN is refused
# when it pushes a branch touching a workflow file - "refusing to allow a GitHub
# App to create or update workflow ... without `workflows` permission` - and
# that permission cannot be granted from a workflow's own permissions block. A
# single version number in a chr.yml comment was enough to stop the bump branch
# from being pushed at all. Version references belong in documentation, or in
# routeros-version.env, which is the pin itself.
DOCUMENTATION_FILES = (
    Path("README.md"),
    Path("mikrotik/README.md"),
    Path("mikrotik/tests/README.md"),
    Path("docs/platforms/mikrotik.md"),
    Path("docs/contributing/testing.md"),
    Path("docs/platforms/routeros-compatibility.md"),
)
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+(?:\.[0-9]+)?$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# The 7.24.x CHR archives are upwards of 100 MB. This is two orders of
# magnitude below that on purpose: it exists to reject an error page served
# under a 200, not to hold any release to a size.
MINIMUM_CHR_ARCHIVE_BYTES = 8 * 1024 * 1024
# Every .vdi.zip opens with a ZIP local file header. Unlike Content-Type and
# size, this is a property of the bytes being hashed, so it also catches an
# error page served as application/xml or a CDN handing back the wrong object.
ZIP_SIGNATURE = b"PK\x03\x04"
# The x86_64 RouterOS package the CHR upgrade check installs. Its header magic,
# and a floor well below any release, serve the same purpose as the two above.
NPK_SIGNATURE = b"\x1e\xf1\xd0\xba"
MINIMUM_NPK_BYTES = 4 * 1024 * 1024
# Several times the largest archive. It stops an endless body filling the disk.
MAXIMUM_DOWNLOAD_BYTES = 512 * 1024 * 1024
# Seconds; the wait before retry n on the same host is n times this, the linear
# backoff wget applies between its --tries.
RETRY_DELAY_SECONDS = 2.0
# A client error that another request to the same host cannot change. 408 and
# 429 are the 4xx a server sends when a retry is exactly what it wants.
RETRYABLE_CLIENT_ERRORS = frozenset({408, 429})
# The bracket holds every channel the release currently sits in, not one. A
# release is promoted through them over time, so 7.24 was published as
# "RouterOS 7.24 [stable, testing, development]" and this pattern — which
# demanded a single token — failed the whole workflow at its first step.
# Capture the list and check membership rather than equality.
RSS_TITLE_RE = re.compile(
    r"^RouterOS (?P<version>[0-9]+\.[0-9]+(?:\.[0-9]+)?) "
    r"\[(?P<channels>[a-z][a-z0-9 ,-]*)\]$"
)


class ReleaseError(RuntimeError):
    """The upstream release data or local version state is invalid."""


def validate_version(value: str) -> str:
    value = value.strip()
    if not VERSION_RE.fullmatch(value):
        raise ReleaseError(f"invalid RouterOS version: {value!r}")
    return value


def validate_sha256(value: str) -> str:
    value = value.strip().lower()
    if not SHA256_RE.fullmatch(value):
        raise ReleaseError(f"invalid SHA-256 digest: {value!r}")
    return value


def read_pinned_sha256(path: Path = VERSION_FILE) -> str:
    """The recorded digest, or '' when none has been recorded yet."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ReleaseError(f"cannot read {path}: {exc}") from exc
    values = [line.split("=", 1)[1] for line in lines if line.startswith("ROUTEROS_SHA256=")]
    if len(values) > 1:
        raise ReleaseError(f"{path} must contain at most one ROUTEROS_SHA256 entry")
    if not values or not values[0].strip():
        return ""
    return validate_sha256(values[0])


def _write_pinned_sha256(digest: str, path: Path = VERSION_FILE) -> None:
    digest = validate_sha256(digest)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if any(line.startswith("ROUTEROS_SHA256=") for line in lines):
        lines = [
            f"ROUTEROS_SHA256={digest}" if line.startswith("ROUTEROS_SHA256=") else line
            for line in lines
        ]
    else:
        # Appended rather than rejected: a version file predating the checksum
        # pin is still valid input, and refusing it would strand the very bump
        # that introduces the digest.
        lines.append(f"ROUTEROS_SHA256={digest}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class IncompleteDownload(ReleaseError):
    """The transfer did not deliver a whole CHR archive."""


def _stream_sha256(
    url: str,
    timeout: int,
    sink: BinaryIO | None = None,
    signature: bytes = ZIP_SIGNATURE,
    signature_name: str = "ZIP",
    floor: int | None = None,
    what: str = "CHR archive",
) -> tuple[str, int]:
    """Hash one URL's body, refusing to return a digest for a partial transfer.

    Nothing below urllib establishes that a body arrived whole, and this is
    the one place in the project where that matters: the digest becomes the
    pin for an image that boots as a kernel with the repository mounted.

    http.client.HTTPResponse.read(amt) returns b"" and closes the connection
    when a Content-Length body is cut short, rather than raising - the stdlib
    says so in a comment, deliberately, for compatibility. So a chunk loop
    reads a truncated body to what looks like EOF and hashes it without error.
    Two scheduled runs recorded two different digests for the same
    chr-7.24.4.vdi.zip that way, four days apart, and each then failed the
    Dockerfile's own sha256sum -c against wget's complete download. An
    immutable artifact has one digest; a short read had been producing a
    confident answer about however many bytes happened to arrive.

    Chunked responses are left to the stdlib, which does raise IncompleteRead
    for them. A body with neither a length nor chunk framing ends when the
    connection does, so a dropped connection is indistinguishable from the end
    of the file and no digest is worth returning.

    The type, size floor and ZIP signature cover the other way a short body
    reaches here intact: an error or interstitial page served under a 200 with
    a correct Content-Length is complete by every test above, and would be
    hashed and pinned as though it were the image. The floor is a sanity bound,
    not an assertion about any release's size. The signature is the one of the
    three that reads the body rather than what the server says about it.

    Whatever the headers already rule out is refused before the body is read,
    so a mirror answering with a page costs one round trip per attempt rather
    than a download the size of the image.

    The defaults describe the CHR archive. fetch_package passes the npk's
    signature and floor, and a `sink` that receives the bytes being hashed.
    """
    floor = MINIMUM_CHR_ARCHIVE_BYTES if floor is None else floor
    request = urllib.request.Request(url, headers={"User-Agent": "ops-toolbox/1"})
    digest = hashlib.sha256()
    received = 0
    head = b""
    with urllib.request.urlopen(request, timeout=timeout) as response:
        # urllib follows a redirect from https to plain http without a word.
        if url.startswith("https://") and not response.geturl().startswith("https://"):
            raise IncompleteDownload("redirected away from HTTPS")
        declared = response.headers.get("Content-Length")
        content_type = response.headers.get("Content-Type", "")
        chunked = bool(getattr(response, "chunked", False))
        expected = None
        if declared is not None:
            try:
                expected = int(declared)
            except ValueError:
                raise IncompleteDownload(
                    f"unreadable Content-Length {declared!r}"
                ) from None
        elif not chunked:
            raise IncompleteDownload("no Content-Length and no chunked framing")
        if content_type.split(";", 1)[0].strip().lower().startswith("text/"):
            raise IncompleteDownload(f"served {content_type!r}, not an archive")
        if expected is not None and expected < floor:
            raise IncompleteDownload(
                f"{expected} bytes is too small to be a {what} (floor {floor})"
            )
        for chunk in iter(lambda: response.read(1024 * 1024), b""):
            if len(head) < len(signature):
                head += chunk[: len(signature) - len(head)]
                if len(head) == len(signature) and head != signature:
                    raise IncompleteDownload(
                        f"body starts with {head!r}, not a {signature_name} signature"
                    )
            received += len(chunk)
            if received > MAXIMUM_DOWNLOAD_BYTES:
                raise IncompleteDownload(f"body exceeds {MAXIMUM_DOWNLOAD_BYTES} bytes")
            digest.update(chunk)
            if sink is not None:
                sink.write(chunk)
    if expected is not None and received != expected:
        raise IncompleteDownload(
            f"transfer ended after {received} of {expected} bytes"
        )
    if head != signature:
        raise IncompleteDownload(
            f"body starts with {head!r}, not a {signature_name} signature"
        )
    if received < floor:
        raise IncompleteDownload(
            f"{received} bytes is too small to be a {what} (floor {floor})"
        )
    return digest.hexdigest(), received


def compute_sha256(
    version: str,
    timeout: int = 300,
    attempts: int = 3,
    retry_delay: float = RETRY_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Stream the CHR archive and hash it without holding it in memory.

    Tries the same hosts as the Dockerfile, in the same order, so a digest can
    be recorded for anything the build is capable of downloading, and retries
    each host the way the Dockerfile's `wget --tries=3` does - after a pause
    that grows with each attempt, because a retry fired the instant a CDN edge
    cut a transfer usually reaches the same edge in the same state. A
    truncated transfer is transient; failing the scheduled release check on
    the first one would trade a wrong answer for a needless red run.

    A 4xx other than 408 or 429 is not transient: a version that is not
    published yet answers 404 however often it is asked. Such a host is left
    for the next one at once, rather than spending its remaining attempts.

    The host and byte count go to stderr, never stdout: `record-hash --print`
    is assigned directly in the workflow, so stdout carries the digest alone.
    A digest that cannot be traced to a host is what made two mirrors serving
    two bodies indistinguishable from a truncated download.
    """
    digest, received, url = _with_retries(
        chr_download_urls(version),
        lambda url: _stream_sha256(url, timeout),
        "CHR archive",
        attempts,
        retry_delay,
        sleep,
    )
    print(f"hashed {received} bytes from {url}", file=sys.stderr)
    return digest


def _with_retries(
    urls: Sequence[str],
    transfer: Callable[[str], tuple[str, int]],
    what: str,
    attempts: int,
    retry_delay: float,
    sleep: Callable[[float], None],
) -> tuple[str, int, str]:
    """Run `transfer` on each host in turn until one delivers the whole body."""
    errors = []
    for url in urls:
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                sleep(retry_delay * (attempt - 1))
            try:
                digest, received = transfer(url)
            except urllib.error.HTTPError as exc:
                errors.append(f"{url} (attempt {attempt}/{attempts}): HTTP {exc.code}")
                if 400 <= exc.code < 500 and exc.code not in RETRYABLE_CLIENT_ERRORS:
                    break
                continue
            except (OSError, http.client.HTTPException, IncompleteDownload) as exc:
                errors.append(f"{url} (attempt {attempt}/{attempts}): {exc}")
                continue
            return digest, received, url
    raise ReleaseError(f"cannot download the {what}: " + "; ".join(errors))


def fetch_package(
    version: str,
    output: Path,
    timeout: int = 300,
    attempts: int = 3,
    retry_delay: float = RETRY_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Download the x86_64 npk to `output` and return its SHA-256.

    TLS and the completeness checks are all the integrity there is: nothing
    publishes a checksum to compare against. `output` appears only once the
    whole body has passed them.
    """
    partial = output.with_name(output.name + ".partial")

    def transfer(url: str) -> tuple[str, int]:
        with open(partial, "wb") as sink:
            return _stream_sha256(
                url,
                timeout,
                sink=sink,
                signature=NPK_SIGNATURE,
                signature_name="NPK",
                floor=MINIMUM_NPK_BYTES,
                what="RouterOS package",
            )

    try:
        digest, received, url = _with_retries(
            npk_download_urls(version),
            transfer,
            "RouterOS package",
            attempts,
            retry_delay,
            sleep,
        )
        os.replace(partial, output)
    finally:
        if partial.exists():
            partial.unlink()
    print(f"downloaded {received} bytes from {url}", file=sys.stderr)
    return digest


def version_key(value: str) -> tuple[int, int, int]:
    parts = [int(part) for part in validate_version(value).split(".")]
    parts.extend([0] * (3 - len(parts)))
    return parts[0], parts[1], parts[2]


def require_promotable_channel(channel: str) -> None:
    """Reject channels that must not replace the canonical compatibility pin."""
    if channel != PROMOTABLE_CHANNEL:
        raise ReleaseError(
            f"channel {channel!r} is available only for check-only testing; "
            f"version bumps must use {PROMOTABLE_CHANNEL!r}"
        )


def read_pinned_version(path: Path = VERSION_FILE) -> str:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ReleaseError(f"cannot read {path}: {exc}") from exc
    values = [line.split("=", 1)[1] for line in lines if line.startswith("ROUTEROS_VERSION=")]
    if len(values) != 1:
        raise ReleaseError(f"{path} must contain exactly one ROUTEROS_VERSION entry")
    return validate_version(values[0])


def parse_release_feed(payload: bytes, channel: str) -> str:
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ReleaseError(f"invalid RouterOS release RSS: {exc}") from exc
    title = root.findtext("./channel/item/title", default="").strip()
    match = RSS_TITLE_RE.fullmatch(title)
    if not match:
        raise ReleaseError(f"unexpected RouterOS release title: {title!r}")
    channels = {c.strip() for c in match.group("channels").split(",") if c.strip()}
    if channel not in channels:
        raise ReleaseError(
            f"release feed returned channels {sorted(channels)!r}, expected {channel!r}"
        )
    return validate_version(match.group("version"))


def fetch_latest_version(channel: str, timeout: int = 30) -> str:
    url = CHANNEL_FEEDS[channel]
    request = urllib.request.Request(url, headers={"User-Agent": "ops-toolbox/1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except (OSError, urllib.error.URLError) as exc:
        raise ReleaseError(f"cannot fetch {url}: {exc}") from exc
    return parse_release_feed(payload, channel)


def chr_download_urls(version: str) -> list[str]:
    """Both hosts the Dockerfile tries, in the same order.

    The build falls back to the CDN for rc/beta builds, so hashing only the
    primary host would fail to record a digest for an archive the build would
    happily have used.
    """
    checked = validate_version(version)
    return [
        f"https://{host}/routeros/{checked}/chr-{checked}.vdi.zip"
        for host in ("download.mikrotik.com", "cdn.mikrotik.com")
    ]


def chr_download_url(version: str) -> str:
    return chr_download_urls(version)[0]


def npk_download_urls(version: str) -> list[str]:
    checked = validate_version(version)
    return [
        f"https://{host}/routeros/{checked}/routeros-{checked}.npk"
        for host in ("download.mikrotik.com", "cdn.mikrotik.com")
    ]


def verify_chr_download(version: str, timeout: int = 30) -> None:
    url = chr_download_url(version)
    request = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": "ops-toolbox/1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise ReleaseError(f"CHR archive returned HTTP {response.status}: {url}")
    except (OSError, urllib.error.URLError) as exc:
        raise ReleaseError(f"CHR archive is unavailable for {version}: {exc}") from exc


def _replace_documented_version(
    repo_root: Path,
    current: str,
    target: str,
    files: Iterable[Path] = DOCUMENTATION_FILES,
) -> None:
    # Anchored, not a bare str.replace. An unanchored replace of a two-part pin
    # such as "7.23" also rewrites the "7.23.3" occurrences around it, turning
    # them into "7.24.3". A trailing sentence period is allowed, while
    # a period followed by another version component is not.
    pattern = re.compile(rf"(?<![0-9.]){re.escape(current)}(?![0-9]|\.[0-9])")
    # Results measured on a particular CHR remain evidence for that release.
    # The bump has tested the new pin, but it has not re-run the experiments
    # described in those paragraphs (notably failed upgrade checks).
    historical = re.compile(
        rf"(?i)\bmeasured on (?:a|the)?\s*{re.escape(current)}\b"
        rf"|\bthe suite runs it end to end on the {re.escape(current)}\b"
        rf"|\bon {re.escape(current)} a failed check\b"
    )
    compact_current = current.replace(".", "")
    compact_target = target.replace(".", "")
    toc_link = re.compile(r"\[(?P<label>[^\]\n]+)\]\(#(?P<anchor>[^)\n]+)\)")
    updates = []
    for relative in files:
        path = repo_root / relative
        text = path.read_text(encoding="utf-8")
        # The compatibility page preserves dated candidate-test evidence. Only
        # advance its canonical pin row; do not rewrite historical test results,
        # versioned branch names or links when subsequent releases arrive.
        if relative == Path("docs/platforms/routeros-compatibility.md"):
            old_marker = f"| Canonical integration version | **{current}** "
            new_marker = f"| Canonical integration version | **{target}** "
            if text.count(old_marker) != 1:
                raise ReleaseError(
                    f"expected exactly one canonical pin for {current!r} in {relative}"
                )
            updates.append((path, text.replace(old_marker, new_marker, 1)))
            continue
        if not pattern.search(text):
            raise ReleaseError(f"expected {current!r} in {relative}; refusing partial bump")
        protected = tuple(match.span() for match in historical.finditer(text))

        def replace_version(
            match: re.Match[str], protected_ranges: tuple[tuple[int, int], ...] = protected
        ) -> str:
            if any(start <= match.start() < end for start, end in protected_ranges):
                return current
            return target

        rewritten = pattern.sub(replace_version, text)

        # GitHub removes punctuation in heading slugs: 7.24.2 -> 7242.
        # Update a fragment only when its link label was bumped, leaving
        # unrelated numeric anchors (and older historical links) alone.
        def replace_toc_link(match: re.Match[str]) -> str:
            label, anchor = match.group("label", "anchor")
            if target not in label or compact_current not in anchor:
                return match.group()
            return f"[{label}](#{anchor.replace(compact_current, compact_target)})"

        updates.append((path, toc_link.sub(replace_toc_link, rewritten)))
    for path, text in updates:
        path.write_text(text, encoding="utf-8")


# Keep a Changelog's section order. Used to place a "### Changed" heading among
# whatever the Unreleased section already has, rather than demanding it be first.
CHANGELOG_SECTIONS = (
    "Added",
    "Changed",
    "Deprecated",
    "Removed",
    "Fixed",
    "Security",
)


def _unreleased_span(text: str) -> tuple[int, int]:
    """Character range of the Unreleased section body, heading excluded."""
    # [ \t]* not \s*: the latter is greedy across newlines, so end() lands past
    # the blank lines and the caller reinserts its own, producing two in a row.
    heading = re.search(r"^## \[Unreleased\][ \t]*$", text, re.MULTILINE)
    if not heading:
        raise ReleaseError("CHANGELOG.md has no '## [Unreleased]' heading")
    start = heading.end()
    following = re.search(r"^## ", text[start:], re.MULTILINE)
    return start, start + following.start() if following else len(text)


def _add_changelog_entry(repo_root: Path, current: str, target: str) -> None:
    path = repo_root / "CHANGELOG.md"
    text = path.read_text(encoding="utf-8")
    entry = (
        f"- RouterOS CHR compatibility was bumped from {current} to {target} after "
        "the full Docker integration suite passed.\n"
    )

    # This used to require the literal "## [Unreleased]\n\n### Changed\n\n",
    # which meant Changed had to be the *first* subsection. It never was, so the
    # bump step could not have worked even once the candidate test was fixed -
    # any ordinary "### Added" entry above it was enough to break the release
    # automation. Find the section wherever it sits, and create it in Keep a
    # Changelog order when it is absent.
    start, end = _unreleased_span(text)
    body = text[start:end]

    # [ \t]* rather than \s*, so end() lands at the end of the heading line
    # instead of somewhere inside the blank lines after it. Getting that wrong
    # put a blank line between two list items, which markdownlint fails as
    # MD012 - a bump that turns the repository red is not a working bump.
    existing = re.search(r"^### Changed[ \t]*$", body, re.MULTILINE)
    if existing:
        rest = body[existing.end() :].lstrip("\n")
        # A blank line after the heading, the entry, then whatever was there.
        # A following heading needs its own blank line; a bullet must not have
        # one, or the list splits in two.
        separator = "\n" if rest.startswith("#") or not rest else ""
        new_body = body[: existing.end()] + "\n\n" + entry + separator + rest
    else:
        section = "### Changed\n\n" + entry
        later = None
        for name in CHANGELOG_SECTIONS[CHANGELOG_SECTIONS.index("Changed") + 1 :]:
            later = re.search(rf"^### {name}[ \t]*$", body, re.MULTILINE)
            if later:
                break
        if later:
            new_body = body[: later.start()] + section + "\n" + body[later.start() :]
        else:
            new_body = body.rstrip("\n") + "\n\n" + section
            if end < len(text):
                new_body += "\n"

    path.write_text(text[:start] + new_body + text[end:], encoding="utf-8")


def bump_version(target: str, repo_root: Path = REPO_ROOT, digest: str | None = None) -> None:
    """Bump the pin, the docs and the changelog.

    `digest` exists so this stays unit-testable: passing one skips the download,
    which is the only part of a bump that needs the network.
    """
    target = validate_version(target)
    version_file = repo_root / VERSION_FILE.relative_to(REPO_ROOT)
    current = read_pinned_version(version_file)
    if version_key(target) <= version_key(current):
        raise ReleaseError(f"target {target} must be newer than the pinned version {current}")
    changelog = repo_root / "CHANGELOG.md"
    # Fail before the download rather than after it. Only the heading is
    # required now; the Changed section is created if it is not there.
    _unreleased_span(changelog.read_text(encoding="utf-8"))
    # Hash the new archive before touching anything. A bump that moved the
    # version but left the old digest behind would fail every subsequent CHR
    # build with a checksum mismatch that looks like a supply-chain alarm.
    digest = validate_sha256(digest) if digest else compute_sha256(target)

    _replace_documented_version(repo_root, current, target)
    _add_changelog_entry(repo_root, current, target)
    text = version_file.read_text(encoding="utf-8")
    version_file.write_text(
        text.replace(f"ROUTEROS_VERSION={current}", f"ROUTEROS_VERSION={target}"),
        encoding="utf-8",
    )
    _write_pinned_sha256(digest, version_file)


def _check(args: argparse.Namespace) -> int:
    if args.for_version_bump:
        require_promotable_channel(args.channel)
    current = read_pinned_version()
    latest = validate_version(args.version) if args.version else fetch_latest_version(args.channel)
    if not args.skip_download_check:
        verify_chr_download(latest)
    update_available = version_key(latest) > version_key(current)
    if args.format == "github":
        print(f"current={current}")
        print(f"latest={latest}")
        print(f"update_available={str(update_available).lower()}")
        print(f"channel={args.channel}")
    else:
        state = "newer release available" if update_available else "no newer release"
        print(f"RouterOS {args.channel}: current={current} latest={latest} ({state})")
        print(f"CHR archive: {chr_download_url(latest)}")
    return 0


def _record_hash(args: argparse.Namespace) -> int:
    version = validate_version(args.version) if args.version else read_pinned_version()
    digest = compute_sha256(version)
    # --print exists for the candidate test, which needs the digest of a version
    # this repository has never pinned and must not rewrite the pin to get it.
    # Bare digest on stdout so a caller can assign it directly.
    if args.print_only:
        print(digest)
        return 0
    _write_pinned_sha256(digest)
    print(f"recorded SHA-256 for RouterOS {version}: {digest}")
    return 0


def _fetch_package(args: argparse.Namespace) -> int:
    print(fetch_package(validate_version(args.version), Path(args.output)))
    return 0


class Usage3Parser(argparse.ArgumentParser):
    """An ArgumentParser that exits 3 on a usage error, the way the rest of the
    tree does.

    CONTRIBUTING.md spends exit 3 on invalid usage and 2 on a wrong
    environment; argparse's own 2 blurred the two. Subparsers inherit the
    class, so `check`, `bump` and `record-hash` exit 3 on a bad flag too.

    Copied rather than shared, like require_value() in the shell scripts: what
    is asserted about the copies is their contract, not their bytes.
    """

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(3, "%s: error: %s\n" % (self.prog, message))


def build_parser() -> argparse.ArgumentParser:
    parser = Usage3Parser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    check = subparsers.add_parser("check", help="resolve the newest RouterOS release")
    check.add_argument("--channel", choices=sorted(CHANNEL_FEEDS), default="stable")
    check.add_argument("--version", help="test an explicit version instead of reading RSS")
    check.add_argument("--skip-download-check", action="store_true")
    check.add_argument("--format", choices=("text", "github"), default="text")
    check.add_argument(
        "--for-version-bump",
        action="store_true",
        help="require a channel allowed to replace the canonical version pin",
    )
    check.set_defaults(func=_check)

    bump = subparsers.add_parser("bump", help="update the pinned and documented version")
    bump.add_argument("version")
    bump.add_argument(
        "--digest",
        help="record this SHA-256 instead of downloading again; pass the digest "
        "the candidate test actually ran against",
    )
    bump.set_defaults(func=lambda args: (bump_version(args.version, digest=args.digest), 0)[1])

    record = subparsers.add_parser(
        "record-hash",
        help="download the pinned CHR archive and record its SHA-256",
    )
    record.add_argument(
        "--version",
        help="hash this version instead of the currently pinned one",
    )
    record.add_argument(
        "--print",
        dest="print_only",
        action="store_true",
        help="print the digest instead of writing it to the version file",
    )
    record.set_defaults(func=_record_hash)

    package = subparsers.add_parser(
        "fetch-package",
        help="download the x86_64 RouterOS package and print its SHA-256",
    )
    package.add_argument("--version", required=True)
    package.add_argument("--output", required=True, help="file to write")
    package.set_defaults(func=_fetch_package)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ReleaseError, OSError) as exc:
        print(f"routeros_version.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
