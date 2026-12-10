#!/usr/bin/env python3
"""Capture vital signs from a Philips IntelliVue monitor over LAN (UDP).

Python port of the LAN mode of VSCaptureMP 1.011 (C) John George K.
It speaks the IntelliVue Data Export protocol on UDP port 24105:

  1. send an association request, receive the association response
  2. receive the MDS Create Event Report and acknowledge it
  3. send extended poll requests for numerics (and optionally waves)
     at the chosen interval, plus keep-alives
  4. decode poll replies and write CSV (optionally POST JSON / publish MQTT)

Example:
    python3 vscapture_lan.py --ip 192.168.1.50 --interval 1 --waveset 0

Press Ctrl+C to stop; the association is released before exiting.
"""

import argparse
import csv
import json
import os
import signal
import socket
import struct
import sys
import threading
import time
import urllib.request
from datetime import datetime, timedelta

import intellivue_constants as C

PORT = 24105

# --interval choice -> poll period in ms (0 = single poll)
INTERVALS_MS = {1: 1000, 2: 12000, 3: 60000, 4: 300000, 5: 0}

# --waveset choice -> wave labels requested from the monitor
WAVE_SETS = {
    1: ["NLS_NOM_ECG_ELEC_POTL_II", "NLS_NOM_ECG_ELEC_POTL_I", "NLS_NOM_ECG_ELEC_POTL_III"],
    2: ["NLS_NOM_ECG_ELEC_POTL_II", "NLS_NOM_PRESS_BLD_ART_ABP", "NLS_NOM_PRESS_BLD_ART",
        "NLS_NOM_PULS_OXIM_PLETH", "NLS_NOM_PRESS_BLD_VEN_CENT", "NLS_NOM_RESP"],
    3: ["NLS_NOM_ECG_ELEC_POTL_AVR", "NLS_NOM_ECG_ELEC_POTL_AVL", "NLS_NOM_ECG_ELEC_POTL_AVF"],
    4: ["NLS_NOM_ECG_ELEC_POTL_V1", "NLS_NOM_ECG_ELEC_POTL_V2", "NLS_NOM_ECG_ELEC_POTL_V3"],
    5: ["NLS_NOM_ECG_ELEC_POTL_V4", "NLS_NOM_ECG_ELEC_POTL_V5", "NLS_NOM_ECG_ELEC_POTL_V6"],
    6: ["NLS_EEG_NAMES_EEG_CHAN1_LBL", "NLS_EEG_NAMES_EEG_CHAN2_LBL",
        "NLS_EEG_NAMES_EEG_CHAN3_LBL", "NLS_EEG_NAMES_EEG_CHAN4_LBL"],
    7: ["NLS_NOM_PRESS_BLD_ART_ABP", "NLS_NOM_PRESS_BLD_ART"],
    8: ["NLS_NOM_ECG_ELEC_POTL", "NLS_NOM_PULS_OXIM_PLETH", "NLS_NOM_PRESS_BLD_ART_ABP",
        "NLS_NOM_PRESS_BLD_ART", "NLS_NOM_PRESS_BLD_VEN_CENT", "NLS_NOM_AWAY_CO2"],
    9: ["NLS_NOM_ECG_ELEC_POTL_II", "NLS_NOM_PRESS_BLD_ART", "NLS_NOM_PRESS_INTRA_CRAN",
        "NLS_NOM_PRESS_INTRA_CRAN_2", "NLS_NOM_PRESS_BLD_VEN_CENT", "NLS_NOM_TEMP_BLD"],
    10: ["NLS_VUELINK_FLX1_NPS_TEXT_WAVE1", "NLS_VUELINK_FLX1_NPS_TEXT_WAVE2",
         "NLS_VUELINK_FLX1_NPS_TEXT_WAVE3", "NLS_VUELINK_FLX1_NPS_TEXT_WAVE4"],
}
WAVESET_ALL = 11

# Remote operation types (offset 4 of every data packet)
RO_INVOKE, RO_RESULT, RO_ERROR, RO_LINKED_RESULT = 1, 2, 3, 5
# Action types in poll replies
ACT_POLL_MDIB_DATA, ACT_POLL_MDIB_DATA_EXT = 0x0C16, 0xF13B

