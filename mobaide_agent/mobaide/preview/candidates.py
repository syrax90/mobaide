"""Ports that the processes of one session listen on: hints for a grant.

Only the session's own process tree is read, one process at a time.
System-wide ``psutil.net_connections()`` raises ``AccessDenied`` on macOS without
root; the per-process call works for the user's own processes.
"""
from __future__ import annotations

from collections.abc import Iterator

MIN_PORT = 1024
_IPV4_ADDRESSES = frozenset({"127.0.0.1", "0.0.0.0"})
_IPV6_ADDRESSES = frozenset({"::1", "::"})
_LISTEN_ADDRESSES = _IPV4_ADDRESSES | _IPV6_ADDRESSES


def _listeners(pid: int) -> Iterator[tuple[str, int, str]]:
    """``(address, port, process name)`` for each loopback or wildcard TCP
    listener of ``pid`` and its descendants. A process that ends or refuses
    access mid-scan is skipped."""
    import psutil

    try:
        root = psutil.Process(pid)
        processes = [root]
        processes.extend(root.children(recursive=True))
    except psutil.Error:
        return
    for process in processes:
        try:
            for conn in process.net_connections(kind="tcp"):
                if conn.status != psutil.CONN_LISTEN or not conn.laddr:
                    continue
                if conn.laddr.ip in _LISTEN_ADDRESSES:
                    yield conn.laddr.ip, conn.laddr.port, process.name()
        except psutil.Error:
            continue


def listening_ports(pid: int, *, agent_port: int) -> list[tuple[int, str]]:
    """``(port, process name)`` for each listener of the session, by port.
    Blocking: run it in a thread."""
    found: dict[int, str] = {}
    for _, port, name in _listeners(pid):
        if port >= MIN_PORT and port != agent_port:
            found.setdefault(port, name)
    return sorted(found.items())


def loopback_address(pid: int, port: int) -> str | None:
    """The loopback address that reaches the session's own listener on
    ``port``, or None when the session has none. Blocking: run it in a thread."""
    addresses = {address for address, found, _ in _listeners(pid) if found == port}
    if not addresses:
        return None
    return "127.0.0.1" if addresses & _IPV4_ADDRESSES else "::1"
