"""Run the product CX-3 BLE protocol from a Windows Central."""
import argparse
import asyncio
import csv
import hashlib
import json
from pathlib import Path
import secrets
import struct
from time import perf_counter_ns
import zlib

CONTRACT = json.loads((Path(__file__).resolve().parents[2] / "protocol/ppfr_cx3.json").read_bytes())
MSG = CONTRACT["messages"]
UUID = {label: f"7f51000{i}-b7b2-4f6a-9f3a-6c8a2d7e1000"
        for i, label in enumerate(("service", "control", "event", "image", "result"))}
HEADER = struct.Struct("<4sBBHIIIHHII")
STAGES = ("input", "jpeg_decode", "orientation", "pico", "mnp", "alignment", "color", "bdct", "gather", "encoding")


def packet(kind, request, data=b"", event=0, face=0):
    return HEADER.pack(b"FACE", 2, MSG[kind], 0, request, event, len(data), 0, 0, zlib.crc32(data), face) + data


def decode(raw):
    magic, version, kind, flags, request, event, length, index, count, crc, face = HEADER.unpack_from(raw)
    data = bytes(raw[HEADER.size:])
    if magic != b"FACE" or version != 2 or length != len(data) or zlib.crc32(data) != crc:
        raise ValueError("packet integrity")
    return kind, flags, request, event, index, count, face, data


class FaceTransfer:
    def __init__(self, meta, profile):
        size, self.crc, version, actual_profile = struct.unpack("<IIBB", meta)
        if version != 1 or actual_profile != profile or not 0 < size <= 262144 or (profile == 2 and size != 24696):
            raise ValueError("representation contract")
        self.meta = meta
        self.size = size
        self.chunks = {}
        self.total = None
        self.received = 0

    def append(self, index, count, data):
        if not 0 < count <= self.size or not 0 <= index < count or not data or self.total not in (None, count):
            raise ValueError("chunk sequence")
        self.total = count
        if index in self.chunks:
            if self.chunks[index] != data:
                raise ValueError("conflicting duplicate chunk")
            return
        self.received += len(data)
        if self.received > self.size:
            raise ValueError("payload overflow")
        self.chunks[index] = data

    def finish(self, meta):
        if meta != self.meta or self.total != len(self.chunks):
            raise ValueError("incomplete payload")
        data = b"".join(self.chunks[i] for i in range(self.total))
        if len(data) != self.size or zlib.crc32(data) != self.crc:
            raise ValueError("payload integrity")
        return data


