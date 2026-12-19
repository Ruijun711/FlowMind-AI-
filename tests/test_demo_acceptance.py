import importlib.util
import socket
import sys
from pathlib import Path

import dotenv
import dotenv.main


def test_acceptance_demo_passes_every_check_offline(monkeypatch, capsys):
    # The owner uses this script to accept FM-02 to FM-04; keep it in step with the app.
    # It must stay free and offline: no .env, no network.
    monkeypatch.setattr(sys, "path", list(sys.path))  # undo the script's sys.path change

    def no_dotenv(*args, **kwargs):
        raise AssertionError("the demo must not read .env")

    real_connect = socket.socket.connect

    def local_only(sock, address):
        # Windows' asyncio loop connects a socket pair over loopback; anything else is network.
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError("the demo must not open a network connection")
        return real_connect(sock, address)

    monkeypatch.setattr(dotenv, "load_dotenv", no_dotenv)
    monkeypatch.setattr(dotenv.main, "load_dotenv", no_dotenv)
    monkeypatch.setattr(socket.socket, "connect", local_only)

    path = Path(__file__).resolve().parents[1] / "scripts" / "demo_acceptance.py"
    spec = importlib.util.spec_from_file_location("demo_acceptance", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main() == 0
    output = capsys.readouterr().out
    assert "共 20 項檢查：20 項符合，0 項不符合。" in output
