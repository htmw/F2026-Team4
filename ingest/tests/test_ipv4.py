"""Importing the ingest package forces outbound HTTP to IPv4.

Dual-stack OpenStreetMap hosts (overpass-api.de) fail on hosts with no IPv6 route,
because the client tries the AAAA address first. See ingest/__init__.py.
"""

from __future__ import annotations

import socket

import urllib3.util.connection as urllib3_conn


def test_importing_ingest_restricts_resolution_to_ipv4():
    import ingest  # noqa: F401 - the import is what applies the patch

    assert urllib3_conn.allowed_gai_family() == socket.AF_INET