class Central:
    def __init__(self, link, args):
        self.link, self.args = link, args
        self.inbox = asyncio.Queue()
        self.request_id = secrets.randbelow(0x70000000) + 1

    def notify(self, characteristic, data):
        try:
            self.inbox.put_nowait((perf_counter_ns(), len(data), decode(data)))
        except (ValueError, struct.error) as error:
            print(f"Discarded packet: {error}", flush=True)

    async def write(self, kind, **kwargs):
        target = "result" if kind in ("PAYLOAD_RECEIVED_ACK", "RECOGNITION_DONE_ACK") else "control"
        await self.link.write_gatt_char(UUID[target], packet(kind, self.request_id, **kwargs), response=True)

    async def next(self, deadline):
        while self.link.is_connected:
            remaining = (deadline - perf_counter_ns()) / 1e9
            if remaining <= 0:
                raise TimeoutError("request deadline")
            try:
                now, wire, msg = await asyncio.wait_for(self.inbox.get(), min(remaining, 3))
            except TimeoutError:
                continue
            if msg[2] == self.request_id:
                return now, wire, msg
        raise ConnectionError("BLE disconnected")

    async def capabilities(self):
        self.request_id += 1
        await self.write("GET_CAPABILITIES")
        now, wire, msg = await self.next(perf_counter_ns() + 5_000_000_000)
        if msg[0] != MSG["CAPABILITIES"]:
            raise ValueError("expected capabilities")
        version, modes, sources, maximum = struct.unpack("<BBHH", msg[-1])
        if version != CONTRACT["version"] or modes != 15 or sources != 3:
            raise ValueError("incompatible capabilities")
        print(f"Capabilities protocol={version} modes=0x{modes:x} sources={sources} samples={maximum}", flush=True)

    async def capture(self, mode, sample, phase, repetition, reference=None):
        self.request_id += 1
        profile = CONTRACT["modes"][mode]["representation"]
        params = struct.pack("<BBBBHH", 1, int(mode, 2), int(bool(sample)), int(reference is not None), sample, int(self.args.correctness and bool(sample)))
        start = perf_counter_ns()
        row = {"mode": mode, "sample_id": sample, "phase": phase, "repetition": repetition,
               "request_id": self.request_id, "status": "timeout", "faces": [], "application_rx_bytes": 0}
        transfers, times, attempts, metrics = {}, {}, {}, {}
        cached = {}
        active_event = None
        try:
            await self.write("RECOGNITION_REQUEST", data=params)
            deadline = start + self.args.timeout * 1_000_000_000
            while True:
                now, wire, msg = await self.next(deadline)
                kind, flags, _, event, index, count, face, data = msg
                row["application_rx_bytes"] += wire
                elapsed = (now - start) / 1e6
                if kind == MSG["RECOGNITION_ACCEPTED"]:
                    if not event or active_event not in (None, event):
                        raise ValueError("event correlation")
                    active_event = event
                    row.update(event_id=event, accepted_ms=elapsed)
                elif kind == MSG["REQUEST_ERROR"]:
                    if event not in (0, active_event):
                        raise ValueError("error event correlation")
                    row.setdefault("errors", []).append({"face": face, "code": struct.unpack("<H", data)[0]})
                    if face == 0xffffffff:
                        row["status"] = "request_error"
                        break
                elif event != active_event or active_event is None:
                    raise ValueError("event correlation")
                elif kind == MSG["FACE_METRICS"]:
                    metrics[face] = {name: (None if value == 0xffffffff else value)
                                     for name, value in zip(STAGES, struct.unpack("<10I", data))}
                elif kind == MSG["FACE_PAYLOAD_BEGIN"]:
                    if flags != 1 or face >> 16 <= (face & 65535):
                        raise ValueError("face correlation")
                    transfers[face] = FaceTransfer(data, profile)
                    times[face] = now
                    attempts[face] = attempts.get(face, 0) + 1
                elif kind == MSG["FACE_PAYLOAD_CHUNK"] and face in transfers:
                    transfers[face].append(index, count, data)
                elif kind == MSG["FACE_PAYLOAD_END"] and face in transfers:
                    transfer = transfers.pop(face)
                    try:
                        payload = transfer.finish(data)
                    except ValueError as error:
                        row.setdefault("integrity_errors", []).append(str(error))
                        continue
                    if self.args.drop_first_ack and attempts[face] == 1:
                        continue
                    await self.write("PAYLOAD_RECEIVED_ACK", data=struct.pack("<I", transfer.crc), event=event, face=face)
                    ack_write_ms = (perf_counter_ns() - now) / 1e6
                    if face not in cached:
                        milliseconds = (now - times[face]) / 1e6
                        record = dict(face_id=face & 65535, payload_bytes=len(payload),
                                      sha256=hashlib.sha256(payload).hexdigest(), chunks=transfer.total,
                                      transfer_ms=milliseconds, goodput_kbps=8 * len(payload) / milliseconds,
                                      payload_ack_write_ms=ack_write_ms, stages_us=metrics.get(face))
                        if self.args.save_payloads:
                            folder = Path(self.args.save_payloads)
                            folder.mkdir(parents=True, exist_ok=True)
                            (folder / f"{self.request_id}_{face & 65535}.{('jpg' if profile == 1 else 'fp16')}").write_bytes(payload)
                        if reference:
                            try:
                                record.update(await asyncio.to_thread(reference.infer, mode, payload))
                            except Exception as error:
                                record["inference_error"] = str(error)
                        cached[face] = record
                        row["faces"].append(record)
                    cached[face]["retransmissions"] = attempts[face] - 1
                    if reference:
                        record = cached[face]
                        status = 3 if "inference_error" in record else 1
                        await self.write("RECOGNITION_DONE_ACK", data=bytes([status]), event=event, face=face)
                elif kind == MSG["REQUEST_COMPLETE"]:
                    delivered, failed = struct.unpack("<HH", data)
                    row.update(delivered=delivered, failed=failed, request_ms=elapsed,
                               status="partial" if failed else "ok" if delivered else "no_face")
                    break
        except (TimeoutError, ConnectionError, OSError, ValueError, struct.error) as error:
            row["status"] = "timeout" if isinstance(error, TimeoutError) else "error"
            row["detail"] = str(error) or type(error).__name__
        return row


