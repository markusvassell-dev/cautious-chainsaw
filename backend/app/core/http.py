"""HTTP details that have to be got right in one place.

Two of them, both about untrusted strings reaching a header.
"""

from __future__ import annotations

import re
from urllib.parse import quote

# Anything outside this is either a header-injection risk or something a filesystem on the
# other end will object to.
_UNSAFE_FILENAME = re.compile(r'[^A-Za-z0-9 ._\-()\[\]]+')


def content_disposition(filename: str, fallback: str = "download") -> str:
    """Build a `Content-Disposition` value that a filename cannot break out of.

    Filenames here come from Karbon or from an upload, so they are attacker-influenced. A
    filename containing a double quote ends the quoted string early; one containing CR or
    LF splits the response into two, which is response splitting — the attacker chooses the
    second set of headers and the body that follows.

    Both forms are emitted: an ASCII `filename=` for old clients, and RFC 5987
    `filename*=UTF-8''…` so a client whose statement is called `Ríos-2025.pdf` still gets
    a sensible name rather than `R-os-2025.pdf`.
    """
    stripped = (filename or "").strip().replace("\\", "-").replace("/", "-")
    ascii_name = _UNSAFE_FILENAME.sub("-", stripped).strip("-. ")[:180] or fallback
    utf8_name = quote(stripped[:180] or fallback, safe="")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}"


# Applied to every response. None of these replace the controls elsewhere in the system;
# they are the cheap layer that limits what a mistake elsewhere can become.
SECURITY_HEADERS: dict[str, str] = {
    # Stops a browser second-guessing a declared content type. Without it a stored file
    # served as text/plain can be sniffed as HTML and run in the user's session.
    "X-Content-Type-Options": "nosniff",
    # This app has no reason to be framed, and clickjacking a dashboard whose buttons
    # approve financial work and delete client records is worth ruling out.
    "X-Frame-Options": "DENY",
    # Do not leak the dashboard URL — which contains client and run identifiers — to any
    # third party a user navigates to.
    "Referrer-Policy": "no-referrer",
    # The API serves JSON and file downloads; it should never be executing anything.
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=(), payment=()",
}

# Only over HTTPS, and only in production: sending HSTS from a local http:// dev server
# would pin the developer's browser to https on localhost.
HSTS_HEADER = ("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
