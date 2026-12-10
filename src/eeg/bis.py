"""
Fuente de datos del monitor BIS (Vista / Advance), EEG a 128 Hz, 2 canales.

Misma interfaz que `ventiladores/servo_i.py` y `monitores/intellivue.py`:
`leer()` devuelve un dict con `t_boot` (ver `reloj.py`) y las variables del
equipo, `close()` libera el recurso.

  * `BISSimulador` -- reproduce uno de los escenarios de EEG REAL
                       pre-grabados en `sample_data/eeg_escenarios.csv`
                       (ver más abajo). Funciona sin hardware.
  * `BISReal`       -- equipo real por RS-232. Habla el protocolo binario
                        propietario del BIS (`bis_protocol.py`, copia de
                        `eeg_pipeline/`) y publica cada PAQUETE apenas llega.

Misma fábrica que los otros dos equipos:

    from eeg.bis import crear_fuente

    fuente = crear_fuente(simular=True)                          # escenario "original" (defecto)
    fuente = crear_fuente(simular=True, escenario="profundo")    # otro escenario pre-grabado
    fuente = crear_fuente(simular=False, puerto="/dev/ttyUSB0")  # equipo real

Para publicarlo por MQTT, `--mqtt` en la CLI o:

    from mqtt_pub import PublicadorMQTT

    with PublicadorMQTT.desde_config("bis_vista") as pub:   # o "bis_advance" -> data/eeg
        pub.publicar(fuente.leer())


Por qué se publica por PAQUETE (16 muestras) y no muestra a muestra
----------------------------------------------------------------------
El BIS real agrupa sus muestras en paquetes de 16 (confirmado
decodificando una captura real). Publicar muestra a muestra significaría
fabricar un timestamp individual para cada una (el paquete solo trae un
instante de llegada). La solución más
simple y más fiel al equipo: cada mensaje MQTT es un paquete completo,
con un timestamp y sus 16 valores por canal adentro.

Sobre el simulador: EEG real pre-grabado
-------------------------------------------------------------------------
`BISSimulador` reproduce uno de 5 escenarios de 5 min generados a partir
de ~30 min de EEG real, reponderado espectralmente por banda (bandas
EXACTAS de `eeg_pipeline/features_v3.py`: Delta[0-4], Theta[4-7],
Alpha[7-13], Beta[15-30]) y calibrado contra rangos clínicos de SEF95
publicados (despierto, sedación moderada, sedación profunda). Quedan en
`sample_data/eeg_escenarios.csv`, con el detalle completo de la
calibración (ganancias por banda, SEF95 logrado por escenario) y los
timestamps de cada artefacto inyectado en `sample_data/eeg_escenarios_meta.json`.

Escenarios disponibles (`--escenario`, defecto `original`):
  * `original`   -- tramo real sin modificar.
  * `despierto`  -- reponderado -> SEF95 ~28 Hz (objetivo clínico 25-30 Hz).
  * `moderado`   -- reponderado -> SEF95 ~17.5 Hz (objetivo clínico 15-20 Hz).
  * `profundo`   -- reponderado -> SEF95 ~10 Hz (objetivo clínico 8-12 Hz).
  * `artefactos` -- el tramo "original", con los 3 tipos de artefacto
                     EXACTOS de `features_v3.check_artifact_v3`
                     (`peak_diff_gt_50uV`, `flat_run_gt_300ms`,
                     `mean_abs_amp_gt_40uV`) inyectados cíclicamente cada
                     ~30 s. Verificado reimplementando `check_artifact_v3`:
                     dispara el tipo correcto en cada uno de los 10 eventos
                     inyectados y no da falsos positivos en el resto.

Cada escenario dura 300 s a 128 Hz = 38400 muestras, múltiplo exacto de
`MUESTRAS_POR_PAQUETE` (16) -- 2400 paquetes sin resto.


Uso por línea de comandos:

    python src/eeg/bis.py --duracion 5
    python src/eeg/bis.py --duracion 0 --mqtt                           # simulado -> data/eeg
    python src/eeg/bis.py --duracion 30 --escenario profundo --mqtt     # otro escenario pre-grabado
    python src/eeg/bis.py --duracion 0 --escenario artefactos --mqtt    # con los 3 artefactos inyectados
    python src/eeg/bis.py --real --puerto /dev/ttyUSB0 --mqtt           # equipo real -> data/eeg
    python src/eeg/bis.py --real --puerto COM5 --monitor vista --mqtt
"""
from __future__ import annotations

