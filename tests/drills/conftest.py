"""Fixtures for the stage-8 sanitized end-to-end pilot drills.

``offline_guard`` turns every outbound network attempt into a hard failure and
returns the attempted calls.  Only loopback sockets (used by the Windows
asyncio self-pipe) are allowed; no external request can leave the process.
"""

from __future__ import annotations

import http.client
import socket
import urllib.request

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client(tmp_settings):
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


@pytest.fixture
def offline_guard(monkeypatch):
    """Fail the test on any outbound DNS/socket/HTTP attempt."""

    attempts: list[str] = []

    def deny(label: str):
        def _raise(*args, **kwargs):
            attempts.append(label)
            raise AssertionError(f"unexpected outbound network attempt: {label}")

        return _raise

    monkeypatch.setattr(socket, "create_connection", deny("socket.create_connection"))
    monkeypatch.setattr(socket, "getaddrinfo", deny("socket.getaddrinfo"))
    monkeypatch.setattr(urllib.request, "urlopen", deny("urllib.request.urlopen"))
    monkeypatch.setattr(
        http.client.HTTPConnection, "connect", deny("http.HTTPConnection.connect")
    )
    monkeypatch.setattr(
        http.client.HTTPSConnection, "connect", deny("http.HTTPSConnection.connect")
    )
    original_socket = socket.socket
    loopback_hosts = {"127.0.0.1", "::1", "localhost"}

    def _is_loopback(address: object) -> bool:
        if isinstance(address, tuple) and address:
            return str(address[0]) in loopback_hosts
        return False

    class GuardedSocket(original_socket):
        def connect(self, address, *args, **kwargs):  # type: ignore[override]
            if _is_loopback(address):
                return super().connect(address, *args, **kwargs)
            attempts.append("socket.connect")
            raise AssertionError("unexpected outbound network attempt: socket.connect")

        def connect_ex(self, address, *args, **kwargs):  # type: ignore[override]
            if _is_loopback(address):
                return super().connect_ex(address, *args, **kwargs)
            attempts.append("socket.connect_ex")
            raise AssertionError("unexpected outbound network attempt: socket.connect_ex")

    monkeypatch.setattr(socket, "socket", GuardedSocket)
    yield attempts
    assert attempts == [], f"offline flow attempted network access: {attempts}"
