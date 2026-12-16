"""Shared fixtures for the stage-8 privacy / boundary security tests.

These fixtures are opt-in (no autouse) so the existing security tests keep
their exact behaviour.  ``offline_guard`` turns every outbound network attempt
into a hard test failure and returns the list of attempted calls; it only
exists inside the running pytest process and never touches the workspace.
"""

from __future__ import annotations

import http.client
import io
import logging
import socket
import urllib.request

import pytest

from app.core.logging import LOGGER_NAME, configure_logging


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
    monkeypatch.setattr(http.client.HTTPConnection, "connect", deny("http.HTTPConnection.connect"))
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", deny("http.HTTPSConnection.connect"))
    original_socket = socket.socket
    loopback_hosts = {"127.0.0.1", "::1", "localhost"}

    def _is_loopback(address: object) -> bool:
        # asyncio's Windows proactor loop creates a self-pipe with
        # socket.socketpair(), which connects to a loopback address.  Loopback
        # traffic never leaves the machine and is not an external request.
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


@pytest.fixture
def captured_logs():
    """Capture the application logger ("rag_planner") into a StringIO.

    The logger state is restored afterwards so other tests are unaffected.
    """

    logger = logging.getLogger(LOGGER_NAME)
    old_handlers = list(logger.handlers)
    old_level = logger.level
    old_propagate = logger.propagate
    stream = io.StringIO()
    configure_logging("INFO", stream=stream, force=True)
    try:
        yield stream
    finally:
        for handler in list(logger.handlers):
            if handler not in old_handlers:
                logger.removeHandler(handler)
                handler.close()
        for handler in old_handlers:
            if handler not in logger.handlers:
                logger.addHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate
