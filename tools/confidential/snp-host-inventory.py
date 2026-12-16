#!/usr/bin/env python3
"""Read public SNP endorsement inputs without installing a host utility.

Run as root on the explicitly selected Linux x86-64 host. This tool opens
/dev/sev read-only and issues ONLY GET_ID2 and SNP_PLATFORM_STATUS. It never
initializes, commits, resets or changes firmware. Output is collection input,
not approval of firmware measurements or proof of disconnected verification.
"""
import ctypes
import json
import os
import platform
import subprocess
import sys
from urllib.parse import urlencode

# Linux v6.12 include/uapi/linux/psp-sev.h. Packed ABI, not native alignment.
# https://github.com/torvalds/linux/blob/v6.12/include/uapi/linux/psp-sev.h
GET_ID2, SNP_PLATFORM_STATUS = 8, 9
SEV_ISSUE_CMD = 0xC0105300
MAX_IDENTITIES = 32


class Packed(ctypes.LittleEndianStructure):
    # These scalar-only records use byte packing under both GCC and MSVC.
    # Explicit selection retains _pack_ on Python 3.14+; ABI tests pin the sizes.
    _layout_ = "ms"
    _pack_ = 1


class Command(Packed):
    _fields_ = [("cmd", ctypes.c_uint32), ("data", ctypes.c_uint64), ("error", ctypes.c_uint32)]


class GetID(Packed):
    _fields_ = [("address", ctypes.c_uint64), ("length", ctypes.c_uint32)]


class Status(Packed):
    _fields_ = [("major", ctypes.c_uint8), ("minor", ctypes.c_uint8), ("state", ctypes.c_uint8),
                ("rmp", ctypes.c_uint8), ("build", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("guests", ctypes.c_uint32), ("current", ctypes.c_uint64), ("reported", ctypes.c_uint64)]


def read_command(fd, command, data):
    if command not in (GET_ID2, SNP_PLATFORM_STATUS):
        raise ValueError("only read-only firmware commands are permitted")
    libc = ctypes.CDLL(None, use_errno=True)
    libc.ioctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p]
    request = Command(command, ctypes.addressof(data), 0)
    result = libc.ioctl(fd, SEV_ISSUE_CMD, ctypes.byref(request))
    if result or request.error:
        raise OSError(ctypes.get_errno(), "read-only SNP firmware query failed (firmware error %d)" % request.error)


def host_cpu():
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise ValueError("Linux x86-64 SNP host required")
    rows = json.loads(subprocess.check_output(["lscpu", "-J"], text=True, env=dict(os.environ, LC_ALL="C")))["lscpu"]
    fields = {row["field"].rstrip(":"): row["data"] for row in rows}
    product = {("25", "1"): "Milan", ("25", "17"): "Genoa"}.get((fields["CPU family"], fields["Model"]))
    if fields["Vendor ID"] != "AuthenticAMD" or product is None:
        raise ValueError("unsupported CPU; do not guess an AMD KDS product")
    sockets = int(fields["Socket(s)"])
    if not 1 <= sockets <= MAX_IDENTITIES:
        raise ValueError("invalid physical socket inventory")
    return product, sockets


def collect():
    product, sockets = host_cpu()
    fd = os.open("/dev/sev", os.O_RDONLY | os.O_CLOEXEC)
    try:
        status = Status()
        read_command(fd, SNP_PLATFORM_STATUS, status)
        if status.state != 1 or not status.rmp & 1 or status.flags & 7:
            raise ValueError("initialized SNP with unmasked VCEK endorsement is required")
        storage = ctypes.create_string_buffer(64 * MAX_IDENTITIES)
        request = GetID(ctypes.addressof(storage), len(storage))
        read_command(fd, GET_ID2, request)
        if not 0 < request.length <= len(storage) or request.length % 64:
            raise ValueError("firmware returned an invalid endorsement identity length")
        raw = storage.raw[:request.length]
        ids = [raw[offset:offset+64].hex() for offset in range(0, len(raw), 64)]
        if len(set(ids)) != len(ids) or any(value == "00" * 64 for value in ids):
            raise ValueError("firmware returned masked or duplicate endorsement identities")
        tcb = {"blSPL": status.reported & 255, "teeSPL": (status.reported >> 8) & 255,
               "snpSPL": (status.reported >> 48) & 255, "ucodeSPL": (status.reported >> 56) & 255}
        # GET_ID identifies the system. Do not invent a second ID from the
        # physical socket count; review the platform's actual endorsement scope.
        return {"schemaVersion": 1, "product": product, "physicalSockets": sockets,
                "firmwareIdentityCount": len(ids), "firmware": {
                    "apiMajor": status.major, "apiMinor": status.minor, "build": status.build},
                "reportedTCB": tcb, "urls": ["https://kdsintf.amd.com/vcek/v1/" + product + "/" + hwid + "?" + urlencode(tcb)
                                              for hwid in ids]}
    finally:
        os.close(fd)


def main():
    try:
        print(json.dumps(collect(), indent=2))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        print("SNP host inventory failed; inspect the selected host, firmware and read permissions", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