import argparse
import csv
import logging
import queue
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# `reloj` y `mqtt_pub` viven en src/, un nivel más arriba de `eeg/`.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reloj import NOMBRE_RELOJ, fecha_de_boot, t_boot  # noqa: E402

# `bis_protocol` vive en esta misma carpeta (`eeg/`), como módulo
# hermano -- mismo patrón que intellivue.py con sus módulos de protocolo
# en src/monitores/.
sys.path.insert(0, str(Path(__file__).resolve().parent))

logger = logging.getLogger("romantic.bis")

# Claves de este equipo en config.yaml (de ahí salen el broker y el
# tópico: "data/eeg" para ambas). Mismo protocolo/driver, pero son dos
# equipos distintos de verdad para la selección: "bis_vista"/"bis_advance".
EQUIPOS_VALIDOS = ("bis_vista", "bis_advance")
RAIZ = Path(__file__).resolve().parents[2]      # .../Romantic
RUTA_CONFIG = RAIZ / "config.yaml"

# Flag por defecto. Al tener el BIS conectado, pasar simular=False.
USAR_SIMULADOR = False

# Nombres de pipeline, en el orden de config.yaml (devices.bis.variables).
# Cada uno es una LISTA de valores (un paquete completo), no un escalar.
VARIABLES = ("bis_eeg_ch1", "bis_eeg_ch2")

# Frecuencia de muestreo real del BIS (periodo entre muestras dentro de
# un paquete).
FRECUENCIA_HZ = 128.0
PERIODO_S = 1.0 / FRECUENCIA_HZ

# Muestras por paquete, confirmado empíricamente contra una captura real.
MUESTRAS_POR_PAQUETE = 16

# Baudrate de fábrica del BIS (ver bis_protocol.py / especificación 070-0017).
BAUD_BIS = 57600

# Paquetes sin consumir que se dejan en cola antes de botar el más
# viejo. A ~8 paquetes/seg, 80 son ~10 s.
TAMANO_COLA = 80
RECONNECT_WAIT_S = 3.0
READ_CHUNK_SIZE = 4096

# -- escenarios de EEG pre-grabados (datos reales + reponderación espectral) --
# Seleccionable con --escenario en la CLI (defecto: "original").
RUTA_ESCENARIOS = RAIZ / "sample_data" / "eeg_escenarios.csv"
ESCENARIOS_VALIDOS = ("original", "despierto", "moderado", "profundo", "artefactos")


def _cargar_escenario(nombre: str, ruta: Path = RUTA_ESCENARIOS) -> Tuple[List[float], List[float]]:
    """Lee sample_data/eeg_escenarios.csv y devuelve (ch1, ch2) -- listas de
    float en uV, en orden -- con las muestras del escenario `nombre`."""
    if nombre not in ESCENARIOS_VALIDOS:
        raise ValueError(f"escenario desconocido: {nombre!r} (opciones: {', '.join(ESCENARIOS_VALIDOS)})")
    if not ruta.exists():
        raise FileNotFoundError(
            f"No se encontró {ruta}. Generar primero sample_data/eeg_escenarios.csv "
            "(ver sample_data/eeg_escenarios_meta.json)."
        )
    ch1: List[float] = []
    ch2: List[float] = []
    with ruta.open(newline="", encoding="utf-8") as f:
        for fila in csv.DictReader(f):
            if fila["escenario"] != nombre:
                continue
            ch1.append(float(fila["ch1_uv"]))
            ch2.append(float(fila["ch2_uv"]))
    if not ch1:
        raise ValueError(f"El escenario {nombre!r} no tiene filas en {ruta}.")
    return ch1, ch2


