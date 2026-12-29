"""Tests for the RouterOS release resolver and version bumper."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import re
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = REPO_ROOT / "mikrotik" / "tests" / "routeros_version.py"
SPEC = importlib.util.spec_from_file_location("routeros_version", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
routeros_version = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(routeros_version)

# Any valid-shaped digest; these tests never touch the network.
DIGEST = "a" * 64


def write_documentation_fixture(root: Path, version: str) -> None:
    """Produce both regular version claims and an immutable test snapshot."""
    for relative in routeros_version.DOCUMENTATION_FILES:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if relative == Path("docs/platforms/routeros-compatibility.md"):
            path.write_text(
                f"| Canonical integration version | **{version}** (pin) |\n"
                "| Historical candidate | RouterOS 7.20 passed |\n",
                encoding="utf-8",
            )
        else:
            path.write_text(f"tested on RouterOS {version}\n", encoding="utf-8")


class RouterOSVersionTests(unittest.TestCase):
    def test_parse_stable_release_feed(self) -> None:
        payload = b"""<?xml version='1.0'?>
        <rss><channel><item><title>RouterOS 7.23.3 [stable]</title></item></channel></rss>
        """
        self.assertEqual(
            routeros_version.parse_release_feed(payload, "stable"),
            "7.23.3",
        )

    def test_parse_release_feed_accepts_multiple_channels(self) -> None:
        # A release sits in every channel it has been promoted through, so the
        # title carries a list rather than one name. 7.24 shipped as
        # "[stable, testing, development]" and the single-token pattern that
        # preceded this failed the scheduled workflow at its first step, before
        # any version was resolved.
        payload = (
            b"<rss><channel><item>"
            b"<title>RouterOS 7.24 [stable, testing, development]</title>"
            b"</item></channel></rss>"
        )
        self.assertEqual(routeros_version.parse_release_feed(payload, "stable"), "7.24")

    def test_parse_release_feed_accepts_channels_without_spaces(self) -> None:
        payload = (
            b"<rss><channel><item>"
            b"<title>RouterOS 7.24 [stable,testing]</title>"
            b"</item></channel></rss>"
        )
        self.assertEqual(routeros_version.parse_release_feed(payload, "stable"), "7.24")

    def test_parse_release_feed_rejects_channel_absent_from_the_list(self) -> None:
        # Widening the pattern must not widen what counts as a match: a release
        # that is not in the requested channel is still refused.
        payload = (
            b"<rss><channel><item>"
            b"<title>RouterOS 7.24 [testing, development]</title>"
            b"</item></channel></rss>"
        )
        with self.assertRaises(routeros_version.ReleaseError):
            routeros_version.parse_release_feed(payload, "stable")

    def test_parse_release_feed_rejects_wrong_channel(self) -> None:
        payload = b"""<rss><channel><item>
        <title>RouterOS 7.23.3 [stable]</title>
        </item></channel></rss>"""
        with self.assertRaises(routeros_version.ReleaseError):
            routeros_version.parse_release_feed(payload, "long-term")

    def test_version_comparison_handles_patchless_releases(self) -> None:
        self.assertLess(
            routeros_version.version_key("7.22"),
            routeros_version.version_key("7.22.1"),
        )
        self.assertEqual(
            routeros_version.version_key("7.22"),
            (7, 22, 0),
        )

    def test_only_stable_channel_can_replace_canonical_pin(self) -> None:
        routeros_version.require_promotable_channel("stable")
        with self.assertRaisesRegex(routeros_version.ReleaseError, "check-only"):
            routeros_version.require_promotable_channel("long-term")

    def test_bump_updates_canonical_docs_and_changelog(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            version_file = root / "mikrotik/tests/routeros-version.env"
            version_file.parent.mkdir(parents=True)
            version_file.write_text("# canonical\nROUTEROS_VERSION=7.22\n", encoding="utf-8")
            write_documentation_fixture(root, "7.22")
            (root / "CHANGELOG.md").write_text(
                "# Changelog\n\n## [Unreleased]\n\n### Changed\n\n- Existing.\n",
                encoding="utf-8",
            )

            routeros_version.bump_version("7.23.3", root, digest=DIGEST)

            self.assertIn("ROUTEROS_VERSION=7.23.3", version_file.read_text())
            for relative in routeros_version.DOCUMENTATION_FILES:
                text = (root / relative).read_text(encoding="utf-8")
                if relative == Path("docs/platforms/routeros-compatibility.md"):
                    self.assertIn("| Canonical integration version | **7.23.3** ", text)
                    self.assertIn("RouterOS 7.20 passed", text)
                else:
                    self.assertIn("RouterOS 7.23.3", text)
                self.assertNotIn("7.22", text)
            changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
            self.assertIn("bumped from 7.22 to 7.23.3", changelog)

    def test_compatibility_pin_bump_preserves_dated_test_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            doc = root / "docs/platforms/routeros-compatibility.md"
            doc.parent.mkdir(parents=True)
            doc.write_text(
                "| Canonical integration version | **7.24.5** (pin) |\n"
                "| Candidate tested | RouterOS 7.24.5 stable on 2026-10-24 |\n",
                encoding="utf-8",
            )
            routeros_version._replace_documented_version(
                root, "7.24.5", "7.25", files=[Path("docs/platforms/routeros-compatibility.md")]
            )
            updated = doc.read_text(encoding="utf-8")
            self.assertIn("| Canonical integration version | **7.25** ", updated)
            self.assertIn("RouterOS 7.24.5 stable on 2026-10-24", updated)

    def test_bump_rejects_same_or_older_version(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            version_file = root / "mikrotik/tests/routeros-version.env"
            version_file.parent.mkdir(parents=True)
            version_file.write_text("ROUTEROS_VERSION=7.22\n", encoding="utf-8")
            with self.assertRaises(routeros_version.ReleaseError):
                routeros_version.bump_version("7.22", root, digest=DIGEST)

    def test_documented_version_replacement_is_anchored(self) -> None:
        """A two-part pin must not rewrite the longer versions around it.

        An unanchored str.replace of "7.23" also turns "7.23.3" into "7.24.3"
        and "17.23" into "17.24" — silent corruption in four documents.
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            doc = root / "doc.md"
            doc.write_text("CHR 7.23, CHR 7.23.3, build 17.23. Tested on 7.23.\n", encoding="utf-8")
            routeros_version._replace_documented_version(
                root, "7.23", "7.24", files=[Path("doc.md")]
            )
            self.assertEqual(doc.read_text(encoding="utf-8").strip(),
                             "CHR 7.24, CHR 7.23.3, build 17.23. Tested on 7.24.")

    def test_documented_version_replacement_allows_trailing_period(self) -> None:
        """A pin ending a sentence is still a match.

        The root README mentions the pin once, at the end of a table cell
        sentence. A lookahead that rejects any following "." finds nothing
        there and aborts the whole bump as a partial one.
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            doc = root / "doc.md"
            doc.write_text(
                "| `mikrotik/` | current CHR integration pin: RouterOS 7.24.5. |\n"
                "RouterOS 7.24.50 and 7.24.5.1 are other releases.\n",
                encoding="utf-8",
            )
            routeros_version._replace_documented_version(
                root, "7.24.5", "7.24.6", files=[Path("doc.md")]
            )
            self.assertEqual(
                doc.read_text(encoding="utf-8"),
                "| `mikrotik/` | current CHR integration pin: RouterOS 7.24.6. |\n"
                "RouterOS 7.24.50 and 7.24.5.1 are other releases.\n",
            )

    def test_bump_updates_heading_fragments_but_preserves_measured_results(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            doc = root / "doc.md"
            doc.write_text(
                "- [Docker integration tests (CHR 7.24.2)](#docker-integration-tests-chr-7242)\n"
                "- [RouterOS 7.24.2 notes & gotchas](#routeros-7242-notes--gotchas)\n"
                "## Docker integration tests (CHR 7.24.2)\n"
                "## RouterOS 7.24.2 notes & gotchas\n"
                "Verified against RouterOS 7.24.2.\n"
                "That field cannot be the signal: measured on the\n"
                "7.24.2 CHR, issuing the check clears it.\n"
                "Measured on a 7.24.2 CHR: issuing the check clears it.\n"
                "The suite runs it end to end on the 7.24.2 CHR.\n"
                "A failed check leaves `latest-version` empty — on 7.24.2 a failed check.\n"
                "The first hand run, on a 7.24.1 CHR, found an update.\n",
                encoding="utf-8",
            )
            routeros_version._replace_documented_version(
                root, "7.24.2", "7.24.4", files=[Path("doc.md")]
            )
            expected = doc.read_text(encoding="utf-8")
            self.assertIn(
                "[Docker integration tests (CHR 7.24.4)](#docker-integration-tests-chr-7244)",
                expected,
            )
            self.assertIn(
                "[RouterOS 7.24.4 notes & gotchas](#routeros-7244-notes--gotchas)",
                expected,
            )
            self.assertIn("## Docker integration tests (CHR 7.24.4)", expected)
            self.assertIn("## RouterOS 7.24.4 notes & gotchas", expected)
            self.assertIn("Verified against RouterOS 7.24.4.", expected)
            self.assertIn("measured on the\n7.24.2 CHR", expected)
            self.assertIn("Measured on a 7.24.2 CHR", expected)
            self.assertIn("The suite runs it end to end on the 7.24.2 CHR", expected)
            self.assertIn("on 7.24.2 a failed check", expected)
            self.assertIn("on a 7.24.1 CHR", expected)

    def test_validate_sha256(self) -> None:
        self.assertEqual(routeros_version.validate_sha256("A" * 64), "a" * 64)
        for bad in ("", "abc", "z" * 64, "a" * 63, "a" * 65):
            with self.assertRaises(routeros_version.ReleaseError):
                routeros_version.validate_sha256(bad)

    def test_sha256_round_trip_leaves_version_alone(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env = Path(temp_dir) / "routeros-version.env"
            env.write_text("ROUTEROS_VERSION=7.23.3\nROUTEROS_SHA256=\n", encoding="utf-8")
            self.assertEqual(routeros_version.read_pinned_sha256(env), "")
            routeros_version._write_pinned_sha256(DIGEST, env)
            self.assertEqual(routeros_version.read_pinned_sha256(env), DIGEST)
            self.assertEqual(routeros_version.read_pinned_version(env), "7.23.3")

    def test_bump_records_the_digest(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            version_file = root / "mikrotik/tests/routeros-version.env"
            version_file.parent.mkdir(parents=True)
            version_file.write_text(
                "ROUTEROS_VERSION=7.22\nROUTEROS_SHA256=" + ("b" * 64) + "\n",
                encoding="utf-8",
            )
            write_documentation_fixture(root, "7.22")
            (root / "CHANGELOG.md").write_text(
                "## [Unreleased]\n\n### Changed\n\n", encoding="utf-8"
            )
            routeros_version.bump_version("7.23.3", root, digest=DIGEST)
            self.assertEqual(routeros_version.read_pinned_sha256(version_file), DIGEST)


class RecordHashCliTests(unittest.TestCase):
    """--print must resolve a digest without touching the pin.

    The candidate test needs the digest of a version this repository has never
    pinned. Before --print existed the workflow had no way to get one, so it
    built the candidate against the *previous* version's digest and the
    download failed its checksum every time.

    These patch _write_pinned_sha256 rather than VERSION_FILE. That is not a
    style preference: the path is a default argument bound at import, so
    patching the module attribute does not reach it and the write lands on the
    real repository file. Writing this test the obvious way overwrote the live
    pin with a dummy digest.
    """

    CANDIDATE = "c" * 64

    def test_print_emits_the_digest_and_writes_nothing(self) -> None:
        with mock.patch.object(
            routeros_version, "compute_sha256", return_value=self.CANDIDATE
        ), mock.patch.object(routeros_version, "_write_pinned_sha256") as writer:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = routeros_version.main(
                    ["record-hash", "--version", "7.24", "--print"]
                )

        self.assertEqual(rc, 0)
        # Bare digest on stdout, so a shell can assign it directly.
        self.assertEqual(out.getvalue().strip(), self.CANDIDATE)
        writer.assert_not_called()

    def test_without_print_the_digest_is_written(self) -> None:
        # The negative half. Without it the test above would pass even if
        # --print had no effect and nothing ever wrote.
        with mock.patch.object(
            routeros_version, "compute_sha256", return_value=self.CANDIDATE
        ), mock.patch.object(
            routeros_version, "_write_pinned_sha256"
        ) as writer, contextlib.redirect_stdout(io.StringIO()):
            rc = routeros_version.main(["record-hash", "--version", "7.24"])

        self.assertEqual(rc, 0)
        writer.assert_called_once_with(self.CANDIDATE)

    def test_bump_with_a_digest_does_not_download(self) -> None:
        # The bump pins what the candidate test ran against rather than
        # re-downloading, so a republished artifact cannot pin bytes that
        # nothing has booted.
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            version_file = root / "mikrotik/tests/routeros-version.env"
            version_file.parent.mkdir(parents=True)
            version_file.write_text(
                "ROUTEROS_VERSION=7.22\nROUTEROS_SHA256=" + ("b" * 64) + "\n",
                encoding="utf-8",
            )
            write_documentation_fixture(root, "7.22")
            (root / "CHANGELOG.md").write_text(
                "## [Unreleased]\n\n### Changed\n\n", encoding="utf-8"
            )

            with mock.patch.object(
                routeros_version,
                "compute_sha256",
                side_effect=AssertionError("bump re-downloaded despite --digest"),
            ):
                routeros_version.bump_version("7.24", root, digest=self.CANDIDATE)

            self.assertEqual(
                routeros_version.read_pinned_sha256(version_file), self.CANDIDATE
            )


class TruncatingServer:
    """A server that promises a Content-Length and then delivers less.

    A real mirror does this by dropping the connection mid-body. Nothing above
    the socket distinguishes that from the end of the file, which is the whole
    point of the tests below, so the condition is produced rather than mocked:
    a mock of urlopen would have to encode the very assumption under test.
    """

    def __init__(
        self,
        body: bytes,
        send_bytes: int | None = None,
        framing: str = "length",
        content_type: str = "application/zip",
        status: int = 200,
    ):
        self.body = body
        self.send_bytes = len(body) if send_bytes is None else send_bytes
        self.framing = framing
        self.content_type = content_type
        self.status = status
        self.requests = 0
        self._socket = socket.socket()
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(8)
        self.url = "http://127.0.0.1:{}/routeros/7.24.4/chr-7.24.4.vdi.zip".format(
            self._socket.getsockname()[1]
        )
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _address = self._socket.accept()
            except OSError:
                return
            self.requests += 1
            with conn:
                try:
                    conn.recv(65536)
                    if self.framing == "length":
                        header = (
                            b"HTTP/1.1 %d Status\r\nContent-Length: %d\r\n"
                            b"Content-Type: %s\r\nConnection: close\r\n\r\n"
                            % (self.status, len(self.body), self.content_type.encode())
                        )
                    else:
                        # HTTP/1.0 with no length: the body ends when the
                        # connection does, so completeness is unknowable.
                        header = b"HTTP/1.0 200 OK\r\nConnection: close\r\n\r\n"
                    conn.sendall(header)
                    conn.sendall(self.body[: self.send_bytes])
                except OSError:
                    continue

    def close(self) -> None:
        # close() alone does not reliably wake an accept() blocked in another
        # thread on Linux, which left one serving thread behind per test.
        # shutdown() does; macOS refuses it on a listening socket, where
        # close() is enough.
        with contextlib.suppress(OSError):
            self._socket.shutdown(socket.SHUT_RDWR)
        self._socket.close()
        self._thread.join(timeout=5)


class ComputeSha256Tests(unittest.TestCase):
    """The digest must describe the whole artifact or not exist.

    Two scheduled RouterOS checks recorded two different digests for the same
    chr-7.24.4.vdi.zip, and both were then rejected by the Dockerfile's own
    sha256sum -c against wget's download. compute_sha256 had been hashing a
    truncated body without error, because http.client.HTTPResponse.read(amt)
    closes and returns b"" on a short Content-Length body instead of raising -
    the stdlib says as much in a comment. A digest over "whatever arrived" is
    worse than no digest: it is the pin for an image that boots as a kernel.
    """

    BODY = routeros_version.ZIP_SIGNATURE + b"chr-image-bytes" * 500

    def setUp(self) -> None:
        self.sleeps: list[float] = []

    def whole_digest(self) -> str:
        return hashlib.sha256(self.BODY).hexdigest()

    def hash_through(self, *servers: TruncatingServer, floor: int = 64) -> str:
        """Hash through these hosts in order, with the size floor lowered.

        The floor is what rejects an error page served under a 200, and it is
        two orders of magnitude larger than anything worth pushing through a
        loopback socket in a unit test. Lowering it keeps these tests about
        the transfer; the floor itself is exercised on its own below. The
        pauses between retries are recorded in self.sleeps, not slept.
        """
        urls = [server.url for server in servers]
        with mock.patch.object(
            routeros_version, "chr_download_urls", lambda v: urls
        ), mock.patch.object(
            routeros_version, "MINIMUM_CHR_ARCHIVE_BYTES", floor
        ):
            return routeros_version.compute_sha256(
                "7.24.4", timeout=10, sleep=self.sleeps.append
            )

    def test_a_complete_transfer_is_hashed(self) -> None:
        server = TruncatingServer(self.BODY)
        self.addCleanup(server.close)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            digest = self.hash_through(server)

        self.assertEqual(digest, self.whole_digest())
        # record-hash --print is assigned directly in the workflow, so the
        # provenance note belongs on stderr and stdout carries the digest alone.
        self.assertEqual(out.getvalue(), "")
        self.assertIn(str(len(self.BODY)), err.getvalue())
        self.assertIn(server.url, err.getvalue())

    def test_a_truncated_transfer_is_refused(self) -> None:
        # The regression. Before the length check this returned
        # hashlib.sha256(self.BODY[:half]).hexdigest() and reported success.
        half = len(self.BODY) // 2
        server = TruncatingServer(self.BODY, send_bytes=half)
        self.addCleanup(server.close)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(
            routeros_version.ReleaseError
        ) as caught:
            self.hash_through(server)

        message = str(caught.exception)
        self.assertIn(f"{half} of {len(self.BODY)} bytes", message)
        self.assertIn(server.url, message)

    def test_a_truncating_host_is_retried_before_it_is_abandoned(self) -> None:
        # wget --tries=3 in the Dockerfile treats a cut transfer as transient,
        # and so must this: one bad read should not fail a scheduled check.
        server = TruncatingServer(self.BODY, send_bytes=8)
        self.addCleanup(server.close)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(
            routeros_version.ReleaseError
        ):
            self.hash_through(server)

        self.assertEqual(server.requests, 3)
        # wget waits between tries, linearly longer each time; a retry fired
        # the instant an edge cut a transfer tends to meet the same edge.
        self.assertEqual(
            self.sleeps,
            [routeros_version.RETRY_DELAY_SECONDS, 2 * routeros_version.RETRY_DELAY_SECONDS],
        )

    def test_the_next_host_is_tried_when_the_first_truncates(self) -> None:
        # The Dockerfile falls back from download.mikrotik.com to the CDN, and
        # a digest recorded from one host must still be a digest the build can
        # verify, so the fallback has to survive the stricter check.
        broken = TruncatingServer(self.BODY, send_bytes=8)
        healthy = TruncatingServer(self.BODY)
        self.addCleanup(broken.close)
        self.addCleanup(healthy.close)
        with contextlib.redirect_stderr(io.StringIO()):
            digest = self.hash_through(broken, healthy)

        self.assertEqual(digest, self.whole_digest())

    def test_a_complete_body_too_small_to_be_an_archive_is_refused(self) -> None:
        # The other way a short body arrives intact: an error or interstitial
        # page under a 200 with a correct Content-Length passes every framing
        # check and would be hashed and pinned as though it were the image.
        server = TruncatingServer(self.BODY)
        self.addCleanup(server.close)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(
            routeros_version.ReleaseError
        ) as caught:
            self.hash_through(server, floor=routeros_version.MINIMUM_CHR_ARCHIVE_BYTES)

        self.assertIn("too small to be a CHR archive", str(caught.exception))

    def test_an_html_body_is_refused(self) -> None:
        server = TruncatingServer(self.BODY, content_type="text/html; charset=utf-8")
        self.addCleanup(server.close)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(
            routeros_version.ReleaseError
        ) as caught:
            self.hash_through(server)

        self.assertIn("not an archive", str(caught.exception))

    def test_a_body_of_unknowable_length_is_refused(self) -> None:
        # No Content-Length and no chunk framing: a dropped connection and the
        # end of the file are the same event. Refuse rather than pin bytes
        # nothing can vouch for.
        server = TruncatingServer(self.BODY, framing="close")
        self.addCleanup(server.close)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(
            routeros_version.ReleaseError
        ) as caught:
            self.hash_through(server)

        self.assertIn("no Content-Length", str(caught.exception))

    def test_a_body_without_a_zip_signature_is_refused(self) -> None:
        # Complete, large enough and not text/*: an application/xml error
        # page from a CDN, or the wrong object, passes every other check. The
        # signature is the one that reads the bytes being hashed.
        server = TruncatingServer(b"<?xml" + self.BODY[5:])
        self.addCleanup(server.close)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(
            routeros_version.ReleaseError
        ) as caught:
            self.hash_through(server)

        self.assertIn("not a ZIP signature", str(caught.exception))

    def test_a_page_the_headers_rule_out_is_refused_before_its_body(self) -> None:
        # The server sends headers and no body at all. Had the body been read
        # first, the refusal would name a truncated transfer; naming the type
        # or the size instead shows the headers decided it without a download.
        html = TruncatingServer(self.BODY, send_bytes=0, content_type="text/html")
        small = TruncatingServer(self.BODY, send_bytes=0)
        self.addCleanup(html.close)
        self.addCleanup(small.close)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(
            routeros_version.ReleaseError
        ) as caught:
            self.hash_through(html)
        self.assertIn("not an archive", str(caught.exception))
        self.assertNotIn("transfer ended", str(caught.exception))

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(
            routeros_version.ReleaseError
        ) as caught:
            self.hash_through(small, floor=len(self.BODY) + 1)
        self.assertIn("too small to be a CHR archive", str(caught.exception))
        self.assertNotIn("transfer ended", str(caught.exception))

    def test_a_missing_file_moves_to_the_next_host_at_once(self) -> None:
        # A version not yet on the primary answers 404 however often it is
        # asked. Retrying it only delays the mirror that has the file.
        missing = TruncatingServer(b"not found", content_type="application/zip", status=404)
        healthy = TruncatingServer(self.BODY)
        self.addCleanup(missing.close)
        self.addCleanup(healthy.close)
        with contextlib.redirect_stderr(io.StringIO()):
            digest = self.hash_through(missing, healthy)

        self.assertEqual(digest, self.whole_digest())
        self.assertEqual(missing.requests, 1)
        self.assertEqual(self.sleeps, [])

    def test_a_server_error_is_retried(self) -> None:
        # The negative half: a 5xx is the server's own trouble and may clear,
        # so it keeps its attempts. Without this the test above would pass
        # if every HTTP error abandoned the host.
        server = TruncatingServer(b"busy", status=503)
        self.addCleanup(server.close)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(
            routeros_version.ReleaseError
        ) as caught:
            self.hash_through(server)

        self.assertEqual(server.requests, 3)
        self.assertIn("HTTP 503", str(caught.exception))


class UsageExitCodeTests(unittest.TestCase):
    """CONTRIBUTING.md spends exit 3 on invalid usage and 2 on a wrong
    environment; argparse's default 2 made a mistyped flag look like the
    latter."""

    def assert_usage_error(self, argv: list[str]) -> None:
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(
            SystemExit
        ) as caught:
            routeros_version.main(argv)
        self.assertEqual(caught.exception.code, 3)
        self.assertIn("error:", err.getvalue())

    def test_an_unknown_flag_exits_3(self) -> None:
        self.assert_usage_error(["--definitely-not-a-valid-flag-12345"])

    def test_an_unknown_subcommand_flag_exits_3(self) -> None:
        # Subparsers inherit the parser class; this is what shows they did.
        self.assert_usage_error(["record-hash", "--definitely-not-a-valid-flag-12345"])

    def test_help_still_exits_0(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(
            SystemExit
        ) as caught:
            routeros_version.main(["--help"])
        self.assertEqual(caught.exception.code, 0)


class ChangelogInsertionTests(unittest.TestCase):
    """The bump must find "### Changed" wherever it sits, and not corrupt it.

    The original required the literal "## [Unreleased]\\n\\n### Changed\\n\\n", so
    Changed had to be the *first* subsection. This repository's changelog has
    never been shaped that way, which means the bump step could not have
    succeeded even once the candidate test was fixed - any ordinary "### Added"
    entry above it was enough to break the release automation.
    """

    HEADER = "# Changelog\n\nblurb\n\n"
    FOOTER = "\n## [2026-08-01]\n\n### Fixed\n\n- old\n"
    SHAPES = {
        "added_only": "## [Unreleased]\n\n### Added\n\n- a\n",
        "changed_first": "## [Unreleased]\n\n### Changed\n\n- existing\n",
        "changed_empty": "## [Unreleased]\n\n### Changed\n\n### Fixed\n\n- y\n",
        "added_then_fixed": "## [Unreleased]\n\n### Added\n\n- x\n\n### Fixed\n\n- y\n",
        "unreleased_empty": "## [Unreleased]\n",
    }

    def _bump_into(self, shape: str) -> str:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "CHANGELOG.md").write_text(
                self.HEADER + shape + self.FOOTER, encoding="utf-8"
            )
            routeros_version._add_changelog_entry(root, "7.23.3", "7.24")
            return (root / "CHANGELOG.md").read_text(encoding="utf-8")

    def test_entry_lands_in_every_shape(self) -> None:
        for name, shape in self.SHAPES.items():
            with self.subTest(shape=name):
                self.assertIn("bumped from 7.23.3 to 7.24", self._bump_into(shape))

    def test_no_double_blank_lines(self) -> None:
        # markdownlint MD012. A bump that turns the repository red on the
        # commit it just made is not a working bump, and two of the three
        # regexes here produced exactly that by using \s* where the newlines
        # had to be preserved.
        for name, shape in self.SHAPES.items():
            with self.subTest(shape=name):
                self.assertNotIn("\n\n\n", self._bump_into(shape))

    def test_the_entry_joins_the_existing_list(self) -> None:
        # Not separated from it by a blank line, which would split one list
        # into two.
        out = self._bump_into(self.SHAPES["changed_first"])
        self.assertIn(
            "- RouterOS CHR compatibility was bumped from 7.23.3 to 7.24 after "
            "the full Docker integration suite passed.\n- existing\n",
            out,
        )

    def test_changed_is_created_in_keep_a_changelog_order(self) -> None:
        out = self._bump_into(self.SHAPES["added_then_fixed"])
        body = out[out.index("## [Unreleased]") : out.index("## [2026-08-01]")]
        self.assertEqual(
            [line[4:] for line in body.splitlines() if line.startswith("### ")],
            ["Added", "Changed", "Fixed"],
        )

    def test_missing_unreleased_heading_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "CHANGELOG.md").write_text(
                "# Changelog\n\n## [2026-08-01]\n\n### Fixed\n\n- old\n",
                encoding="utf-8",
            )
            with self.assertRaises(routeros_version.ReleaseError):
                routeros_version._add_changelog_entry(root, "7.23.3", "7.24")


class BumpablePathsTests(unittest.TestCase):
    """The bump must never need to rewrite a workflow file.

    GITHUB_TOKEN is refused when it pushes a branch touching .github/workflows -
    "refusing to allow a GitHub App to create or update workflow ... without
    `workflows` permission" - and that permission cannot be granted from a
    workflow's own permissions block. One version number in a chr.yml comment
    was enough to stop the bump branch from being pushed at all, after the CHR
    suite had already passed.
    """

    def test_no_workflow_file_is_rewritten_by_a_bump(self) -> None:
        offenders = [
            str(path)
            for path in routeros_version.DOCUMENTATION_FILES
            if str(path).startswith(".github/workflows/")
        ]
        self.assertEqual(
            offenders,
            [],
            "GITHUB_TOKEN cannot push a branch that edits these; keep the "
            "version out of workflow files",
        )

    def test_no_workflow_file_names_the_pinned_version(self) -> None:
        # The other half: the list above can only stay empty if nothing under
        # .github/workflows/ mentions the pin in the first place.
        workflows = REPO_ROOT / ".github" / "workflows"
        pinned = routeros_version.read_pinned_version()
        naming = [
            path.name
            for path in sorted(workflows.glob("*.yml"))
            if pinned in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(
            naming,
            [],
            f"{naming} name RouterOS {pinned}; the bump would have to rewrite "
            "them and its push would be rejected",
        )


class WatcherWorkflowTests(unittest.TestCase):
    """Properties of routeros-version.yml that no linter states.

    Text checks only: this suite imports nothing outside the standard library,
    so there is no YAML parser to lean on. Each assertion names the incident
    it keeps from coming back. Shell line continuations and runs of blanks are
    collapsed first, so re-wrapping a command does not break a check.
    """

    WORKFLOW = REPO_ROOT / ".github" / "workflows" / "routeros-version.yml"

    def text(self) -> str:
        raw = self.WORKFLOW.read_text(encoding="utf-8")
        return re.sub(r"(?<=\S)[ \t]+", " ", re.sub(r"\\\n\s*", " ", raw))

    def jobs(self) -> dict[str, str]:
        body = self.text().split("\njobs:\n", 1)[1]
        parts = re.split(r"^  ([a-z][a-z0-9-]*):\n", body, flags=re.M)
        return dict(zip(parts[1::2], parts[2::2]))

    def test_dev_code_never_runs_with_actions_write(self) -> None:
        # The test job checks out dev and runs its scripts. A token able to
        # dispatch workflows must not be in the same job as that code.
        jobs = self.jobs()
        for name, text in jobs.items():
            if "uses: actions/checkout" in text:
                self.assertIsNone(
                    re.search(r"^\s+actions:\s*write\b", text, re.M),
                    f"{name} checks out code",
                )
        dispatching = [n for n, t in jobs.items() if "gh workflow run" in t]
        self.assertEqual(dispatching, ["dispatch-validation"])
        dispatch = jobs["dispatch-validation"]
        self.assertRegex(dispatch, r"(?m)^\s+actions:\s*write\b")
        self.assertNotIn("uses:", dispatch, "the dispatch job checks out nothing")
        self.assertIn("needs: check-test-and-propose", dispatch)

    def test_push_token_travels_in_the_environment_not_in_git_argv(self) -> None:
        # The first version passed the credential as
        # `git -c http.https://github.com/.extraheader=...`, which put the
        # token in the command line of every git process. It now goes through
        # GIT_CONFIG_* for the one git call that needs it, still masked, and
        # the checkout keeps persist-credentials off so .git/config holds none.
        text = self.text()
        self.assertNotRegex(text, r"git -c [\"']?http\.", "token must not be in argv")
        self.assertNotRegex(text, r"-c [\"']?http\.[^\n]*extraheader")
        helper = re.search(r"remote_git\(\) \{(.*?)\n\s*\}", text, re.S)
        self.assertIsNotNone(helper)
        body = helper.group(1)
        self.assertIn("GIT_CONFIG_COUNT=1", body)
        self.assertIn("GIT_CONFIG_KEY_0=\"http.https://github.com/.extraheader\"", body)
        self.assertIn('GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $auth"', body)
        # Scoped to the git process, not exported to the whole step.
        self.assertNotRegex(text, r"(?m)^\s*export GIT_CONFIG_")
        self.assertIn('echo "::add-mask::$auth"', text)
        self.assertNotIn("git config", text.replace("git config user.", ""),
                         "the token must not be written to .git/config")
        self.assertIn("persist-credentials: false", text)
        for verb in ("ls-remote", "fetch", "push"):
            self.assertRegex(text, rf"remote_git (?:[^\n]*? )?{verb}\b")

    def test_dispatch_job_is_wired_to_the_bump_branch_safely(self) -> None:
        jobs = self.jobs()
        # The branch leaves the test job as an output of the commit step ...
        self.assertRegex(
            jobs["check-test-and-propose"],
            r"outputs:\s+branch: \$\{\{ steps\.commit\.outputs\.branch \}\}",
        )
        dispatch = jobs["dispatch-validation"]
        # ... reaches the dispatch job through env, never inside run: ...
        self.assertIn(
            "BUMP_BRANCH: ${{ needs.check-test-and-propose.outputs.branch }}",
            dispatch,
        )
        self.assertIn("GH_REPO: ${{ github.repository }}", dispatch)
        # ... runs even if opening the PR failed, but not on a cancelled run ...
        self.assertRegex(
            dispatch,
            r"if: \$\{\{ !cancelled\(\) && "
            r"needs\.check-test-and-propose\.outputs\.branch != '' \}\}",
        )
        # ... and is checked against the shape of a version before use. The
        # pattern must stay the one routeros_version.VERSION_RE accepts.
        self.assertIn(
            r"=~ ^deps/routeros-[0-9]+\.[0-9]+(\.[0-9]+)?$ ]]",
            dispatch,
        )
        self.assertEqual(
            routeros_version.VERSION_RE.pattern,
            r"^[0-9]+\.[0-9]+(?:\.[0-9]+)?$",
            "update the branch check in dispatch-validation to match",
        )
        run = dispatch.split("run: |", 1)[1]
        self.assertNotIn("${{", run, "no expression interpolation inside run:")

    def test_a_closed_bump_pull_request_is_not_regenerated(self) -> None:
        # Looking only at open pull requests re-tested and re-opened a bump
        # every six hours after a maintainer had closed it.
        text = self.text()
        match = re.search(r"gh pr list [^\n]*", text)
        self.assertIsNotNone(match)
        self.assertIn("--state all", match.group(0))
        self.assertNotIn("--state open", match.group(0))
        # A pull request from a fork's same-named branch must not count.
        self.assertIn("isCrossRepository", match.group(0))
        self.assertIn(".isCrossRepository == false", text)

    def test_failure_issue_lookup_counts_only_the_bots_labelled_issues(self) -> None:
        # A title alone let anyone open a lookalike issue and switch the bump
        # off. The issue is labelled when filed and only that kind counts.
        text = self.text()
        match = re.search(r"gh issue list [^\n]*", text)
        self.assertIsNotNone(match)
        command = match.group(0)
        self.assertIn('--label "$FAILURE_LABEL"', command)
        self.assertIn("--state open", command)
        self.assertIn("author", command.split("--json", 1)[1])
        self.assertNotIn("--search", command, "search index lags; filter locally")
        self.assertIn('"app/github-actions"', text)
        self.assertIn('item["title"] in titles', text)

    def test_recording_a_failure_survives_label_trouble(self) -> None:
        # The failure issue is the only record of the test evidence, so a label
        # that cannot be created or applied must not stop it being filed.
        text = self.text()
        create = re.search(r"gh label create [^\n]*(?:\n[^\n]*)?", text)
        self.assertIsNotNone(create)
        self.assertNotIn("--force", create.group(0), "do not overwrite edits")
        self.assertIn("::warning::could not create label", text)
        self.assertIn('gh issue create --title "$title" --body-file "$body" --label', text)
        self.assertRegex(
            text,
            r'gh issue create --title "\$title" --body-file "\$body"\n',
            "a fallback creates the issue without the label",
        )

    def test_the_run_opens_no_pull_request_and_does_not_fail_on_that(self) -> None:
        # Actions may not open pull requests here (the repository setting is
        # off) and a pull request opened with GITHUB_TOKEN starts no checks,
        # so `gh pr create` turned every successful candidate into a red run.
        # The branch is reported with a compare link and a person opens the
        # pull request, as with release-prepare.yml.
        text = self.text()
        self.assertNotIn("gh pr create", text)
        self.assertNotRegex(text, r"(?m)^\s+pull-requests:\s*write\b")
        job = self.jobs()["check-test-and-propose"]
        self.assertRegex(job, r"(?m)^\s+pull-requests:\s*read\b")
        report = job.split("- name: Report bump branch", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("::notice", report)
        self.assertIn("/compare/dev...${branch}?expand=1", report)
        self.assertIn("PUSHED_BRANCH: ${{ steps.commit.outputs.branch }}", report)
        self.assertIn("PENDING_BRANCH: ${{ steps.existing.outputs.branch }}", report)
        self.assertNotIn("exit 1", report, "reporting the branch must not fail the run")
        summary = job.split("- name: Summarise release check", 1)[1]
        self.assertIn("COMPARE_URL: ${{ steps.report.outputs.compare_url }}", summary)

    def test_a_pushed_branch_without_a_pull_request_is_not_retested(self) -> None:
        # Nothing opens the pull request, so the pull request lookup alone
        # would re-test and force-push the branch on every poll until a person
        # got to it. A pushed branch counts like an existing pull request.
        text = self.text()
        self.assertIn(
            'refs="$(gh api "repos/$GITHUB_REPOSITORY/git/matching-refs/heads/$branch"',
            text,
        )
        # The API call sits outside the if condition, so an API error fails
        # the step instead of reading as "no branch".
        self.assertNotIn("if gh api", text)
        # matching-refs is a prefix match: 7.25 must not be taken for 7.25.1.
        self.assertIn('grep -Fxq "refs/heads/$branch"', text)
        self.assertIn('echo "branch=$branch" >> "$GITHUB_OUTPUT"', text)
        steps = text.split("\n      - name: ")[1:]
        for step in steps:
            name = step.split("\n", 1)[0]
            if "steps.existing.outputs.url == ''" in step:
                self.assertIn(
                    "steps.existing.outputs.branch == ''",
                    step,
                    f"{name} must skip a version whose branch is already pushed",
                )

    def test_no_run_block_interpolates_an_expression(self) -> None:
        # Inputs reach scripts through env, never through ${{ }} in run:.
        lines = self.WORKFLOW.read_text(encoding="utf-8").splitlines()
        offenders: list[str] = []
        i = 0
        while i < len(lines):
            match = re.match(r"^(\s*)(?:- )?run:\s*(.*)$", lines[i])
            i += 1
            if not match:
                continue
            indent = len(match.group(1))
            body = [match.group(2)]
            while i < len(lines) and (
                not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent
            ):
                body.append(lines[i])
                i += 1
            offenders += [ln for ln in body if "${{" in ln]
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
