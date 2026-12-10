"""
Fuente de datos del monitor Philips IntelliVue (MX700 / MX450 / MX500), 1 Hz.

Dos implementaciones con la misma interfaz -- `leer()` devuelve un dict
con `t_boot` (segundos desde el arranque del equipo, ver `reloj.py`) y
las 9 variables, `close()` libera el recurso:

  * `IntelliVueSimulador`  -- señales sintéticas, funciona sin hardware.
  * `IntelliVueReal`       -- monitor real por LAN (IntelliVue Data
                              Export sobre UDP 24105), reutilizando el
                              decodificador de `vscapture_lan.py`.

Para que cambiar simulador <-> equipo real sea un solo flag, pedir la
fuente por la fábrica y no importar las clases directamente:

    from intellivue import crear_fuente

    fuente = crear_fuente(simular=True)                    # sintético
    fuente = crear_fuente(simular=False, ip="192.168.1.50")  # monitor real

No escribe nada a disco. Para publicarlo por MQTT, `--mqtt` en la CLI o:

    from mqtt_pub import PublicadorMQTT

    with PublicadorMQTT.desde_config("intellivue") as pub:   # -> data/monitor
        pub.publicar(fuente.leer())

Sobre el simulador
------------------
Como en `servo_i.py`, no genera 9 señales independientes. Modela el
estado hemodinámico del paciente (`EstadoHemodinamico`) y deriva las
variables respetando lo que el monitor realmente hace:

  * `fc` (ECG) y `mon_pulse_rate` (pletismografía) miden EL MISMO latido
    por dos vías distintas. No pueden andar por su cuenta: el simulador
    las mantiene pegadas, con la discrepancia de +-1 lpm que aparece por
    las ventanas de promediado distintas de cada módulo.
  * La presión no invasiva NO es continua: el manguito mide cada varios
    minutos (`nibp_intervalo_s`, 5 min por defecto) y el monitor repite
    el último valor hasta la próxima medición. A 1 Hz eso son ~300
    muestras idénticas seguidas de `pas`, `pad` y `mon_nibp_mean`.
  * La presión media no es un valor aparte: PAM = PAD + (PAS - PAD)/3.
  * `mon_rr` arranca en 14 resp/min, igual que el ventilador simulado:
    en un paciente ventilado el monitor ve la frecuencia que impone el
    Servo-i, no una propia.

Uso por línea de comandos:

    python src/monitores/intellivue.py --duracion 60
    python src/monitores/intellivue.py --duracion 60 --fc 95 --pas 85 --pad 45 --sato2 92
    python src/monitores/intellivue.py --mqtt                       # simulado -> data/monitor
    python src/monitores/intellivue.py --ip 192.168.1.50 --mqtt     # monitor real -> data/monitor
"""
from __future__ import annotations

import argparse
import logging
import math
import queue
import random
import socket
import struct
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

# `reloj` y `mqtt_pub` viven en src/, un nivel más arriba.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reloj import NOMBRE_RELOJ, fecha_de_boot, t_boot

logger = logging.getLogger("romantic.intellivue")

# Clave de este equipo en config.yaml: de ahí salen el broker y el tópico.
EQUIPO = "intellivue"
RAIZ = Path(__file__).resolve().parents[2]      # .../Romantic
RUTA_CONFIG = RAIZ / "config.yaml"

# Flag por defecto. Mientras no exista el driver real queda en True; al
# tener el equipo conectado, cambiarlo acá o pasar `simular=False`.
USAR_SIMULADOR = False

# Nombres de pipeline, en el orden de `config.yaml` (devices.intellivue).
# Si cambian allá, cambiarlos acá.
VARIABLES = (
    "fc", "mon_pulse_rate", "pas", "pad", "mon_nibp_mean",
    "sato2", "mon_perf_index", "mon_rr", "mon_temp",
)

