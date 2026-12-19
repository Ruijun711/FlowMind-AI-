import importlib.util
import socket
import sys
from pathlib import Path

import dotenv
import dotenv.main

LOCAL = ("127.0.0.1", "::1", "localhost")


def test_acceptance_demo_passes_every_check_offline(monkeypatch, capsys):
    # The owner uses this script to accept FM-02 to FM-04; keep it in step with the app.
    # It must stay free and offline: no .env, no network. Violations are recorded as well as
    # raised, because the app's own `except Exception` could swallow the exception.
    monkeypatch.setattr(sys, "path", list(sys.path))  # undo the script's sys.path change
    violations = []

    def no_dotenv(*args, **kwargs):
        violations.append("load_dotenv")
        raise AssertionError("the demo must not read .env")

    def guard(real, what):
        def checked(*args, **kwargs):
            # Windows' asyncio loop connects a socket pair over loopback; anything else is network.
            if what == "getaddrinfo":
                host = args[0] if args else kwargs.get("host")
            else:
                address = args[-1] if args else kwargs.get("address")
                host = address[0] if isinstance(address, tuple) else address
            if host not in LOCAL:
                violations.append(f"{what} {host}")
                raise AssertionError("the demo must not use the network")
            return real(*args, **kwargs)
        return checked

    monkeypatch.setattr(dotenv, "load_dotenv", no_dotenv)
    monkeypatch.setattr(dotenv.main, "load_dotenv", no_dotenv)
    monkeypatch.setattr(socket.socket, "connect", guard(socket.socket.connect, "connect"))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(socket.socket.connect_ex, "connect_ex"))
    monkeypatch.setattr(socket, "getaddrinfo", guard(socket.getaddrinfo, "getaddrinfo"))

    path = Path(__file__).resolve().parents[1] / "scripts" / "demo_acceptance.py"
    spec = importlib.util.spec_from_file_location("demo_acceptance", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.main()
    output = capsys.readouterr().out
    assert violations == []
    assert result == 0
    assert "共 21 項檢查：21 項符合，0 項不符合。" in output
