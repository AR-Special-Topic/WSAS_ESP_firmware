"""Capture ESP32-S3 USB-Serial/JTAG text, optionally restarting before capture."""
import argparse
from pathlib import Path
from time import monotonic, sleep

import serial
from esp_pylib.serial_reset import hard_reset


def open_port(port):
    until = monotonic() + 8
    while True:
        try:
            stream = serial.Serial(port, 115200, timeout=0.2)
            stream.dtr = False
            stream.rts = False
            return stream
        except (serial.SerialException, OSError):
            if monotonic() >= until:
                raise
            sleep(0.15)


def capture(port, destination, seconds, reset):
    stream = open_port(port)
    if reset:
        try:
            hard_reset(stream, hold_delay=0.2, post_release_delay=0)
        except (serial.SerialException, OSError):
            stream.close()
            stream = open_port(port)
    deadline = monotonic() + seconds
    with destination.open("xb", buffering=0) as output:
        try:
            while monotonic() < deadline:
                try:
                    data = stream.read(stream.in_waiting or 1)
                except (serial.SerialException, OSError):
                    if not reset:
                        raise
                    stream.close()
                    stream = open_port(port)
                    continue
                if data:
                    output.write(data)
        finally:
            stream.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--seconds", type=float, default=12)
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    capture(args.port, args.destination, args.seconds, args.reset)
