"""Install the offline socket audit hook in normal Python subprocesses."""

import ipaddress
import os
import socket
import sys
from functools import wraps

_SOCKET_EVENTS = {
    "socket.connect",
    "socket.sendto",
    "socket.sendmsg",
}
_LOOKUP_EVENTS = {
    "socket.getaddrinfo",
    "socket.gethostbyaddr",
    "socket.gethostbyname",
    "socket.gethostbyname_ex",
    "socket.getnameinfo",
}


def _is_loopback(host: str | bytes | None) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="replace")
    if host.lower().rstrip(".") == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


def _check_network(event: str, args: tuple) -> None:
    if event in _SOCKET_EVENTS:
        sock, address = args
        if sock.family not in (socket.AF_INET, socket.AF_INET6) or address is None:
            return
        host = address[0]
    elif event in _LOOKUP_EVENTS:
        host = args[0]
        if event == "socket.getnameinfo":
            host = host[0]
    else:
        return
    if not _is_loopback(host):
        raise RuntimeError(
            f"Offline tests prohibit external networking: {event} {host!r}"
        )


def _block_before_address_resolution() -> None:
    # CPython may resolve string addresses before emitting the connect/sendto event.
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex
    sendto = socket.socket.sendto

    @wraps(connect)
    def checked_connect(sock, address):
        _check_network("socket.connect", (sock, address))
        return connect(sock, address)

    @wraps(connect_ex)
    def checked_connect_ex(sock, address):
        _check_network("socket.connect", (sock, address))
        return connect_ex(sock, address)

    @wraps(sendto)
    def checked_sendto(sock, data, *args):
        if args:
            _check_network("socket.sendto", (sock, args[-1]))
        return sendto(sock, data, *args)

    socket.socket.connect = checked_connect
    socket.socket.connect_ex = checked_connect_ex
    socket.socket.sendto = checked_sendto


if os.environ.get("WATERLAGEN_OFFLINE_TESTS") == "1":
    _block_before_address_resolution()
    sys.addaudithook(_check_network)