# Attribute ids
ATTR_ID_LABEL = 0x0924
ATTR_ID_LABEL_STRING = 0x0927
ATTR_NU_VAL_OBS = 0x0950
ATTR_NU_CMPD_VAL_OBS = 0x094B
ATTR_SA_VAL_OBS = 0x096E
ATTR_SA_CMPD_VAL_OBS = 0x0967
ATTR_SA_SPECN = 0x096D
ATTR_SCALE_SPECN_I16 = 0x096F
ATTR_TIME_STAMP_ABS = 0x0987
ATTR_TIME_STAMP_REL = 0x098F
ATTR_PRIORITY_LIST = 0xF23A

NOM_MOC_VMS_MDS = 0x0021

# FLOAT-Type special values: NaN, NRes, +INF, -INF
FLOAT_SPECIALS = {0x7FFFFF, 0x800000, 0x7FFFFE, 0x800002}

# Fallback scale ranges used when the monitor sent none (from VSCaptureMP)
DEFAULT_SCALES = {
    0x0100: (-40.96, 40.955, 0, 16383),   # ECG
    0x4A10: (-40.0, 520.0, 160, 9120),    # ABP
    0x5000: (-0.6, 1.9, 0, 4095),         # RESP
}

TIME_FMT = "%d-%m-%Y %H:%M:%S.%f"


def fmt_time(dt):
    return dt.strftime(TIME_FMT)[:-3]


def float_type(raw):
    """Decode an IntelliVue 32-bit FLOAT-Type (8-bit exponent, 24-bit mantissa)."""
    if raw in FLOAT_SPECIALS:
        return None
    exponent = struct.unpack(">b", bytes([raw >> 24]))[0]
    mantissa = raw & 0xFFFFFF
    if mantissa & 0x800000:
        mantissa -= 0x1000000
    return mantissa * 10.0 ** exponent


def bcd(value):
    return 0 if value == 0xFF else (value >> 4) * 10 + (value & 0x0F)


def bcd_datetime(buf):
    century, year, month, day, hour, minute, second, frac = (bcd(b) for b in buf[:8])
    if century * 100 + year == 0:
        return None
    return datetime(century * 100 + year, month, day, hour, minute, second, frac * 10000)


def build_priority_list_msg(label_names):
    """CMD_CONFIRMED_SET of the real-time sample array priority list on the MDS."""
    ids = [C.WAVE_ID_LABELS[name] for name in label_names]
    text_ids = struct.pack(">HH", len(ids), 4 * len(ids)) + b"".join(struct.pack(">I", i) for i in ids)
    ava = struct.pack(">HH", ATTR_PRIORITY_LIST, len(text_ids)) + text_ids
    mod_entry = struct.pack(">H", 0) + ava  # modify operator REPLACE
    mod_list = struct.pack(">HH", 1, len(mod_entry)) + mod_entry
    body = struct.pack(">HHHI", NOM_MOC_VMS_MDS, 0, 0, 0) + mod_list
    roiv = struct.pack(">HHH", 0, 5, len(body)) + body
    return b"\xe1\x00\x00\x02" + struct.pack(">HH", RO_INVOKE, len(roiv)) + roiv


class Reader:
    """Big-endian cursor over a bytes object."""

    def __init__(self, data):
        self.data, self.pos = data, 0

    def u8(self):
        self.pos += 1
        return self.data[self.pos - 1]

    def u16(self):
        self.pos += 2
        return struct.unpack_from(">H", self.data, self.pos - 2)[0]

    def u32(self):
        self.pos += 4
        return struct.unpack_from(">I", self.data, self.pos - 4)[0]

    def take(self, n):
        self.pos += n
        return self.data[self.pos - n:self.pos]


