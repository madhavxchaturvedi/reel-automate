#!/usr/bin/env python3
"""One-shot bootloader unlock ladder over pyusb for MTK bootloaders (0E8D:201C)."""

import sys
import time
import usb.core
import usb.util
import libusb_package

VID, PID = 0x0E8D, 0x201C
EP_OUT, EP_IN = 0x01, 0x81


def find():
    return usb.core.find(
        idVendor=VID,
        idProduct=PID,
        backend=libusb_package.get_libusb1_backend(),
    )


def connect():
    dev = find()
    if dev is None:
        raise RuntimeError("device 0E8D:201C not present")
    try:
        dev.reset()
    except Exception:
        pass
    time.sleep(0.8)
    dev = find() or dev
    try:
        dev.set_configuration()
    except Exception:
        pass
    usb.util.claim_interface(dev, 0)
    for ep in (EP_OUT, EP_IN):
        try:
            dev.clear_halt(ep)
        except Exception:
            pass
    return dev


def read_resp(dev, to):
    raw = bytes(dev.read(EP_IN, 4096, timeout=to))
    if len(raw) < 4:
        return "????", raw
    return raw[:4].decode("latin-1"), raw[4:]


def send(dev, cmd, to=12000):
    print(f">>> {cmd}")
    dev.write(EP_OUT, cmd.encode("ascii") + b"\x00", timeout=to)
    while True:
        st, p = read_resp(dev, to)
        if st == "INFO":
            print("    INFO:", p.decode("latin-1", "replace"))
            continue
        print(f"    [{st}] {p.decode('latin-1', 'replace')!r}")
        return st, p


def main():
    dev = connect()
    st, p = send(dev, "getvar:unlocked")
    if st == "OKAY" and p.strip() == b"yes":
        print("ALREADY UNLOCKED")
        return 0

    for cmd in ("flashing unlock", "oem unlock", "oem unlock-go"):
        try:
            st, p = send(dev, cmd)
        except Exception as e:
            print(f" !! {cmd} failed: {type(e).__name__}: {e}")
            return 3
        if st == "OKAY":
            print(f"UNLOCK ACCEPTED via: {cmd}")
            time.sleep(2)
            try:
                d2 = connect()
                send(d2, "getvar:unlocked")
            except Exception as e:
                print("    recheck failed (device likely rebooting):", e)
            return 0

    print("ALL UNLOCK COMMANDS REFUSED")
    return 2


if __name__ == "__main__":
    sys.exit(main())
