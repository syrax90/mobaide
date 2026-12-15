"""Ports that the processes of one session listen on: hints for a grant.

Only the session's own process tree is read, one process at a time.
System-wide ``psutil.net_connections()`` raises ``AccessDenied`` on macOS without
root; the per-process call works for the user's own processes.
"""
from __future__ import annotations

MIN_PORT = 1024
_LISTEN_ADDRESSES = frozenset({"127.0.0.1", "::1", "0.0.0.0", "::"})


def listening_ports(pid: int, *, agent_port: int) -> list[tuple[int, str]]:
    """``(port, process name)`` for each loopback or wildcard TCP listener of
    ``pid`` and its descendants, by port. Blocking: run it in a thread. A
    process that ends or refuses access mid-scan is skipped."""
    import psutil

    try:
        root = psutil.Process(pid)
        processes = [root]
        processes.extend(root.children(recursive=True))
    except psutil.Error:
        return []
    found: dict[int, str] = {}
    for process in processes:
        try:
            for conn in process.net_connections(kind="tcp"):
                if conn.status != psutil.CONN_LISTEN or not conn.laddr:
                    continue
                address, port = conn.laddr.ip, conn.laddr.port
                if address not in _LISTEN_ADDRESSES or port < MIN_PORT or port == agent_port:
                    continue
                if port not in found:
                    found[port] = process.name()
        except psutil.Error:
            continue
    return sorted(found.items())
