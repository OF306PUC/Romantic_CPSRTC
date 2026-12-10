"""
Capa de protocolo binario BIS Advance (RS-232), modo 2 canales.

Fuente de los números/estructuras: "BIS Monitor Serial Port Technical
Specification" (Aspect/Covidien/Medtronic, doc 070-0017 rev 1.10),
Sección 5 y Apéndice A/B — solo la parte usada en modo 2 canales.

"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Optional

# ── Capa 1 (física) ───────────────────────────────────────────────────────
START_OF_PACKET = 0xABBA  # en el cable: 0xBA 0xAB (little-endian)
L1_DATA_PACKET = 1
L1_ACK_PACKET = 2
L1_NAK_PACKET = 3
MAX_OPTIONAL_DATA = 0x0800

# ── Capa 2: routing ID ────────────────────────────────────────────────────
ROUTING_EEG = 4

# ── Comandos externo -> monitor (Tabla 5 del manual) ─────────────────────
SEND_RAW_EEG = 111
STOP_RAW_EEG = 112
SEND_PROCESSED_VARS = 115
STOP_PROCESSED_VARS = 116
TURN_ON_ERROR_MSG = 1002
TURN_OFF_ERROR_MSG = 1003
SEND_REVISION_INFO = 1004
SEND_EXTRA_VARIABLES = 1019

# ── Respuestas monitor -> externo (Tabla 6) que nos interesan ────────────
M_DATA_RAW = 50
M_PROCESSED_VARS = 52
M_PROCESSED_VARS_AND_SPECTRA = 53
M_PROCESSED_VARS_WITH_EXTRA_VARS = 1120
M_PROCESSED_VARS_AND_SPECTRA_WITH_EXTRA_VARS = 1121

PROCESSED_VARS_MSG_IDS = (
    M_PROCESSED_VARS, M_PROCESSED_VARS_AND_SPECTRA,
    M_PROCESSED_VARS_WITH_EXTRA_VARS, M_PROCESSED_VARS_AND_SPECTRA_WITH_EXTRA_VARS,
)


# ─────────────────────────────────────────────────────────────────────────
# Framing (Capas 1-3)
# ─────────────────────────────────────────────────────────────────────────

@dataclass
class Packet:
    directive: int
    l1_seq: int
    routing_id: Optional[int] = None
    msg_id: Optional[int] = None
    l3_seq: Optional[int] = None
    data: bytes = b""


class ProtocolError(Exception):
    pass


def checksum(l1_seq: int, opt_len: int, directive: int, opt_data: bytes) -> int:
    return (sum(struct.pack("<HHH", l1_seq, opt_len, directive)) + sum(opt_data)) & 0xFFFF


def frame_packet(directive: int, opt_data: bytes, l1_seq: int) -> bytes:
    opt_len = len(opt_data)
    if opt_len > MAX_OPTIONAL_DATA:
        raise ProtocolError(f"optional data demasiado larga: {opt_len}")
    chk = checksum(l1_seq, opt_len, directive, opt_data)
    return (struct.pack("<HHHH", START_OF_PACKET, l1_seq, opt_len, directive)
            + opt_data + struct.pack("<H", chk))


def frame_command(msg_id: int, l3_seq: int, payload: bytes, l1_seq: int,
                   routing_id: int = ROUTING_EEG) -> bytes:
    """Arma un paquete completo de comando (Capas 1+2+3) listo para
    escribir al puerto serial."""
    layer3 = struct.pack("<IHH", msg_id, l3_seq, len(payload)) + payload
    opt_data = struct.pack("<I", routing_id) + layer3
    return frame_packet(L1_DATA_PACKET, opt_data, l1_seq)


class PacketStreamParser:
    """Parser incremental de Capa 1: recibe bytes a medida que llegan
    (`feed`) y entrega los `Packet` completos que se puedan extraer. No
    bloquea ni hace I/O."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> list[Packet]:
        self._buf.extend(chunk)
        return self._drain()

    def _drain(self) -> list[Packet]:
        out: list[Packet] = []
        buf = self._buf
        sync = bytes((START_OF_PACKET & 0xFF, (START_OF_PACKET >> 8) & 0xFF))
        HEADER_LEN = 8  # sync(2) + l1_seq(2) + opt_len(2) + directive(2)

        while True:
            idx = buf.find(sync)
            if idx == -1:
                if len(buf) > 1:
                    del buf[:-1]
                break
            if idx > 0:
                del buf[:idx]
            if len(buf) < HEADER_LEN:
                break

            l1_seq, opt_len, directive = struct.unpack_from("<HHH", buf, 2)
            if opt_len > MAX_OPTIONAL_DATA:
                del buf[:1]
                continue

            total_len = HEADER_LEN + opt_len + 2
            if len(buf) < total_len:
                break

            opt_data = bytes(buf[HEADER_LEN:HEADER_LEN + opt_len])
            chk_recv = struct.unpack_from("<H", buf, HEADER_LEN + opt_len)[0]
            if chk_recv != checksum(l1_seq, opt_len, directive, opt_data):
                del buf[:1]
                continue

            del buf[:total_len]

            if directive in (L1_ACK_PACKET, L1_NAK_PACKET):
                out.append(Packet(directive=directive, l1_seq=l1_seq))
                continue

            if len(opt_data) < 12:  # routing(4) + msg_id(4) + l3_seq(2) + length(2)
                continue
            routing_id, msg_id, l3_seq, length = struct.unpack("<IIHH", opt_data[:12])
            out.append(Packet(
                directive=directive, l1_seq=l1_seq, routing_id=routing_id,
                msg_id=msg_id, l3_seq=l3_seq, data=opt_data[12:12 + length],
            ))
        return out