# Variabilidad del simulador. `DERIVA_*` es el drift lento del estado
# hemodinámico (minutos); `CV_*` la dispersión muestra a muestra.
DERIVA_PERIODO_S = 240.0
DERIVA_FC = 0.06
DERIVA_PA = 0.05
CV_FC = 0.015
CV_PA = 0.02
CV_SATO2 = 0.004
CV_RR = 0.03
CV_PERF = 0.08


@dataclass
class EstadoHemodinamico:
    """Estado del paciente del que se derivan las 9 variables.

    Por defecto: adulto estable bajo anestesia general. Para un paciente
    hipotenso y taquicárdico: fc_lpm=110, pas_mmhg=85, pad_mmhg=45."""

    fc_lpm: float = 70.0              # frecuencia cardíaca (latidos/min)
    pas_mmhg: float = 120.0           # presión arterial sistólica
    pad_mmhg: float = 70.0            # presión arterial diastólica
    sato2_pct: float = 98.0           # saturación de oxígeno
    temp_c: float = 36.5              # temperatura
    fr_rpm: float = 14.0              # frec. respiratoria (la impone el ventilador)
    indice_perfusion: float = 2.0     # índice de perfusión de la oximetría
    nibp_intervalo_s: float = 300.0   # cada cuánto mide el manguito (5 min)
    deriva_temp_c_hora: float = -0.4  # hipotermia lenta de pabellón


class IntelliVueSimulador:
    """Genera las 9 variables del IntelliVue a 1 Hz sin hardware.

    `tiempo_real=True` duerme entre muestras para respetar el periodo;
    con False entrega lo más rápido posible. `semilla` fija el generador
    aleatorio para corridas reproducibles."""

    def __init__(
        self,
        estado: Optional[EstadoHemodinamico] = None,
        periodo_s: float = 1.0,
        tiempo_real: bool = True,
        semilla: Optional[int] = None,
    ):
        self.estado = estado or EstadoHemodinamico()
        self.periodo_s = periodo_s
        self.tiempo_real = tiempo_real
        self._rng = random.Random(semilla)

        self._t0 = t_boot()
        self._t_proxima = self._t0
        self._t_prox_nibp = -math.inf     # fuerza medir el manguito al inicio
        self._nibp: Dict[str, float] = {}

    def _ruido(self, valor: float, cv: float) -> float:
        return valor * (1.0 + self._rng.gauss(0.0, cv))

    def _deriva(self, t_s: float, amplitud: float) -> float:
        """Oscilación lenta compartida: el estado hemodinámico se mueve en
        bloque (profundidad anestésica, volemia), no cada variable sola."""
        return 1.0 + amplitud * math.sin(2.0 * math.pi * t_s / DERIVA_PERIODO_S)

    def _nueva_nibp(self, t_s: float) -> Dict[str, float]:
        """Una medición del manguito. Solo corre cada `nibp_intervalo_s`."""
        e = self.estado
        deriva = self._deriva(t_s, DERIVA_PA)
        pas = round(self._ruido(e.pas_mmhg * deriva, CV_PA))
        pad = round(self._ruido(e.pad_mmhg * deriva, CV_PA))
        pad = min(pad, pas - 20)                      # presión de pulso mínima realista
        pam = round(pad + (pas - pad) / 3.0)          # la media es derivada, no independiente
        return {"pas": float(pas), "pad": float(pad), "mon_nibp_mean": float(pam)}

    def _continuas(self, t_s: float) -> Dict[str, float]:
        """Las variables que el monitor sí refresca cada segundo."""
        e = self.estado

        fc = round(self._ruido(e.fc_lpm * self._deriva(t_s, DERIVA_FC), CV_FC))
        # Mismo latido visto por la pletismografía: difiere a lo más en
        # 1 lpm por las ventanas de promediado distintas de cada módulo.
        pulso = fc + self._rng.choice((-1, 0, 0, 0, 1))

        sato2 = round(min(self._ruido(e.sato2_pct, CV_SATO2), 100.0))
        perf = round(max(self._ruido(e.indice_perfusion, CV_PERF), 0.1), 1)
        rr = round(self._ruido(e.fr_rpm, CV_RR))
        temp = round(e.temp_c + e.deriva_temp_c_hora * (t_s / 3600.0)
                     + self._rng.gauss(0.0, 0.02), 1)

        return {"fc": float(fc), "mon_pulse_rate": float(pulso), "sato2": float(sato2),
                "mon_perf_index": perf, "mon_rr": float(rr), "mon_temp": temp}

    def leer(self) -> Dict[str, float]:
        """Siguiente muestra: {"t_boot": float, "fc": ..., ...}.

        `t_boot` son segundos desde el arranque del equipo, no hora de
        pared: no salta cuando NTP sincroniza la Raspberry."""
        if self.tiempo_real:
            espera = self._t_proxima - t_boot()
            if espera > 0:
                time.sleep(espera)
            self._t_proxima += self.periodo_s
            t_s = t_boot() - self._t0
        else:
            t_s = self._t_proxima - self._t0
            self._t_proxima += self.periodo_s

        if t_s >= self._t_prox_nibp:
            self._nibp = self._nueva_nibp(t_s)
            self._t_prox_nibp = t_s + self.estado.nibp_intervalo_s

        # Se deriva de `t_s` y no de t_boot() directo, para que las marcas
        # avancen un periodo exacto por muestra también con tiempo_real=False.
        return {"t_boot": round(self._t0 + t_s, 3), **self._continuas(t_s), **self._nibp}

    def close(self) -> None:
        pass