class BISSimulador:
    """Reproduce uno de los escenarios de EEG real pre-grabados en
    `sample_data/eeg_escenarios.csv` , agrupado
    en paquetes de `MUESTRAS_POR_PAQUETE`.

    `tiempo_real=True` duerme entre paquetes para respetar el período
    real; con False entrega lo más rápido posible."""

    def __init__(
        self,
        escenario: str = "original",
        periodo_s: float = PERIODO_S,
        muestras_por_paquete: int = MUESTRAS_POR_PAQUETE,
        tiempo_real: bool = True,
    ):
        self.periodo_s = periodo_s
        self.muestras_por_paquete = muestras_por_paquete
        self.periodo_paquete_s = periodo_s * muestras_por_paquete
        self.tiempo_real = tiempo_real

        self._t0 = t_boot()
        self._t_proxima = self._t0

        self.escenario = escenario
        self._escenario_ch1, self._escenario_ch2 = _cargar_escenario(escenario)
        self._escenario_cursor = 0
        logger.info("Fuente BIS (simulador): escenario %r (%d muestras, %.0f s).",
                    escenario, len(self._escenario_ch1), len(self._escenario_ch1) / FRECUENCIA_HZ)

    def leer(self) -> Dict[str, object]:
        """Siguiente paquete: {"t_boot": float, "bis_eeg_ch1": [...], "bis_eeg_ch2": [...]}.

        `t_boot` es el instante de la ÚLTIMA muestra del paquete (mismo
        criterio que `BISReal`: ahí "llega" el paquete)."""
        if self.tiempo_real:
            espera = self._t_proxima - t_boot()
            if espera > 0:
                time.sleep(espera)
            self._t_proxima += self.periodo_paquete_s
            t_s_fin = t_boot() - self._t0
        else:
            t_s_fin = self._t_proxima - self._t0
            self._t_proxima += self.periodo_paquete_s

        ch1, ch2 = self._siguiente_paquete(self.muestras_por_paquete)
        return {"t_boot": round(self._t0 + t_s_fin, 3), "bis_eeg_ch1": ch1, "bis_eeg_ch2": ch2}

    def _siguiente_paquete(self, n: int) -> Tuple[List[float], List[float]]:
        """Siguientes `n` muestras del escenario, en loop."""
        total = len(self._escenario_ch1)
        ch1: List[float] = []
        ch2: List[float] = []
        c = self._escenario_cursor
        for _ in range(n):
            ch1.append(self._escenario_ch1[c])
            ch2.append(self._escenario_ch2[c])
            c = (c + 1) % total
        self._escenario_cursor = c
        return ch1, ch2

    def close(self) -> None:
        pass

