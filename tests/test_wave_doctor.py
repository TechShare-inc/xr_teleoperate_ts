"""Read-only Host PC troubleshooting, including the pre-setup case."""

import socket

import pytest

from integrations.sharpa.tools import wave_doctor as doctor


def test_usb_device_permissions(tmp_path, monkeypatch):
    monkeypatch.delenv("SHARPA_MANUS_CORE_IP", raising=False)
    device = tmp_path / "usb/1-2"
    device.mkdir(parents=True)
    with pytest.raises(ValueError, match="receiver"):
        doctor.usb_access(device.parent, tmp_path)
    for key, value in (("idVendor", "3325"), ("busnum", "1"), ("devnum", "7")):
        (device / key).write_text(value)
    (device / "idProduct").write_text("0049")
    raw = device / "1-2:1.0/0003:3325:0049.0001/hidraw/hidraw5"
    raw.mkdir(parents=True)
    usb = tmp_path / "bus/usb/001/007"
    usb.parent.mkdir(parents=True)
    usb.touch()
    with pytest.raises(ValueError, match="hidraw5"):
        doctor.usb_access(device.parent, tmp_path)
    (tmp_path / "hidraw5").touch()
    assert "access confirmed" in doctor.usb_access(device.parent, tmp_path)


def test_manus_nordic_transceiver_uses_usb_node(tmp_path, monkeypatch):
    monkeypatch.delenv("SHARPA_MANUS_CORE_IP", raising=False)
    device = tmp_path / "usb/5-1.3"
    (device / "5-1.3:1.0/0003:1915:83FD.0020/hidraw/hidraw1").mkdir(parents=True)
    for key, value in (("idVendor", "1915"), ("busnum", "5"), ("devnum", "9")):
        (device / key).write_text(value)
    product = device / "idProduct"
    product.write_text("1234")
    with pytest.raises(ValueError, match="receiver"):
        doctor.usb_access(device.parent, tmp_path)
    product.write_text("83fd")
    with pytest.raises(ValueError, match="005/009"):
        doctor.usb_access(device.parent, tmp_path)
    usb = tmp_path / "bus/usb/005/009"
    usb.parent.mkdir(parents=True)
    usb.touch()
    with pytest.raises(ValueError, match="3325:0049"):
        doctor.usb_access(device.parent, tmp_path)


def test_doctor_never_registers(monkeypatch):
    host = "127.0.0.1"
    monkeypatch.setattr(doctor.network, "direct_route", lambda ip: {"prefsrc": ip})
    with socket.socket() as listener:
        listener.bind((host, 0))
        listener.listen()
        listener.settimeout(1)
        monkeypatch.setattr(doctor.network, "RELAY_PORT", listener.getsockname()[1])
        assert host in doctor.relay(host)
        conn, _ = listener.accept()
        with conn:
            conn.settimeout(1)
            assert conn.recv(64) == b""


def test_missing_setup_still_checks_usb_and_relay(monkeypatch, capsys):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    monkeypatch.setattr(doctor, "usb_access", lambda: "USB checked")
    monkeypatch.setattr(doctor, "relay", lambda ip: "Relay checked")
    assert doctor.main("localhost", "missing", "left", "right") == 1
    output = capsys.readouterr().out
    assert "nmcli" in output and "./ts_teleop setup" in output
    assert "USB checked" in output and "Relay checked" in output