PUERTO_LAN = 24105          # puerto UDP del Data Export del IntelliVue

# NOM_* del protocolo Data Export -> nombre de pipeline, según
# `config.yaml` (devices.intellivue.variables). Si cambian allá, acá.
MAPA_NOM = {
    "NOM_ECG_CARD_BEAT_RATE":    "fc",
    "NOM_PLETH_PULS_RATE":       "mon_pulse_rate",
    "NOM_PRESS_BLD_NONINV_SYS":  "pas",
    "NOM_PRESS_BLD_NONINV_DIA":  "pad",
    "NOM_PRESS_BLD_NONINV_MEAN": "mon_nibp_mean",
    "NOM_PULS_OXIM_SAT_O2":      "sato2",
    "NOM_PULS_OXIM_PERF_REL":    "mon_perf_index",
    "NOM_RESP_RATE":             "mon_rr",
    "NOM_TEMP":                  "mon_temp",
}


class IntelliVueReal:
    """Lee el monitor real por LAN, hablando el IntelliVue Data Export
    sobre UDP 24105.

    El decodificador del protocolo no se reimplementa: se reutiliza el de
    `vscapture_lan.py` (port del modo LAN de VSCaptureMP). Esta clase
    aporta solo lo que el pipeline necesita encima:

      * hilo lector + hilo de polling, para que `leer()` no bloquee la
        adquisición;
      * se queda únicamente con los 9 numéricos de `MAPA_NOM` y descarta
        el resto de los ~680 que puede mandar el monitor, más las ondas;
      * marca cada muestra con `t_boot` al RECIBIR el paquete, no con el
        reloj del monitor.

    Secuencia del protocolo (ver `vscapture_lan.py` para el detalle):

      1. request de asociación -> respuesta de asociación
      2. llega el MDS Create Event Report, hay que confirmarlo
      3. extended poll request cada `periodo_s`
      4. las poll replies traen los numéricos; una misma medición puede
         venir repartida en varios paquetes enlazados que comparten el
         mismo tiempo relativo, así que se acumulan y se emiten juntos.

    Requisitos en el monitor: hay que habilitar el Data Export y que
    nadie más esté conectado (acepta un solo cliente). La IP sale del
    menú Network Status del propio monitor.
    """

    def __init__(
        self,
        ip: str,
        puerto: int = PUERTO_LAN,
        periodo_s: float = 1.0,
        timeout_s: float = 5.0,
    ):
        # Import diferido: el simulador no necesita estos módulos.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import intellivue_constants as C
        import vscapture_lan as vs

        self._C, self._vs = C, vs
        self.ip = ip
        self.puerto = puerto
        self.periodo_s = periodo_s
        self.timeout_s = timeout_s

        self._dec = vs.Decoder(calibrate_waves=False)
        self._cola: "queue.Queue[Dict[str, float]]" = queue.Queue(maxsize=10)
        self._stop = threading.Event()
        self._pendiente = None          # (rel, t_rx, {campo: valor}) a medio armar
        self._n_descartadas = 0

        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.connect((ip, puerto))
        self._asociar()

        self._hilos = [
            threading.Thread(target=self._loop_lector, daemon=True),
            threading.Thread(target=self._loop_polling, daemon=True),
        ]
        for h in self._hilos:
            h.start()

    # -- protocolo -----------------------------------------------------
    def _recv(self, timeout: float) -> bytes:
        self._sock.settimeout(timeout)
        return self._sock.recv(65535)

    def _asociar(self) -> None:
        logger.info("Asociando con el monitor en %s:%d...", self.ip, self.puerto)
        self._sock.send(self._C.AARQ_MSG_WAVE_EXT_POLL2)
        try:
            resp = self._recv(20)
        except (socket.timeout, ConnectionRefusedError) as e:
            detalle = ("no respondió" if isinstance(e, socket.timeout)
                       else "rechazó la conexión (puerto cerrado)")
            raise ConnectionError(
                f"El monitor en {self.ip}:{self.puerto} {detalle}. Revisar la IP "
                "(menú Network Status del monitor), el cable, que la Raspberry esté "
                "en la misma subred y que el Data Export esté habilitado."
            ) from None
        if resp[0] == 0x0C:
            raise ConnectionError(
                "El monitor rechazó la asociación. ¿Está habilitado el Data Export y "
                "sin otro cliente conectado? Solo acepta uno a la vez."
            )
        if resp[0] != 0x0E:
            logger.warning("Respuesta de asociación inesperada: 0x%02X", resp[0])
        self._manejar(self._recv(20))     # MDS Create Event Report
        logger.info("Asociado. Pidiendo numéricos cada %.1f s.", self.periodo_s)

    def _loop_polling(self) -> None:
        while not self._stop.is_set():
            try:
                self._sock.send(self._C.EXT_POLL_REQUEST_MSG)
            except OSError as e:
                logger.warning("No se pudo pedir el poll (%s).", e)
            self._stop.wait(self.periodo_s)

    def _loop_lector(self) -> None:
        while not self._stop.is_set():
            try:
                pkt = self._recv(1.0)
            except socket.timeout:
                # Una medición repartida en paquetes enlazados puede quedar
                # a medio armar; al no llegar más, se cierra y se emite.
                self._emitir()
                continue
            except (OSError, ConnectionRefusedError) as e:
                # ConnectionRefusedError = ICMP port unreachable: el monitor
                # se apagó o se desconectó de la red.
                logger.warning("Se perdió la conexión con el monitor (%s).", e)
                self._stop.wait(2.0)
                continue
            self._manejar(pkt)

    def _manejar(self, pkt: bytes) -> None:
        vs = self._vs
        if len(pkt) < 6 or pkt[0] != 0xE1:
            return
        tipo = struct.unpack_from(">H", pkt, 4)[0]
        if tipo == vs.RO_INVOKE:
            self._dec.parse_mds_create(pkt)
            self._sock.send(self._C.MDS_CREATE_RESP_MSG)
        elif tipo in (vs.RO_RESULT, vs.RO_LINKED_RESULT):
            res = self._dec.decode_poll(pkt, linked=tipo == vs.RO_LINKED_RESULT)
            if res:
                self._acumular(res[0], res[1])      # res[2] son ondas: no las usamos
        elif tipo == vs.RO_ERROR:
            logger.warning("El monitor devolvió un error de operación remota.")

    def _acumular(self, rel: int, numericos) -> None:
        """Junta los numéricos de una misma medición, que puede venir
        repartida en varios paquetes enlazados con el mismo `rel`."""
        if self._pendiente is not None and self._pendiente[0] != rel:
            self._emitir()
        if self._pendiente is None:
            self._pendiente = (rel, t_boot(), {})

        valores = self._pendiente[2]
        for nombre, texto in numericos:
            campo = MAPA_NOM.get(nombre)
            if campo is not None:
                valores[campo] = None if texto == "-" else float(texto)

    def _emitir(self) -> None:
        if self._pendiente is None:
            return
        _, t_rx, valores = self._pendiente
        self._pendiente = None
        if not valores:
            return

        # Shape estable: lo que el monitor no mandó (sensor desconectado,
        # manguito que aún no mide) va como None, no se omite.
        muestra = {"t_boot": round(t_rx, 3)}
        muestra.update({campo: valores.get(campo) for campo in VARIABLES})

        try:
            self._cola.put_nowait(muestra)
        except queue.Full:
            # Consumidor atrasado: botamos la más vieja. Es telemetría,
            # importa el valor actual.
            try:
                self._cola.get_nowait()
                self._cola.put_nowait(muestra)
            except (queue.Empty, queue.Full):
                pass
            self._n_descartadas += 1
            if self._n_descartadas % 60 == 1:
                logger.warning("Consumidor atrasado: %d muestras descartadas.", self._n_descartadas)

    # -- interfaz ------------------------------------------------------
    def leer(self) -> Optional[Dict[str, float]]:
        """Siguiente muestra del monitor, o None si no llegó nada en
        `timeout_s` (monitor desconectado, Data Export apagado)."""
        try:
            return self._cola.get(timeout=self.timeout_s)
        except queue.Empty:
            logger.warning("Sin datos del monitor hace %.0f s.", self.timeout_s)
            return None

    def close(self) -> None:
        self._stop.set()
        for h in self._hilos:
            h.join(timeout=2.0)
        try:
            self._sock.send(self._C.RLRQ_MSG)     # liberar la asociación
        except OSError:
            pass
        self._sock.close()
        logger.info("Asociación liberada.")


