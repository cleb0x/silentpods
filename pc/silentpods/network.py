"""Receives AirPods motion from the iPhone app over UDP and advertises this PC with Bonjour so the
phone finds it on its own. See ios/SilentPods/Bridge.swift for the packet format."""

from __future__ import annotations

import json
import queue
import re
import socket
import threading
import time

from .recognizer import Sample

PORT = 47800
SERVICE_TYPE = "_silentpods._udp.local."


def lan_ip() -> str:
    """The IPv4 address of the network adapter that leads to the internet (usually the Wi-Fi/Ethernet one)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; this only picks the route
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def pc_name() -> str:
    return socket.gethostname() or "PC"


class PhoneLink:
    """Background UDP receiver. Puts ('m', Sample), ('hold', bool), ('hello', dict) on `events`."""

    def __init__(self, port: int = PORT) -> None:
        self.port = port
        self.events: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self.phone_addr: tuple[str, int] | None = None
        self.phone_name = ""
        self.airpods = False
        self.loc = ""  # which AirPod sends the motion: "left", "right" or "" (unknown / older app)
        self.last_packet = 0.0
        self.last_motion = 0.0
        self.status: dict = {}
        self.ip = lan_ip()
        self.discovery_error: str | None = None
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("0.0.0.0", port))  # raises OSError if SilentPods is already running
        self._sock.settimeout(0.5)
        if hasattr(socket, "SIO_UDP_CONNRESET"):  # Windows: don't error when the phone goes away
            self._sock.ioctl(socket.SIO_UDP_CONNRESET, False)
        self._running = True
        self._zc = None
        self._info = None
        threading.Thread(target=self._loop, name="phone-link", daemon=True).start()
        threading.Thread(target=self._advertise, name="bonjour", daemon=True).start()

    # -- state -----------------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return time.monotonic() - self.last_packet < 3.0

    @property
    def streaming(self) -> bool:
        return time.monotonic() - self.last_motion < 1.5

    @property
    def qr_url(self) -> str:
        return f"silentpods://connect?host={self.ip}&port={self.port}"

    def set_status(self, **fields) -> None:
        """Update what the phone shows (prompt, last word, ...) and push it right away."""
        changed = any(self.status.get(k) != v for k, v in fields.items())
        self.status.update(fields)
        if changed:
            self._send_status()

    # -- receiving ---------------------------------------------------------------------------

    def _loop(self) -> None:
        while self._running:
            try:
                data, addr = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                if not self._running:
                    return
                continue  # Windows reports ICMP "port unreachable" as an error on the next recv
            try:
                p = json.loads(data)
                kind = p.get("type")
            except (ValueError, AttributeError):
                continue
            now = time.monotonic()
            self.last_packet = now
            new_phone = addr != self.phone_addr
            self.phone_addr = addr
            if kind == "m":
                try:
                    self.events.put(("m", Sample.from_packet(p)))
                    self.last_motion = now
                    loc = p.get("loc")
                    if loc in ("left", "right", ""):
                        self.loc = loc
                except (KeyError, IndexError, TypeError, ValueError):
                    pass
            elif kind == "hello":
                self.phone_name = str(p.get("device", "iPhone"))
                self.airpods = bool(p.get("airpods"))
                self.events.put(("hello", p))
                self._send_status()
            elif kind == "hold":
                self.events.put(("hold", bool(p.get("down"))))
            if new_phone:
                self._send_status()

    def _send_status(self) -> None:
        if not self.phone_addr:
            return
        msg = {"type": "status", "pc": pc_name(), **self.status}
        try:
            self._sock.sendto(json.dumps(msg).encode(), self.phone_addr)
        except OSError:
            pass

    # -- Bonjour -----------------------------------------------------------------------------

    def _advertise(self) -> None:
        try:
            from zeroconf import IPVersion, ServiceInfo, Zeroconf
        except ImportError:
            self.discovery_error = "zeroconf is not installed; use the QR code or type the address."
            return
        try:
            host = re.sub(r"[^A-Za-z0-9-]", "-", pc_name())[:60] or "pc"
            self._info = ServiceInfo(
                SERVICE_TYPE,
                f"{pc_name()}.{SERVICE_TYPE}",
                addresses=[socket.inet_aton(self.ip)],
                port=self.port,
                properties={"v": "1"},
                server=f"{host}-silentpods.local.",
            )
            self._zc = Zeroconf(interfaces=[self.ip], ip_version=IPVersion.V4Only)
            self._zc.register_service(self._info, allow_name_change=True)
        except Exception as e:  # noqa: BLE001 - discovery is optional; QR/manual still work
            self.discovery_error = f"Automatic discovery is off ({e}). Use the QR code or type the address."

    def close(self) -> None:
        self._running = False
        try:
            if self._zc and self._info:
                self._zc.unregister_service(self._info)
            if self._zc:
                self._zc.close()
        except Exception:  # noqa: BLE001
            pass
        self._sock.close()
