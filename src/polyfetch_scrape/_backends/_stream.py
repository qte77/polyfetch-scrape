"""Saving a 2xx body to disk for ``fetch(stream_to=...)`` (#261).

Shared by all three tiers: httpx and curl_cffi stream the body in chunks; patchright has
no body stream, so it writes the rendered document once the render is done (#313). The
body is written to a temp file in the target's own directory and moved onto the target
with :func:`os.replace` only after the transfer completed with at least one byte, so the
target path never holds a partial download: a failed or empty transfer leaves it absent,
or as it was.
"""

import hashlib
import math
import os
import secrets
import time
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from polyfetch_scrape._backends import is_suspected_soft_block
from polyfetch_scrape.errors import FetchError

_EXCERPT_BYTES = 2048  # matches bounded_diagnostics' cap; more would be dropped anyway
_monotonic = time.monotonic  # patched by tests: patching time.monotonic moves every clock


def deadline_for(timeout: float) -> float:
    """When an attempt started now must end (#394). ``timeout`` under 1 ms, ``0`` included,
    means no limit, as libcurl reads it (``CURLOPT_TIMEOUT_MS``)."""
    return _monotonic() + timeout if int(timeout * 1000) > 0 else math.inf


def within_deadline(chunks: Iterable[bytes], deadline: float, timeout: float) -> Iterator[bytes]:
    """Raise ``TimeoutError`` once a chunk arrives after ``deadline`` (#261, #394).

    A per-read timeout lets a slow drip run on; this bounds the whole attempt. It can't
    end a stall, where no chunk arrives to check: the tier's own read timeout does that.
    The message leaves out the URL: httpx reads "ssl"/"tls" anywhere in an error's
    text as a TLS failure, and the final ``FetchError`` names the URL anyway.
    """
    for chunk in chunks:
        if _monotonic() > deadline:
            raise TimeoutError(f"stream exceeded timeout={timeout}s")
        yield chunk


def read_excerpt(chunks: Iterable[bytes]) -> bytes:
    """Read only the head of a streamed error body, for bounded diagnostics."""
    buf = bytearray()
    for chunk in chunks:
        buf += chunk
        if len(buf) >= _EXCERPT_BYTES:
            break
    return bytes(buf[:_EXCERPT_BYTES])


def end_at_decode_error(
    chunks: Iterable[bytes], is_decode_error: Callable[[Exception], bool]
) -> Iterator[bytes]:
    """End a non-2xx body at a decode error instead of failing the fetch (#417).

    Such a body is only read for diagnostics, or returned as a 3xx body, so the status
    decides what happens next, as it would with a body that decodes. A 2xx body that
    doesn't decode still fails (#411).
    """
    try:
        yield from chunks
    except Exception as exc:
        if not is_decode_error(exc):
            raise


def check_body_size(size: int, max_bytes: int, url: str) -> None:
    """Raise once a decoded body passes ``max_bytes`` (#395); ``0`` means no cap.

    Every retry or tier would get the same body, so this is a ``FetchError`` (not a
    ``FingerprintBlock``): the fetch ends.
    """
    if max_bytes and size > max_bytes:
        raise FetchError(
            f"response body passed max_bytes={max_bytes} (decoded size); "
            f"raise max_bytes (0 = no cap) or use stream_to to save it to disk: {url}"
        )


def read_capped(chunks: Iterable[bytes], max_bytes: int, url: str) -> bytes:
    """Read a whole decoded body into memory, stopping at the first chunk past ``max_bytes``.

    ``chunks`` are decoded bytes, so a small compressed body that inflates past the cap
    is stopped too.
    """
    buf = bytearray()
    for chunk in chunks:
        buf += chunk
        check_body_size(len(buf), max_bytes, url)
    return bytes(buf)


def save_streamed_body(
    method: str,
    status: int,
    content_type: str | None,
    chunks: Iterable[bytes],
    target: Path,
    url: str,
) -> tuple[int, str] | None:
    """Stream a 2xx body to ``target``; return ``(size, sha256 hex)``.

    ``None`` means the empty body is a suspected soft block (#237), which the caller
    turns into tier escalation exactly as for a buffered body. Any other empty body
    raises ``FetchError``: there is nothing to save. Errors raised by ``chunks``
    (transport errors, a deadline) propagate unchanged after the temp file is removed,
    so the caller can retry them as it does for a buffered transfer.
    """
    size, digest = _write_atomically(chunks, target)
    if size:
        return size, digest
    if is_suspected_soft_block(method, status, b"", content_type):
        return None
    raise FetchError(f"empty {status} body, nothing saved to {target}: {url}", status=status)


def save_body(status: int, body: bytes, target: Path, url: str) -> tuple[int, str]:
    """Write an in-memory 2xx body to ``target`` with the same no-partial-file guarantee
    as :func:`save_streamed_body`; return ``(size, sha256 hex)``. An empty body raises
    ``FetchError``: there is nothing to save."""
    size, digest = _write_atomically((body,), target)
    if not size:
        raise FetchError(f"empty {status} body, nothing saved to {target}: {url}", status=status)
    return size, digest


def _write_atomically(chunks: Iterable[bytes], target: Path) -> tuple[int, str]:
    tmp_path = target.with_name(f".{target.name}.{secrets.token_hex(6)}.part")
    size = 0
    digest = hashlib.sha256()
    with _disk_errors(f"creating a temp file beside {target}"):
        # "xb" (never an existing file) and the process umask, so the saved file gets the
        # same mode a plain write would; mkstemp would leave it 0600.
        fh = tmp_path.open("xb")
    try:
        try:
            for chunk in chunks:
                with _disk_errors(f"writing {target}"):
                    fh.write(chunk)
                size += len(chunk)
                digest.update(chunk)
            if size:
                with _disk_errors(f"flushing the download for {target}"):
                    fh.flush()
                    os.fsync(fh.fileno())  # data on disk before the rename publishes it
        finally:
            with _disk_errors(f"writing {target}"):
                fh.close()
        if size:
            # Same directory as the target, so this is an atomic rename on one filesystem.
            # A symlinked target is itself replaced by the new regular file; its referent
            # is left untouched.
            with _disk_errors(f"moving the download onto {target}"):
                os.replace(tmp_path, target)
    except BaseException:
        # Best effort: a failed cleanup must not replace the error already on its way
        # out (a retryable transport error, an interrupt).
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    with _disk_errors(f"removing the temp file {tmp_path}"):
        tmp_path.unlink(missing_ok=True)
    return size, digest.hexdigest()


@contextmanager
def _disk_errors(action: str) -> Generator[None]:
    """A local disk failure is a ``FetchError``, never retried as a transport error.

    Reason: wrapped around file operations only, never around reading the next chunk,
    because curl_cffi's transport errors subclass ``OSError`` too.
    """
    try:
        yield
    except OSError as exc:
        raise FetchError(f"{action} failed: {exc}") from exc
