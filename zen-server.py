#!/usr/bin/env python3
"""Local HTTP server for Zen PDF Viewer with idle auto-exit."""
from __future__ import annotations

import argparse
import http.server
import os
import socketserver
import sys
import threading
import time

DEFAULT_IDLE_SECONDS = 30 * 60

last_activity = time.monotonic()
activity_lock = threading.Lock()


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def finish(self):
        global last_activity
        with activity_lock:
            last_activity = time.monotonic()
        super().finish()

    # Advertise byte ranges on every response so PDF.js knows it can fetch a
    # large document incrementally instead of waiting for the whole file.
    def send_response(self, code, message=None):
        self._accept_ranges_sent = False
        super().send_response(code, message)

    def send_header(self, keyword, value):
        if keyword.lower() == "accept-ranges":
            self._accept_ranges_sent = True
        super().send_header(keyword, value)

    def end_headers(self):
        if not getattr(self, "_accept_ranges_sent", False):
            self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def do_GET(self):
        if not self._serve_range(head_only=False):
            super().do_GET()

    def do_HEAD(self):
        if not self._serve_range(head_only=True):
            super().do_HEAD()

    @staticmethod
    def _parse_range(header, size):
        """Return (start, end), [] for an unsatisfiable range, or None to ignore it."""
        header = header.strip()
        if not header.lower().startswith("bytes="):
            return None
        spec = header[6:].strip()
        if not spec or "," in spec or "-" not in spec:
            return None
        start_text, end_text = spec.split("-", 1)
        if not start_text and not end_text:
            return None
        try:
            if not start_text:
                suffix = int(end_text)
                if suffix <= 0 or size <= 0:
                    return []
                start = max(size - suffix, 0)
                end = size - 1
            else:
                start = int(start_text)
                if start < 0 or start >= size:
                    return []
                end = int(end_text) if end_text else size - 1
                if end < start:
                    return []
                end = min(end, size - 1)
        except ValueError:
            return None
        return start, end

    def _serve_range(self, head_only):
        """Serve a single byte range; return False to fall back to a normal response."""
        range_header = self.headers.get("Range")
        if not range_header:
            return False
        path = self.translate_path(self.path)
        if os.path.isdir(path):
            return False
        try:
            f = open(path, "rb")
        except OSError:
            return False
        try:
            fs = os.fstat(f.fileno())
            size = fs.st_size
            parsed = self._parse_range(range_header, size)
            if parsed is None:
                return False
            if parsed == []:
                self.send_response(http.HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return True
            start, end = parsed
            length = end - start + 1
            self.send_response(http.HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Type", self.guess_type(path))
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(length))
            self.send_header("Last-Modified", self.date_time_string(fs.st_mtime))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            if not head_only:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        break
                    remaining -= len(chunk)
            return True
        finally:
            f.close()


def idle_watchdog(idle_seconds: int) -> None:
    while True:
        time.sleep(60)
        with activity_lock:
            idle = time.monotonic() - last_activity
        if idle >= idle_seconds:
            os._exit(0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Zen PDF Viewer local HTTP server")
    parser.add_argument("directory", help="Directory to serve")
    parser.add_argument("--port-file", required=True, help="Write the bound port here")
    parser.add_argument(
        "--idle-seconds",
        type=int,
        default=DEFAULT_IDLE_SECONDS,
        help="Exit after this many idle seconds (default: 1800)",
    )
    args = parser.parse_args()

    os.chdir(args.directory)
    threading.Thread(target=idle_watchdog, args=(args.idle_seconds,), daemon=True).start()

    class ReuseServer(socketserver.TCPServer):
        allow_reuse_address = True

    with ReuseServer(("127.0.0.1", 0), QuietHandler) as httpd:
        port = httpd.server_address[1]
        with open(args.port_file, "w", encoding="utf-8") as port_file:
            port_file.write(str(port))
        httpd.serve_forever()

    return 0


if __name__ == "__main__":
    sys.exit(main())
