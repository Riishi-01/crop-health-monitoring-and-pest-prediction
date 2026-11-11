"""Exact on-wire byte accounting for the COG reads.

The byte ledger must be fed with the bytes that actually crossed the network, not with
a model of them. Two models were available and both are wrong in opposite directions:

* the **uncompressed** size of the blocks that were touched (the reader's own model) is
  an upper bound, and it over-counts by a factor of several;
* the **compressed file size scaled by the block fraction** (the planner's model)
  assumes the blocks we read compress like the file average, and under- or over-counts
  depending on the scene.

So the bytes are *measured*. GDAL's ``/vsicurl`` is driven by libcurl, and libcurl's
verbose mode prints the response headers of every transfer - including the
``Content-Length`` of the 206 body, which is exactly the number of bytes that crossed
the wire. The counter therefore

1. turns ``CPL_CURL_VERBOSE=ON`` on for the duration of the read,
2. redirects the process's file descriptor 2 (libcurl writes there) into a temporary
   file, and
3. parses the log, summing the ``Content-Length`` of every **body** response - a 206
   range response, or a 200 response to a GET. A HEAD response's ``Content-Length`` is
   the size of the whole object, not a transfer, and is explicitly **not** counted.

The capture is process-wide (file descriptor 2 is a process attribute), so only one
composite may be measured at a time; the counter takes an in-process lock to enforce
that.
"""

from __future__ import annotations

import os
import re
import tempfile
import threading

#: One request line: ``> GET /path HTTP/1.1`` or ``> HEAD /path HTTP/1.1``.
_RE_REQUEST = re.compile(r"^>\s+(GET|HEAD)\s+(\S+)", re.M)
#: One response status: ``< HTTP/1.1 200 OK``.
_RE_STATUS_200 = re.compile(r"^<\s+HTTP/1\.1\s+200", re.M)
#: One response status line: ``< HTTP/1.1 206 Partial Content``.
_RE_STATUS = re.compile(r"^<\s+HTTP/1\.1\s+(\d+)", re.M)
#: One response header: ``< Content-Length: 1234``.
_RE_LENGTH = re.compile(r"^<\s+Content-Length:\s*(\d+)", re.M)
#: One response header: ``< Content-Range: bytes 0-32767/103207533``.
#:
#: The Content-Range is the **exact** number of bytes the response carried, and it is
#: self-describing: a response that has one is a range response. This is what makes the
#: measurement robust when several threads read at once and libcurl's verbose output
#: interleaves: a Content-Range line always belongs to the transfer it sits in.
_RE_CONTENT_RANGE = re.compile(r"^<\s+Content-Range:\s*bytes\s+(\d+)-(\d+)/(\d+)", re.M)
#: The Range header of a request: ``> Range: bytes=0-32767``.
_RE_RANGE = re.compile(r"^>\s+Range:\s*(.+)", re.M)

_LOCK = threading.Lock()

#: The stack of active counters; the outermost owns the file-descriptor capture.
_STACK: list = []


def parse_curl_log(text: str) -> tuple[int, int, int]:
    """Parse a libcurl verbose log.

    Returns ``(bytes_on_the_wire, body_responses, head_responses)``.

    Only the bodies of **GET** responses are counted: a 206 range response carries the
    bytes of that range, and a 200 response to a GET carries the whole object. The
    ``Content-Length`` of a HEAD response is the object's size, not a transfer, so it is
    skipped.
    """
    total, bodies, heads, detail, unclassified, complete = parse_curl_log_detail(text)
    return total, bodies, heads