def schedule(args):
    if args.easy_benchmark:
        for mode in ("00", "10"):
            yield mode, 1, "cold_order", 0
        for index in range(20):
            for mode in ("00", "10") if index % 2 == 0 else ("10", "00"):
                yield mode, index % 28 + 1, "warmup", index + 1
        for rep in range(1, 4):
            for sample in range(1, 29):
                for mode in ("00", "10") if (rep + sample) % 2 == 0 else ("10", "00"):
                    yield mode, sample, "measured", rep
    else:
        for rep in range(1, args.repetitions + 1):
            for sample in args.sample:
                for mode in args.mode:
                    yield mode, sample, "smoke", rep


async def run(args):
    from bleak import BleakClient, BleakScanner
    reference = None
    if args.experiment:
        from reference_smoke import Reference
        reference = Reference(args.experiment)
    devices = await BleakScanner.discover(timeout=args.scan, return_adv=True)
    candidates = [device for device, advert in devices.values()
                  if (args.address and device.address.casefold() == args.address.casefold())
                  or (not args.address and UUID["service"] in advert.service_uuids)]
    if len(candidates) != 1:
        print([(device.address, device.name) for device, _ in devices.values()])
        raise RuntimeError(f"Expected one ESP32 BLE advertiser, found {len(candidates)}")
    if args.discover:
        print(candidates[0])
        return
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.with_suffix(".jsonl").open("x", encoding="utf-8") as journal:
        async with BleakClient(candidates[0]) as link:
            central = Central(link, args)
            await link.start_notify(UUID["event"], central.notify)
            await link.start_notify(UUID["image"], central.notify)
            await central.capabilities()
            rows = []
            for mode, sample, phase, repetition in schedule(args):
                row = await central.capture(mode, sample, phase, repetition, reference)
                rows.append(row)
                journal.write(json.dumps(row) + "\n")
                journal.flush()
                print(mode, sample, phase, repetition, row["status"], row.get("request_ms"), flush=True)
    args.output.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    with args.output.with_suffix(".csv").open("w", newline="", encoding="utf-8") as handle:
        fields = sorted({key for row in rows for key in row})
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value) if isinstance(value, (list, dict)) else value for key, value in row.items()})


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address")
    parser.add_argument("--discover", action="store_true")
    parser.add_argument("--scan", type=float, default=6)
    parser.add_argument("--mode", nargs="+", choices=CONTRACT["modes"], default=["00"])
    parser.add_argument("--sample", nargs="+", type=int, choices=range(29), default=[0], metavar="0..28")
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--correctness", action="store_true", help="Write local SD diagnostic outputs with fixed C6 rank")
    parser.add_argument("--easy-benchmark", action="store_true")
    parser.add_argument("--drop-first-ack", action="store_true")
    parser.add_argument("--experiment", type=Path, help="Enable FULL_REFERENCE inference from this AG-4 root")
    parser.add_argument("--save-payloads", type=Path, help="Local private output directory")
    parser.add_argument("--output", type=Path, default=Path("cx3_ble.json"))
    args = parser.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    cli()
