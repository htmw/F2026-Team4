"""Wanderwise ingest: destination name -> contract-valid Place[] (+ travel matrix)."""

# Force outbound HTTP to IPv4.
#
# Some OpenStreetMap hosts (notably overpass-api.de) are dual-stack: they publish
# both an A and an AAAA record. Many hosting environments — Render's free tier among
# them — have no working IPv6 route, so the HTTP client tries the AAAA address first
# and fails immediately with "[Errno 101] Network is unreachable" instead of falling
# back to IPv4. That makes every live city fetch fail in production while working fine
# on a developer laptop. Restricting name resolution to IPv4 avoids the dead route.
# All hosts we call (Overpass, Nominatim, Groq) are reachable over IPv4.
import socket as _socket

try:
    import urllib3.util.connection as _urllib3_conn

    _urllib3_conn.allowed_gai_family = lambda: _socket.AF_INET
except Exception:  # pragma: no cover - best effort; never block startup on this
    pass
