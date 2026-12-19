#!/usr/bin/env python3
"""Robust single-command fastboot client over pyusb for MTK bootloaders (0E8D:201C)."""

import sys
import time
import usb.core
import usb.util
import libusb_package

VID, PID = 0x0E8D, 0x201C
EP_OUT, EP_IN = 0x01, 0x81


def backend():
    return libusb_package.get_libusb1_backend()


def find():
    return usb.core.find(idVendor=VID, idProduct=PID, backend=backend())


def connect():
    dev = find()
    if dev is None:
        raise RuntimeError("device 0E8D:201C not present")
    try:
        dev.reset()
    except Exception:
        pass
    time.sleep(1.0)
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


def send(dev, cmd, to=8000):
    dev.write(EP_OUT, cmd.encode("ascii") + b"\x00", timeout=to)
    while True:
        st, p = read_resp(dev, to)
        if st == "INFO":
            print("INFO:", p.decode("latin-1", "replace"))
            continue
        print(f"[{st}] {p.decode('latin-1', 'replace')!r}")
        return st, p


def run(cmd, timeout=8000):
    dev = None
    try:
        dev = connect()
        return send(dev, cmd, timeout)
    finally:
        if dev is not None:
            try:
                usb.util.release_interface(dev, 0)
            except Exception:
                pass
            try:
                usb.util.dispose_resources(dev)
            except Exception:
                pass


def main():
    if len(sys.argv) < 2:
        print("Usage: python fb2.py <fastboot-command> [timeout_ms]")
        return 1
    cmd = sys.argv[1]
    to = int(sys.argv[2]) if len(sys.argv) > 2 else 8000
    for attempt in (1, 2):
        print(f"--- attempt {attempt}: {cmd!r}")
        try:
            st, _ = run(cmd, to)
            return 0 if st == "OKAY" else 2
        except Exception as e:
            print(f"    failed: {type(e).__name__}: {e}")
            time.sleep(1.5)
    return 1


if __name__ == "__main__":
    sys.exit(main())