# ─────────────────────────────────────────────────────────────────────────
# Parsers de mensajes
# ─────────────────────────────────────────────────────────────────────────

def parse_raw_eeg(data: bytes) -> dict:
    """M_DATA_RAW (50): muestras de 16 bits con signo, intercaladas por
    canal. En cuentas de ADC crudas — la conversión a uV se hace con el
    gain de `parse_gain_uv_per_adc`."""
    if len(data) < 4:
        raise ProtocolError("M_DATA_RAW mas corto que 4 bytes")
    num_ch, rate = struct.unpack("<HH", data[:4])
    if num_ch != 2 or rate not in (128, 256):
        raise ProtocolError(f"header M_DATA_RAW inesperado: {num_ch}ch @ {rate}sps")
    body = data[4:]
    n = len(body) // 2
    flat = struct.unpack(f"<{n}h", body[:n * 2])
    frames = n // num_ch
    channels = [list(flat[c:frames * num_ch:num_ch]) for c in range(num_ch)]
    return {"num_channels": num_ch, "sample_rate": rate, "channels": channels}


# Primeros 24 bytes de cualquier mensaje de variables procesadas (2
# canales): info del DSC (Digital Signal Conditioner). Lo único que se
# usa de aquí es el factor de conversión ADC->uV (gain); el resto del
# mensaje (impedancias, BIS/SQI que calcula el propio monitor, etc.) no
# es necesario para este pipeline.
_DSC_INFO = struct.Struct("<4BHHiiii")  # dsc_id, dsc_id_legal, pic_id, pic_id_legal, numofchan, quick_test, gain_num, gain_div, off_num, off_div


def parse_gain_uv_per_adc(data: bytes) -> Optional[float]:
    """Extrae el factor uV/cuenta ADC desde un mensaje de variables
    procesadas (M_PROCESSED_VARS y variantes). Devuelve None si el
    mensaje es demasiado corto o el gain no viene informado."""
    if len(data) < _DSC_INFO.size:
        return None
    fields = _DSC_INFO.unpack(data[:_DSC_INFO.size])
    gain_num, gain_div = fields[6], fields[7]
    return gain_num / gain_div if gain_div else None
