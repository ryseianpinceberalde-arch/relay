from __future__ import annotations

import re
import socket
import ipaddress


def send_magic_packet(mac_address: str, broadcast_ip: str = "255.255.255.255", port: int = 9) -> dict:
    normalized = re.sub(r"[:-]", "", mac_address.strip())
    if not re.fullmatch(r"[0-9a-fA-F]{12}", normalized):
        raise ValueError("MAC address must contain exactly 12 hexadecimal digits.")
    if not 1 <= port <= 65535:
        raise ValueError("Invalid UDP port.")
    try:
        broadcast_ip = str(ipaddress.IPv4Address(broadcast_ip.strip()))
    except ipaddress.AddressValueError as exc:
        raise ValueError("Broadcast address must be a valid IPv4 address.") from exc
    mac = bytes.fromhex(normalized)
    packet = b"\xff" * 6 + mac * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(packet, (broadcast_ip, port))
    return {"mac": ":".join(normalized[index:index + 2] for index in range(0, 12, 2)).upper(), "broadcast": broadcast_ip, "port": port}