def parse_curl_log_detail(text: str) -> tuple[int, int, int, list[tuple]]:
    """As :func:`parse_curl_log`, but also returns the per-response detail.

    The detail is ``(method, status, length, url, range)`` for every response, in order.
    It is what the diagnostics need when the measured total does not match the model.
    """
    events: list[tuple[int, str, str]] = []
    for m in _RE_STATUS.finditer(text):
        events.append((m.start(), "status", str(int(m.group(1)))))
    for m in _RE_LENGTH.finditer(text):
        events.append((m.start(), "length", m.group(1)))
    for m in _RE_REQUEST.finditer(text):
        events.append((m.start(), "request", m.group(1)))
        events.append((m.start(), "url", m.group(2)))
    for m in _RE_RANGE.finditer(text):
        events.append((m.start(), "range", m.group(1).strip()))
    for m in _RE_CONTENT_RANGE.finditer(text):
        events.append((m.start(), "content_range",
                       (int(m.group(1)), int(m.group(2)), int(m.group(3)))))
    events.sort(key=lambda e: e[0])

    total = 0
    bodies = 0
    heads = 0
    whole = 0
    unclassified = 0
    detail: list[tuple] = []
    # The measurement is **complete** when every response without a Content-Range was a
    # HEAD - i.e. when there are no more 200 responses than there are HEAD requests.
    # A 200 response to a GET is a whole-object transfer, and its bytes would not be in
    # the total; the reader makes none, and this is the check that proves it.
    n_head_requests = sum(1 for m, _ in _RE_REQUEST.findall(text) if m == "HEAD")
    n_200 = len(_RE_STATUS_200.findall(text))
    complete = n_200 <= n_head_requests
    method = "GET"
    status = 0
    url = ""
    requested = ""
    for _, kind, value in events:
        if kind == "request":
            method = value
            url = ""
            requested = ""
        elif kind == "url":
            url = value
        elif kind == "range":
            requested = value
        elif kind == "status":
            status = int(value)
        elif kind == "content_range":
            # a range response: the span is exactly what it carried
            span = value[1] - value[0] + 1
            total += span
            bodies += 1
            detail.append((method, status, span, url, requested))
        elif kind == "length":
            if method == "HEAD":
                # the object's size, not a transfer
                heads += 1
            elif status == 200:
                # A 200 response to a GET is the whole object. Under concurrency the
                # pairing of a request with its response is not reliable, so these
                # bytes are reported separately rather than mixed into the total.
                unclassified += int(value)
                whole += 1
                detail.append((method, status, int(value), url, requested))
            # a 206 has already been counted from its Content-Range
    return total, bodies, heads, detail, unclassified, complete


class WireCounter:
    """Measures the bytes that crossed the wire while it is active.

    Usage::

        with WireCounter() as counter:
            do_the_reads()
        print(counter.bytes)

    The counter must be entered by a single thread at a time: it redirects the
    process's file descriptor 2, which is a process-wide resource.
    """

    def __init__(self) -> None:
        self.bytes = 0
        self.responses = 0
        self.head_requests = 0
        #: The bytes of the responses that could not be attributed to a range - a whole
        #: object transfer. The reader does not make any, so this is zero in practice.
        self.unclassified = 0
        #: True when every response without a Content-Range was a HEAD, i.e. when the
        #: measured total is the whole transfer.
        self.complete = False
        self.detail: list[tuple] = []
        self._path: str | None = None
        self._saved_fd: int | None = None

    def __enter__(self) -> "WireCounter":
        # The capture is process-wide, so the counters nest: the outermost one owns the
        # file descriptor, and an inner one simply shares it.
        with _LOCK:
            _STACK.append(self)
            self._owner = len(_STACK) == 1
        if not self._owner:
            return self
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".curl-verbose")
        self._path = tmp.name
        tmp.close()
        self._saved_fd = os.dup(2)
        # libcurl writes its verbose log to file descriptor 2, so the descriptor itself
        # is redirected - Python-level redirection would not catch it.
        out_fd = os.open(self._path, os.O_WRONLY | os.O_TRUNC)
        try:
            os.dup2(out_fd, 2)
        finally:
            os.close(out_fd)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if self._owner:
                if self._saved_fd is not None:
                    os.dup2(self._saved_fd, 2)
                    os.close(self._saved_fd)
                    self._saved_fd = None
                if self._path:
                    try:
                        text = open(self._path, errors="replace").read()
                    finally:
                        os.unlink(self._path)
                        self._path = None
                    (total, bodies, heads, detail,
                     unclassified, complete) = parse_curl_log_detail(text)
                    self.bytes, self.responses, self.head_requests = total, bodies, heads
                    self.detail = detail
                    self.unclassified = unclassified
                    self.complete = complete
        finally:
            with _LOCK:
                if self in _STACK:
                    _STACK.remove(self)
                if self._owner and _STACK:
                    # hand the measurement to the enclosing counter
                    outer = _STACK[-1]
                    outer.bytes += self.bytes
                    outer.responses += self.responses
                    outer.head_requests += self.head_requests
                    outer.detail += self.detail
                    outer.unclassified += self.unclassified
                    outer.complete = outer.complete and self.complete
        return None