def crear_fuente(
    simular: Optional[bool] = None,
    ip: Optional[str] = None,
    estado: Optional[EstadoHemodinamico] = None,
    periodo_s: float = 1.0,
    tiempo_real: bool = True,
    semilla: Optional[int] = None,
    puerto: int = PUERTO_LAN,
):
    """Punto único para elegir la fuente. `simular=None` usa `USAR_SIMULADOR`."""
    if simular is None:
        simular = USAR_SIMULADOR

    if simular:
        logger.info("Fuente IntelliVue: SIMULADOR (datos sintéticos).")
        return IntelliVueSimulador(estado, periodo_s, tiempo_real, semilla)

    if not ip:
        raise ValueError(
            "Para el equipo real hay que indicar la IP del monitor "
            "(ej. ip='192.168.1.50'); sale del menú Network Status del monitor."
        )
    logger.info("Fuente IntelliVue: MONITOR REAL en %s:%d.", ip, puerto)
    return IntelliVueReal(ip, puerto=puerto, periodo_s=periodo_s)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Generador de señales del monitor Philips IntelliVue. "
                    "Imprime por pantalla; no guarda nada.",
    )
    fuente = p.add_mutually_exclusive_group()
    fuente.add_argument("--simular", dest="simular", action="store_true", default=None,
                        help="Usar el simulador (por defecto).")
    fuente.add_argument("--real", dest="simular", action="store_false",
                        help="Usar el monitor real por LAN (requiere --ip).")
    p.add_argument("--ip", help="IP del monitor (menú Network Status del equipo). "
                               "Si se indica, implica --real.")
    p.add_argument("--puerto", type=int, default=PUERTO_LAN,
                   help=f"Puerto UDP del Data Export (defecto: {PUERTO_LAN}).")
    p.add_argument("--duracion", type=float, default=0,
                   help="Segundos a generar. 0 = hasta Ctrl-C (defecto: 0).")
    p.add_argument("--periodo", type=float, default=1.0,
                   help="Periodo de muestreo en segundos (defecto: 1.0, o sea 1 Hz).")
    p.add_argument("--sin-tiempo-real", dest="tiempo_real", action="store_false",
                   help="Generar lo más rápido posible, sin esperar el reloj.")
    p.add_argument("--semilla", type=int, help="Semilla aleatoria, para corridas reproducibles.")
    p.add_argument("--mqtt", action="store_true",
                   help="Publicar cada muestra al broker MQTT de config.yaml (tópico data/monitor).")
    p.add_argument("--config", type=Path, default=RUTA_CONFIG,
                   help="Ruta de config.yaml (defecto: la de la raíz del repo).")
    p.add_argument("-q", "--silencioso", action="store_true",
                   help="No imprimir cada muestra (los logs y errores se siguen mostrando).")

    g = p.add_argument_group("paciente (solo simulador)")
    g.add_argument("--fc", type=float, help="Frecuencia cardíaca, lpm (defecto: 70).")
    g.add_argument("--pas", type=float, help="Presión sistólica, mmHg (defecto: 120).")
    g.add_argument("--pad", type=float, help="Presión diastólica, mmHg (defecto: 70).")
    g.add_argument("--sato2", type=float, help="Saturación de oxígeno, %% (defecto: 98).")
    g.add_argument("--temp", type=float, help="Temperatura, degC (defecto: 36.5).")
    g.add_argument("--fr", type=float, help="Frecuencia respiratoria, resp/min (defecto: 14).")
    g.add_argument("--perfusion", type=float, help="Índice de perfusión (defecto: 2.0).")
    g.add_argument("--nibp-intervalo", type=float,
                   help="Cada cuántos segundos mide el manguito (defecto: 300).")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    # Única referencia a hora de pared: queda en el log para poder
    # traducir los t_boot a fecha real después.
    logger.info("Base de tiempo: %s. Arranque del equipo: %s.",
                NOMBRE_RELOJ, fecha_de_boot().isoformat(timespec="seconds"))

    # Dar una IP es inequívoco: se quiere el monitor real.
    if args.ip and args.simular is None:
        args.simular = False

    estado = EstadoHemodinamico()
    for arg, campo in (("fc", "fc_lpm"), ("pas", "pas_mmhg"), ("pad", "pad_mmhg"),
                       ("sato2", "sato2_pct"), ("temp", "temp_c"), ("fr", "fr_rpm"),
                       ("perfusion", "indice_perfusion"), ("nibp_intervalo", "nibp_intervalo_s")):
        if getattr(args, arg) is not None:
            setattr(estado, campo, getattr(args, arg))

    try:
        fuente = crear_fuente(args.simular, args.ip, estado, args.periodo,
                              args.tiempo_real, args.semilla, puerto=args.puerto)
    except (ConnectionError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    # Import diferido: el simulador corre sin paho-mqtt instalado.
    pub = None
    if args.mqtt:
        from mqtt_pub import PublicadorMQTT
        try:
            pub = PublicadorMQTT.desde_config(EQUIPO, args.config).conectar()
        except (FileNotFoundError, KeyError) as e:
            print(f"Error leyendo {args.config}: {e}", file=sys.stderr)
            fuente.close()
            return 1

    n = None if args.duracion <= 0 else max(int(args.duracion / args.periodo), 1)
    if not args.silencioso:
        print(f"{'t_boot':>14}" + "".join(f"{c:>16}" for c in VARIABLES))
    try:
        i = 0
        while n is None or i < n:
            m = fuente.leer()
            if m is None:        # solo el monitor real: timeout sin datos
                continue
            i += 1
            if pub is not None:
                pub.publicar(m)
            if not args.silencioso:
                print(f"{m['t_boot']:>14.3f}"
                      + "".join(f"{'-' if m[c] is None else m[c]:>16}" for c in VARIABLES))
    except KeyboardInterrupt:
        print("\nInterrumpido.", file=sys.stderr)
    finally:
        fuente.close()
        if pub is not None:
            pub.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