class Decoder:
    """Decodes IntelliVue Data Export packets into numeric and wave records."""

    def __init__(self, calibrate_waves):
        self.calibrate_waves = calibrate_waves
        self.base_dt = datetime(1, 1, 1)
        self.base_rel = 0
        self.labels = {}       # obj handle -> label string
        self.sa_specs = {}     # obj handle -> (array_size, sample_size, significant_bits, flags)
        self.scales = {}       # obj handle -> (lower_abs, upper_abs, lower_scaled, upper_scaled)

    def abs_time(self, rel):
        return self.base_dt + timedelta(milliseconds=abs(rel - self.base_rel) * 0.125)

    def parse_mds_create(self, pkt):
        r = Reader(pkt)
        r.take(34)
        count, length = r.u16(), r.u16()
        attrs = Reader(r.take(length))
        for _ in range(count):
            attr_id, alen = attrs.u16(), attrs.u16()
            value = attrs.take(alen)
            if attr_id == ATTR_TIME_STAMP_ABS:
                self.base_dt = bcd_datetime(value) or self.base_dt
            elif attr_id == ATTR_TIME_STAMP_REL:
                self.base_rel = struct.unpack(">I", value[:4])[0]

    def decode_poll(self, pkt, linked):
        """Return (relative_time, numerics, waves) for a poll reply, or None."""
        action = struct.unpack_from(">H", pkt, 22 if linked else 20)[0]
        if action == ACT_POLL_MDIB_DATA:
            header_size, reply_size = (46 if linked else 44), 20
        elif action == ACT_POLL_MDIB_DATA_EXT:
            header_size, reply_size = (48 if linked else 46), 22
        else:
            return None

        reply = Reader(pkt[header_size - reply_size:header_size])
        reply.u16()  # poll number
        if action == ACT_POLL_MDIB_DATA_EXT:
            reply.u16()  # sequence number
        rel = reply.u32()
        abs_bcd = reply.take(8)
        reply.u16()  # type partition
        if reply.u16() == NOM_MOC_VMS_MDS:
            self.base_rel = rel
            self.base_dt = bcd_datetime(abs_bcd) or self.base_dt

        numerics, waves = [], []
        r = Reader(pkt[header_size:])
        if len(r.data) < 4:
            return rel, numerics, waves
        n_contexts, length = r.u16(), r.u16()
        contexts = Reader(r.take(length))
        for _ in range(n_contexts):
            contexts.u16()  # context id
            n_obs, obs_len = contexts.u16(), contexts.u16()
            observations = Reader(contexts.take(obs_len))
            for _ in range(n_obs):
                handle = observations.u16()
                n_attrs, attrs_len = observations.u16(), observations.u16()
                attrs = Reader(observations.take(attrs_len))
                avas = []
                for _ in range(n_attrs):
                    attr_id, alen = attrs.u16(), attrs.u16()
                    avas.append((attr_id, attrs.take(alen)))
                self._decode_observation(handle, avas, numerics, waves)
        return rel, numerics, waves

    def _decode_observation(self, handle, avas, numerics, waves):
        # Labels and specifications first so the values in the same observation can use them.
        for attr_id, value in avas:
            if attr_id == ATTR_ID_LABEL_STRING:
                n = struct.unpack(">H", value[:2])[0]
                self.labels[handle] = value[2:2 + n].decode("utf-8", "replace").replace("\0", "").strip()
            elif attr_id == ATTR_SA_SPECN:
                self.sa_specs[handle] = struct.unpack(">HBBH", value[:6])
            elif attr_id == ATTR_SCALE_SPECN_I16:
                lo_abs, hi_abs, lo, hi = struct.unpack(">IIHH", value[:12])
                self.scales[handle] = (float_type(lo_abs), float_type(hi_abs), lo, hi)

        for attr_id, value in avas:
            r = Reader(value)
            if attr_id == ATTR_NU_VAL_OBS:
                numerics.append(self._numeric(handle, r))
            elif attr_id == ATTR_NU_CMPD_VAL_OBS:
                count, _ = r.u16(), r.u16()
                numerics.extend(self._numeric(handle, r) for _ in range(count))
            elif attr_id == ATTR_SA_VAL_OBS:
                waves.append(self._wave(handle, r))
            elif attr_id == ATTR_SA_CMPD_VAL_OBS:
                count, length = r.u16(), r.u16()
                inner = Reader(r.take(length))
                waves.extend(self._wave(handle, inner) for _ in range(count))

    def _name(self, handle, physio_id):
        name = C.PHYSIO_ID_NAMES.get(physio_id)
        if name is None or name == "NOM_METRIC_NOS":
            name = self.labels.get(handle, name or str(physio_id))
        return name

    def _numeric(self, handle, r):
        physio_id, _state, _unit, raw = r.u16(), r.u16(), r.u16(), r.u32()
        value = float_type(raw)
        text = "-" if value is None else f"{value:.2f}".rstrip("0").rstrip(".")
        return self._name(handle, physio_id), text

    def _wave(self, handle, r):
        physio_id, _state, length = r.u16(), r.u16(), r.u16()
        data = r.take(length)
        spec = self.sa_specs.get(handle) or self._guess_spec(length)
        _, _, significant_bits, flags = spec
        mask = (1 << significant_bits) - 1
        scale = self.scales.get(handle) or DEFAULT_SCALES.get(physio_id)

        samples = []
        for i in range(0, length - 1, 2):
            hi, lo = data[i], data[i + 1]
            if flags < 0x4000:
                hi = ((hi << 8) & mask) >> 8
            sample = struct.unpack(">h", bytes([hi, lo]))[0]
            if self.calibrate_waves and flags != 0x2000 and scale:
                sample = self._scale(sample, scale)
            samples.append(sample)
        return self._name(handle, physio_id), samples

    @staticmethod
    def _guess_spec(length):
        for size, bits, flags in ((128, 14, 0x3000), (64, 14, 0x3000), (32, 12, 0x8000), (16, 12, 0x8000)):
            if length % size == 0:
                return size, 16, bits, flags
        return 0, 16, 16, 0x4000

    @staticmethod
    def _scale(value, scale):
        lo_abs, hi_abs, lo, hi = scale
        if lo_abs is None or hi_abs is None:
            return value
        value = min(max(value, lo), hi)
        if hi == lo or hi_abs == lo_abs:
            return value
        return round(lo_abs + (value - lo) / (hi - lo) * (hi_abs - lo_abs), 2)