class BISReal:
    """Lectura del BIS real por RS-232. Habla el protocolo binario
    propietario del BIS directamente (`bis_protocol.py`, módulo hermano
    en esta misma carpeta), con su propio hilo lector que PUBLICA CADA
    PAQUETE apenas llega -- un timestamp por paquete.

    `monitor`: "advance" (default, ACKea cada paquete de datos -- lo que
    exige el BIS Advance real) o "vista" (no ACKea, según la
    especificación)."""

    def __init__(
        self,
        puerto: str,
        baud: int = BAUD_BIS,
        monitor: str = "advance",
        timeout_s: float = 5.0,
    ):
        if monitor not in ("advance", "vista"):
            raise ValueError(f"monitor desconocido: {monitor!r} (usar 'advance' o 'vista')")

        # Imports diferidos: el simulador no necesita pyserial.
        try:
            import serial
            from serial import SerialException
        except ImportError as e:
            raise SystemExit(
                f"Falta pyserial ({e}). Instalar con: pip install pyserial, "
                "o usar el simulador (sin --real en la CLI)."
            ) from None
        try:
            import bis_protocol as proto  
        except ImportError as e:
            raise SystemExit(f"No se pudo importar bis_protocol.py ({e}).") from None

        self._serial = serial
        self._SerialException = SerialException
        self._proto = proto

        self.puerto = puerto
        self.baud = baud
        self.monitor = monitor
        self.ack_data_packets = (monitor == "advance")
        self.timeout_s = timeout_s

        self._ser = None
        self._stop_event = threading.Event()
        self._parser = proto.PacketStreamParser()
        self._cola: "queue.Queue[Dict[str, object]]" = queue.Queue(maxsize=TAMANO_COLA)
        self._gain_uv_por_adc: Optional[float] = None
        self._l1_seq = 0
        self._l3_seq_por_msgid: Dict[int, int] = {}
        self._n_descartados = 0

        self._thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._thread.start()

    # -- envío de comandos: fire-and-forget---
    def _next_l1_seq(self) -> int:
        seq = self._l1_seq
        self._l1_seq = (self._l1_seq + 1) & 0xFFFF
        return seq

    def _next_l3_seq(self, msg_id: int) -> int:
        seq = self._l3_seq_por_msgid.get(msg_id, 0)
        self._l3_seq_por_msgid[msg_id] = (seq + 1) & 0xFFFF
        return seq

    def _send(self, msg_id: int, payload: bytes = b"") -> None:
        pkt = self._proto.frame_command(msg_id, self._next_l3_seq(msg_id), payload, self._next_l1_seq())
        self._ser.write(pkt)

    def _send_ack(self, l1_seq: int) -> None:
        pkt = self._proto.frame_packet(self._proto.L1_ACK_PACKET, b"", l1_seq)
        self._ser.write(pkt)

    def _send_startup_sequence(self) -> None:
        proto = self._proto
        logger.info("Enviando secuencia de arranque (monitor=%s, 2ch, %d Hz, ack=%s)...",
                    self.monitor, int(FRECUENCIA_HZ), self.ack_data_packets)
        self._send(proto.TURN_ON_ERROR_MSG)
        self._send(proto.SEND_REVISION_INFO)
        self._send(proto.SEND_EXTRA_VARIABLES)
        self._send(proto.SEND_PROCESSED_VARS, bytes([0]))  # 0 = sin espectros
        self._send(proto.SEND_RAW_EEG, struct.pack("<H", int(FRECUENCIA_HZ)))

    def _send_stop_sequence(self) -> None:
        if self._ser is None:
            return
        proto = self._proto
        for msg in (proto.STOP_RAW_EEG, proto.STOP_PROCESSED_VARS, proto.TURN_OFF_ERROR_MSG):
            try:
                self._send(msg)
            except Exception:  # noqa: BLE001
                pass

    # -- hilo lector -----------------------------------------------------
    def _open_serial(self) -> None:
        self._ser = self._serial.Serial(
            port=self.puerto, baudrate=self.baud,
            bytesize=self._serial.EIGHTBITS, parity=self._serial.PARITY_NONE,
            stopbits=self._serial.STOPBITS_ONE, timeout=0.2,
        )

    def _reader_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._ser is None:
                try:
                    self._open_serial()
                    logger.info("Puerto %s abierto (baud=%d).", self.puerto, self.baud)
                    self._send_startup_sequence()
                except self._SerialException as e:
                    logger.warning("No se pudo abrir %s (%s). Reintentando en %.0fs...",
                                    self.puerto, e, RECONNECT_WAIT_S)
                    self._stop_event.wait(RECONNECT_WAIT_S)
                    continue

            try:
                chunk = self._ser.read(READ_CHUNK_SIZE)
            except (self._SerialException, OSError) as e:
                logger.warning("Se perdió la conexión (%s). Reconectando...", e)
                try:
                    self._ser.close()
                except Exception:  # noqa: BLE001
                    pass
                self._ser = None
                self._stop_event.wait(RECONNECT_WAIT_S)
                continue

            if not chunk:
                continue
            for pkt in self._parser.feed(chunk):
                self._handle_packet(pkt)

        self._send_stop_sequence()

    def _handle_packet(self, pkt) -> None:
        proto = self._proto
        if pkt.directive in (proto.L1_ACK_PACKET, proto.L1_NAK_PACKET) or pkt.msg_id is None:
            return  # respuestas a nuestros propios comandos; no hay que actuar

        if self.ack_data_packets and self._ser is not None:
            try:
                self._send_ack(pkt.l1_seq)
            except Exception:  # noqa: BLE001
                pass

        if pkt.msg_id == proto.M_DATA_RAW:
            self._handle_raw_eeg(pkt.data)
        elif pkt.msg_id in proto.PROCESSED_VARS_MSG_IDS:
            gain = proto.parse_gain_uv_per_adc(pkt.data)
            if gain:
                if self._gain_uv_por_adc is None:
                    logger.info("Gain de EEG crudo confirmado: %.5f uV/cuenta ADC.", gain)
                self._gain_uv_por_adc = gain

    def _handle_raw_eeg(self, data: bytes) -> None:
        """Publica el paquete tal como llegó: un timestamp (el instante
        de recepción) y sus muestras de ambos canales adentro."""
        try:
            rec = self._proto.parse_raw_eeg(data)
        except self._proto.ProtocolError:
            return

        gain = self._gain_uv_por_adc
        if gain is None:
            # Aún no sabemos el factor ADC->uV: se descarta el paquete.
            # Pérdida máxima ~1 s al inicio.
            return

        ch1_adc, ch2_adc = rec["channels"][0], rec["channels"][1]
        if not ch1_adc or not ch2_adc:
            return

        paquete = {
            "t_boot": round(t_boot(), 3),
            "bis_eeg_ch1": [v * gain for v in ch1_adc],
            "bis_eeg_ch2": [v * gain for v in ch2_adc],
        }
        try:
            self._cola.put_nowait(paquete)
        except queue.Full:
            try:
                self._cola.get_nowait()
                self._cola.put_nowait(paquete)
            except (queue.Empty, queue.Full):
                pass
            self._n_descartados += 1
            if self._n_descartados % 40 == 1:
                logger.warning("Consumidor atrasado: %d paquetes descartados.", self._n_descartados)

    # -- interfaz ----------------------------------------------------------
    def leer(self) -> Optional[Dict[str, object]]:
        """Siguiente paquete, o None si no llegó nada en `timeout_s`
        (puerto recién abierto, gain aún no confirmado, equipo
        desconectado)."""
        try:
            return self._cola.get(timeout=self.timeout_s)
        except queue.Empty:
            logger.warning("Sin datos del BIS hace %.0f s.", self.timeout_s)
            return None

    def close(self) -> None:
        self._stop_event.set()
        self._thread.join(timeout=5.0)
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:  # noqa: BLE001
                pass


