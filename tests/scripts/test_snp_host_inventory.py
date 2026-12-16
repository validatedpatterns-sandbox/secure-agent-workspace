"""Read-only firmware ABI and endorsement inventory boundary checks."""
import ctypes
import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "snp_host_inventory", Path(__file__).resolve().parents[2] / "tools/confidential/snp-host-inventory.py")
host = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(host)


def inventory(monkeypatch, *, ids=None, length=None, flags=0):
    ids = ids if ids is not None else [b"a" * 64, b"b" * 64]
    calls = []
    monkeypatch.setattr(host, "host_cpu", lambda: ("Genoa", 2))
    def open_device(path, mode):
        assert path == "/dev/sev" and mode == host.os.O_RDONLY | host.os.O_CLOEXEC
        return 42
    monkeypatch.setattr(host.os, "open", open_device)
    monkeypatch.setattr(host.os, "close", lambda fd: calls.append(("close", fd)))
    def read(fd, command, data):
        assert fd == 42
        calls.append(command)
        if command == host.SNP_PLATFORM_STATUS:
            data.state, data.rmp, data.flags = 1, 1, flags
            data.major, data.minor, data.build = 1, 58, 20
            data.reported = 12 | (28 << 48) | (240 << 56)
        else:
            assert command == host.GET_ID2
            raw = b"".join(ids)
            ctypes.memmove(data.address, raw, len(raw))
            data.length = len(raw) if length is None else length
    monkeypatch.setattr(host, "read_command", read)
    return calls


def test_packed_linux_abi_and_all_returned_identities(monkeypatch):
    assert [ctypes.sizeof(t) for t in (host.Command, host.GetID, host.Status)] == [16, 12, 32]
    calls = inventory(monkeypatch)
    result = host.collect()
    assert result["firmwareIdentityCount"] == result["physicalSockets"] == 2
    assert len(set(result["urls"])) == 2
    assert result["reportedTCB"] == {"blSPL": 12, "teeSPL": 0, "snpSPL": 28, "ucodeSPL": 240}
    assert calls == [host.SNP_PLATFORM_STATUS, host.GET_ID2, ("close", 42)]


def test_system_identity_count_does_not_fabricate_one_per_socket(monkeypatch):
    inventory(monkeypatch, ids=[b"a" * 64])
    result = host.collect()
    assert result["physicalSockets"] == 2 and result["firmwareIdentityCount"] == 1
    assert len(result["urls"]) == 1


@pytest.mark.parametrize("length", [0, 65, 64 * host.MAX_IDENTITIES + 64])
def test_invalid_firmware_lengths_fail_and_close_device(monkeypatch, length):
    calls = inventory(monkeypatch, length=length)
    with pytest.raises(ValueError, match="identity length"):
        host.collect()
    assert calls[-1] == ("close", 42)


@pytest.mark.parametrize("ids", [[bytes(64)], [b"a" * 64, b"a" * 64]])
def test_masked_or_duplicate_identity_is_not_coverage(monkeypatch, ids):
    calls = inventory(monkeypatch, ids=ids)
    with pytest.raises(ValueError, match="masked or duplicate"):
        host.collect()
    assert calls[-1] == ("close", 42)


@pytest.mark.parametrize("flags", [1, 2, 4])
def test_chip_masking_and_vlek_mode_are_rejected(monkeypatch, flags):
    inventory(monkeypatch, flags=flags)
    with pytest.raises(ValueError, match="unmasked VCEK"):
        host.collect()


def test_firmware_mutation_commands_are_never_dispatched():
    for command in [0, 1, 10, 11, 12]:
        with pytest.raises(ValueError, match="only read-only"):
            host.read_command(-1, command, host.Status())


@pytest.mark.parametrize("vendor,family,model,product", [
    ("AuthenticAMD", "25", "17", "Genoa"), ("AuthenticAMD", "25", "1", "Milan"),
    ("GenuineIntel", "6", "143", None), ("AuthenticAMD", "26", "17", None)])
def test_cpu_inventory_never_guesses_an_unsupported_kds_product(monkeypatch, vendor, family, model, product):
    fields = {"Vendor ID:": vendor, "CPU family:": family, "Model:": model, "Socket(s):": "2"}
    monkeypatch.setattr(host.platform, "system", lambda: "Linux")
    monkeypatch.setattr(host.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(host.subprocess, "check_output", lambda *args, **kwargs: json.dumps({
        "lscpu": [{"field": key, "data": value} for key, value in fields.items()]}))
    if product is None:
        with pytest.raises(ValueError, match="unsupported CPU"):
            host.host_cpu()
    else:
        assert host.host_cpu() == (product, 2)