class Exporter:
    """Writes numerics as one consolidated CSV row per poll, waves to per-signal CSVs."""

    def __init__(self, args):
        self.args = args
        self.columns = None
        self.mqtt = None
        if args.export == 3:
            self.mqtt = connect_mqtt(args.url, args.user, args.passw)

    def numerics(self, rel, timestamp, values):
        local = fmt_time(datetime.now())
        records = [{"Timestamp": timestamp, "Relativetimestamp": str(rel), "SystemLocalTime": local,
                    "PhysioID": name, "Value": value, "DeviceID": self.args.devid}
                   for name, value in values]
        if self.args.export == 2:
            threading.Thread(target=post_json, args=(self.args.url, records), daemon=True).start()
        if self.args.export == 3:
            self.mqtt.publish(self.args.topic, json.dumps(records), qos=1, retain=True)
            return

        columns = [name for name, _ in values]
        with open("MPDataExport.csv", "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if columns != self.columns:
                w.writerow(["Time", "RelativeTime", "SystemLocalTime"] + columns)
                self.columns = columns
            w.writerow([timestamp, rel, local] + [value for _, value in values])

    def waves(self, rel, timestamp, waves):
        if self.args.export == 3:
            return
        local = fmt_time(datetime.now())
        for name, samples in waves:
            with open(f"{name}WaveExport.csv", "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerows([timestamp, rel, local, s] for s in samples)


def post_json(url, records):
    req = urllib.request.Request(url, data=json.dumps(records).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(resp.read().decode(errors="replace"))
    except Exception as e:
        print(f"JSON POST failed: {e}", file=sys.stderr)


def connect_mqtt(url, user, passw):
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        sys.exit("MQTT export needs paho-mqtt: pip install paho-mqtt")
    from urllib.parse import urlparse

    u = urlparse(url)
    secure = u.scheme in ("wss", "https")
    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, transport="websockets")
    except AttributeError:  # paho-mqtt < 2.0
        client = mqtt.Client(transport="websockets")
    client.ws_set_options(path=u.path or "/mqtt")
    if user:
        client.username_pw_set(user, passw)
    if secure:
        client.tls_set()
    client.connect(u.hostname, u.port or (443 if secure else 80), keepalive=1200)
    client.loop_start()
    return client


class Monitor:
    def __init__(self, args):
        self.args = args
        self.stop = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.connect((args.ip, PORT))
        self.decoder = Decoder(calibrate_waves=args.scale == 2)
        self.exporter = Exporter(args)
        self.pending = None  # (rel, numerics) waiting for the rest of a linked reply

    def send(self, msg):
        self.sock.send(msg)

    def recv(self, timeout):
        self.sock.settimeout(timeout)
        pkt = self.sock.recv(65535)
        if self.args.raw_log:
            with open("MPrawoutput.txt", "a") as f:
                f.write("-".join(f"{b:02X}" for b in pkt) + "\n")
        return pkt

    def associate(self):
        self.send(C.AARQ_MSG_WAVE_EXT_POLL2)
        resp = self.recv(20)
        if resp[0] == 0x0C:
            sys.exit("Monitor refused the association (is data export enabled / another client connected?)")
        if resp[0] != 0x0E:
            print(f"Warning: unexpected association response type 0x{resp[0]:02X}")
        mds = self.recv(20)
        self.handle(mds)

    def repeat(self, msg, period_ms):
        if period_ms == 0:
            self.send(msg)
            return
        while not self.stop.is_set():
            self.send(msg)
            self.stop.wait(period_ms / 1000)

    def start_background(self, target, *args):
        threading.Thread(target=target, args=args, daemon=True).start()

    def run(self):
        interval = INTERVALS_MS[self.args.interval]
        self.associate()
        self.start_background(self.repeat, C.EXT_POLL_REQUEST_MSG, interval)
        if self.args.waveset:
            self.send(C.GET_RTSA_PRIO_MSG)
            if self.args.waveset != WAVESET_ALL:
                self.send(build_priority_list_msg(WAVE_SETS[self.args.waveset]))
            self.start_background(self.repeat, C.EXT_POLL_REQUEST_WAVE_MSG, interval)
        if interval > 1000:
            self.start_background(self.repeat, C.MDS_CREATE_RESP_MSG, 6000)    # keep-alive
            self.start_background(self.repeat, C.POLL_MDS_REQUEST_MSG, 60000)  # refresh MDS time base

        last_rx = time.monotonic()
        while not self.stop.is_set():
            try:
                pkt = self.recv(1.0)
            except (socket.timeout, ConnectionRefusedError):  # refused = monitor unreachable (ICMP)
                self.flush()
                if time.monotonic() - last_rx > max(20, 2 * interval / 1000):
                    print("No data from monitor for a while; check the cable/IP.", file=sys.stderr)
                    last_rx = time.monotonic()
                continue
            last_rx = time.monotonic()
            self.handle(pkt)

    def handle(self, pkt):
        if len(pkt) < 6 or pkt[0] != 0xE1:
            return
        ro_type = struct.unpack_from(">H", pkt, 4)[0]
        if ro_type == RO_INVOKE:
            self.decoder.parse_mds_create(pkt)
            self.send(C.MDS_CREATE_RESP_MSG)
        elif ro_type in (RO_RESULT, RO_LINKED_RESULT):
            result = self.decoder.decode_poll(pkt, linked=ro_type == RO_LINKED_RESULT)
            if result:
                self.collect(*result)
        elif ro_type == RO_ERROR:
            print("Monitor returned a remote operation error", file=sys.stderr)

    def collect(self, rel, numerics, waves):
        timestamp = fmt_time(self.decoder.abs_time(rel))
        if waves:
            self.exporter.waves(rel, timestamp, waves)
        if not numerics:
            return
        for name, value in numerics:
            print(f"{timestamp}  {name}: {value}")
        # A poll can span several linked packets sharing one timestamp; emit one row per poll.
        if self.pending and self.pending[0] != rel:
            self.flush()
        if self.pending:
            self.pending[1].extend(numerics)
        else:
            self.pending = (rel, list(numerics))

    def flush(self):
        if self.pending:
            rel, numerics = self.pending
            self.pending = None
            self.exporter.numerics(rel, fmt_time(self.decoder.abs_time(rel)), numerics)

    def close(self):
        self.stop.set()
        self.flush()
        try:
            self.send(C.RLRQ_MSG)  # release the association
        except OSError:
            pass
        self.sock.close()


def ask(prompt, default=None):
    value = input(prompt).strip()
    return value or default


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ip", help="monitor IP address (Network Status menu on the monitor)")
    p.add_argument("--interval", type=int, choices=range(1, 6),
                   help="1=1s real time, 2=12s avg, 3=1min avg, 4=5min avg, 5=single poll (default 2)")
    p.add_argument("--export", type=int, choices=(1, 2, 3),
                   help="1=CSV, 2=CSV + JSON POST to --url, 3=MQTT to --url (default 1)")
    p.add_argument("--waveset", type=int, choices=range(0, 12),
                   help="0=none, 1-10=wave groups as in VSCapture, 11=all (default 0)")
    p.add_argument("--scale", type=int, choices=(1, 2),
                   help="waves: 1=raw scaled values, 2=calibrated units (default 1)")
    p.add_argument("--devid", default="", help="device ID for JSON/MQTT")
    p.add_argument("--url", help="JSON POST url (http://) or MQTT websocket url (ws:// or wss://)")
    p.add_argument("--topic", help="MQTT topic")
    p.add_argument("--user", help="MQTT username")
    p.add_argument("--passw", help="MQTT password")
    p.add_argument("--raw-log", action="store_true", help="append raw packets to MPrawoutput.txt")
    a = p.parse_args()

    if a.ip is None:
        a.ip = ask("Monitor IP address: ")
    if a.interval is None:
        print("Numeric interval: 1=1s, 2=12s avg, 3=1min avg, 4=5min avg, 5=single poll")
        a.interval = int(ask("Choose (1-5) [2]: ", "2"))
    if a.export is None:
        print("Export: 1=CSV, 2=CSV + JSON to URL, 3=MQTT")
        a.export = int(ask("Choose (1-3) [1]: ", "1"))
    if a.export in (2, 3):
        a.devid = a.devid or ask("Device ID/Name: ", "")
        a.url = a.url or ask("URL: ")
    if a.export == 3:
        a.topic = a.topic or ask("MQTT topic: ")
        a.user = a.user if a.user is not None else ask("MQTT username: ", "")
        a.passw = a.passw if a.passw is not None else ask("MQTT password: ", "")
    if a.waveset is None:
        print("Waves: 0=none, 1=ECG I/II/III, 2=ECG II/ABP/ART/PLETH/CVP/RESP, 3=AVR/AVL/AVF,")
        print("       4=V1-V3, 5=V4-V6, 6=EEG1-4, 7=ABP/ART, 8=ECG/PLETH/ABP/ART/CVP/CO2,")
        print("       9=ECG II/ART/ICP/ICP2/CVP/TEMP, 10=VueLink 1-4, 11=all")
        a.waveset = int(ask("Choose (0-11) [0]: ", "0"))
    if a.waveset and a.scale is None:
        a.scale = int(ask("Waves: 1=scaled values, 2=calibrated values [1]: ", "1"))
    a.scale = a.scale or 1
    return a


def main():
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # stop cleanly when terminated too
    args = parse_args()
    print(f"Connecting to {args.ip}:{PORT} ... writing to {os.getcwd()}")
    monitor = Monitor(args)
    try:
        monitor.run()
    except KeyboardInterrupt:
        pass
    except socket.timeout:
        print("No response from the monitor. Check the IP, cable, and that the Mac is on the same subnet.",
              file=sys.stderr)
    finally:
        monitor.close()
        print("Stopped.")


if __name__ == "__main__":
    main()