def crear_fuente(
    simular: Optional[bool] = False,
    puerto: Optional[str] = None,
    baud: int = BAUD_BIS,
    monitor: str = "advance",
    periodo_s: float = PERIODO_S,
    muestras_por_paquete: int = MUESTRAS_POR_PAQUETE,
    tiempo_real: bool = True,
    escenario: str = "original",
    timeout_s: float = 5.0,
):
    """Punto único para elegir la fuente. `simular=None` usa `USAR_SIMULADOR`."""
    if simular is None:
        simular = USAR_SIMULADOR

    if simular:
        logger.info("Fuente BIS: SIMULADOR (escenario %r).", escenario)
        return BISSimulador(escenario, periodo_s, muestras_por_paquete, tiempo_real)

    if not puerto:
        raise ValueError("Para el equipo real hay que indicar el puerto serial (ej. puerto='COM3').")
    logger.info("Fuente BIS: EQUIPO REAL en %s (%d baud, monitor=%s).", puerto, baud, monitor)
    return BISReal(puerto, baud, monitor, timeout_s)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Generador/lector de señales del monitor BIS (EEG, 128 Hz, 2 canales), "
                    "publicado por paquete. Imprime por pantalla; no guarda nada.",
    )
    fuente = p.add_mutually_exclusive_group()
    fuente.add_argument("--simular", dest="simular", action="store_true", default=None,
                        help="Usar el simulador (por defecto): escenario de EEG real pre-grabado.")
    fuente.add_argument("--real", dest="simular", action="store_false",
                        help="Usar el equipo real por RS-232.")
    p.add_argument("--puerto", help="Puerto serial del equipo real (ej. COM5, /dev/ttyUSB0).")
    p.add_argument("--baud", type=int, default=BAUD_BIS,
                   help=f"Baudrate del equipo real (defecto: {BAUD_BIS}).")
    p.add_argument("--monitor", choices=("advance", "vista"), default="advance",
                   help="Modelo del BIS real: 'advance' ACKea cada paquete de datos (defecto, "
                        "lo exige el Advance real); 'vista' no ACKea, según la especificación.")
    p.add_argument("--duracion", type=float, default=0,
                   help="Segundos a generar/leer. 0 = hasta Ctrl-C (defecto: 0).")
    p.add_argument("--periodo", type=float, default=PERIODO_S,
                   help=f"(Solo simulador) periodo de muestreo en segundos "
                        f"(defecto: {PERIODO_S:.7f}, o sea {FRECUENCIA_HZ:.0f} Hz). "
                        "No aplica al equipo real: su frecuencia la impone el hardware.")
    p.add_argument("--muestras-por-paquete", type=int, default=MUESTRAS_POR_PAQUETE,
                   help=f"(Solo simulador) muestras por paquete publicado (defecto: {MUESTRAS_POR_PAQUETE}, "
                        "el mismo grano observado en el equipo real).")
    p.add_argument("--sin-tiempo-real", dest="tiempo_real", action="store_false",
                   help="(Solo simulador) generar lo más rápido posible, sin esperar el reloj.")
    p.add_argument("--mqtt", action="store_true",
                   help="Publicar cada paquete al broker MQTT de config.yaml (tópico data/eeg).")
    p.add_argument("--config", type=Path, default=RUTA_CONFIG,
                   help="Ruta de config.yaml (defecto: la de la raíz del repo).")
    p.add_argument("-q", "--silencioso", action="store_true",
                   help="No imprimir cada paquete (los logs y errores se siguen mostrando).")
    p.add_argument("--escenario", choices=ESCENARIOS_VALIDOS, default="original",
                   help="(Solo simulador) escenario de EEG real pre-grabado a reproducir, de "
                        "sample_data/eeg_escenarios.csv -- reponderado y calibrado contra SEF95 "
                        "clínico; 'artefactos' trae los 3 tipos de artefacto de features_v3.py "
                        "inyectados (defecto: 'original').")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logger.info("Base de tiempo: %s. Arranque del equipo: %s.",
                NOMBRE_RELOJ, fecha_de_boot().isoformat(timespec="seconds"))

    # Qué equipo somos de verdad ("bis_vista" o "bis_advance"), según --monitor.
    equipo_efectivo = "bis_vista" if args.monitor == "vista" else "bis_advance"

    try:
        fuente = crear_fuente(args.simular, puerto=args.puerto, baud=args.baud, monitor=args.monitor,
                              periodo_s=args.periodo,
                              muestras_por_paquete=args.muestras_por_paquete,
                              tiempo_real=args.tiempo_real,
                              escenario=args.escenario)
    except (NotImplementedError, ValueError, FileNotFoundError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    pub = None
    if args.mqtt:
        from mqtt_pub import PublicadorMQTT
        try:
            pub = PublicadorMQTT.desde_config(equipo_efectivo, args.config).conectar()
        except (FileNotFoundError, KeyError) as e:
            print(f"Error leyendo {args.config}: {e}", file=sys.stderr)
            fuente.close()
            return 1

    periodo_paquete_s = args.periodo * args.muestras_por_paquete
    n = None if args.duracion <= 0 else max(int(round(args.duracion / periodo_paquete_s)), 1)
    if not args.silencioso:
        print(f"{'t_boot':>14} {'n_muestras':>10} {'ch1 (ultimo uV)':>18} {'ch2 (ultimo uV)':>18}")
    try:
        i = 0
        while n is None or i < n:
            m = fuente.leer()
            if m is None:
                continue
            i += 1
            if pub is not None:
                pub.publicar(m)
            if not args.silencioso:
                ch1, ch2 = m["bis_eeg_ch1"], m["bis_eeg_ch2"]
                print(f"{m['t_boot']:>14.3f} {len(ch1):>10d} {ch1[-1]:>18.3f} {ch2[-1]:>18.3f}")
    except KeyboardInterrupt:
        print("\nInterrumpido.", file=sys.stderr)
    finally:
        fuente.close()
        if pub is not None:
            pub.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
