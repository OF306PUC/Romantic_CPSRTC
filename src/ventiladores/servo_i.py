"""
Fuente de datos del ventilador Maquet Servo-i (1 Hz).

Dos implementaciones con la misma interfaz -- `leer()` devuelve un dict
con `t_boot` (segundos desde el arranque del equipo, ver `reloj.py`) y
las 10 variables, `close()` libera el recurso:

  * `ServoISimulador`  -- señales sintéticas, funciona sin hardware.
  * `ServoISerial`     -- equipo real por RS-232, protocolo CIE en modo
                          BASIC (polling HO / DB / RB, ver manual.pdf).

Para que cambiar simulador <-> equipo real sea un solo flag, pedir la
fuente por la fábrica y no importar las clases directamente:

    from servo_i import crear_fuente

    fuente = crear_fuente(simular=True)                    # sintético
    fuente = crear_fuente(simular=False, puerto="COM3")    # equipo real

No escribe nada a disco: `leer()` entrega el dato y el que llama decide
qué hacer con él. Para publicarlo por MQTT, `--mqtt` en la CLI o:

    from mqtt_pub import PublicadorMQTT

    with PublicadorMQTT.desde_config("servo_i") as pub:   # -> data/ventilador
        pub.publicar(fuente.leer())

Sobre el simulador
------------------
No genera 10 señales independientes: eso produciría combinaciones
imposibles (Ppeak < PEEP, un volumen minuto que no calza con el tidal).
Modela el estado del paciente + los parámetros programados
(`EstadoVentilacion`) y de ahí DERIVA las 10 variables con la mecánica
ventilatoria real:

    MV      = VT x FR / 1000
    VTE     = VTI x (1 - fuga)
    Pplat   = PEEP + VT / Compliance
    Ppeak   = Pplat + Resistencia x Flujo inspiratorio
    Pmean   = PEEP + (Ti/Ttot) x ((Ppeak + Pplat)/2 - PEEP)

Además respeta que el Servo-i reporta por respiración, no por segundo:
muestreando a 1 Hz el mismo valor se repite hasta que termina el ciclo
(a 14 rpm, ~4 muestras iguales seguidas).

Uso por línea de comandos:

    python src/ventiladores/servo_i.py --duracion 60
    python src/ventiladores/servo_i.py --duracion 60 --vt 350 --fr 24 --peep 12 --compliance 28
    python src/ventiladores/servo_i.py --duracion 600 --sin-tiempo-real --semilla 42
    python src/ventiladores/servo_i.py --duracion 0 --mqtt    # publica hasta Ctrl-C
    python src/ventiladores/servo_i.py --puerto /dev/ttyUSB0 --mqtt          # equipo real
"""
from __future__ import annotations

import argparse
import logging
import math
import random
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

# `reloj` y `mqtt_pub` viven en src/, un nivel más arriba.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reloj import NOMBRE_RELOJ, fecha_de_boot, t_boot

logger = logging.getLogger("romantic.servo_i")

# Clave de este equipo en config.yaml: de ahí salen el broker y el tópico.
EQUIPO = "servo_i"
RAIZ = Path(__file__).resolve().parents[2]      # .../Romantic
RUTA_CONFIG = RAIZ / "config.yaml"

# Flag por defecto cuando no se pasa --simular/--real: False = equipo real.
USAR_SIMULADOR = False

# Nombres de pipeline, en el orden de `config.yaml` (devices.servo_i).
# Si cambian allá, cambiarlos acá.
VARIABLES = (
    "fr", "vent_vti", "vent_vte", "vent_mvi", "vent_mve",
    "vent_ppeak", "vent_pmean", "vent_pplat", "vent_peep", "vent_fio2",
)

# Variabilidad del simulador. `DERIVA_*` es el drift lento de la mecánica
# pulmonar (minutos); `CV_*` es la dispersión respiración a respiración,
# como coeficiente de variación.
DERIVA_COMPLIANCE = 0.08
DERIVA_PERIODO_S = 180.0
CV_VT = 0.02
CV_FR = 0.03
CV_PRESION = 0.015


@dataclass
class EstadoVentilacion:
    """Parámetros programados en el ventilador + mecánica del paciente.
    Todas las variables que entrega el simulador se derivan de acá.

    Por defecto: adulto de ~70 kg en volumen control, pulmón sano. Para
    un SDRA típico: vt_ml=350, fr_rpm=24, peep_cmh2o=12, fio2_pct=70,
    compliance_ml_cmh2o=28."""

    vt_ml: float = 450.0                  # volumen tidal programado (mL)
    fr_rpm: float = 50                  # frecuencia respiratoria (resp/min)
    peep_cmh2o: float = 5.0               # PEEP (cmH2O)
    fio2_pct: float = 40.0                # FiO2 (%)
    compliance_ml_cmh2o: float = 50.0     # distensibilidad del sistema respiratorio
    resistencia_cmh2o_l_s: float = 10.0   # resistencia de la vía aérea
    ti_ttot: float = 0.33                 # fracción inspiratoria (I:E 1:2)
    fuga_frac: float = 0.03               # fuga del circuito: VTE = VTI x (1 - fuga)


class ServoISimulador:
    """Genera las 10 variables del Servo-i a 1 Hz sin hardware.

    `tiempo_real=True` duerme entre muestras para respetar el periodo;
    con False entrega lo más rápido posible. `semilla` fija el generador
    aleatorio para corridas reproducibles."""

    def __init__(
        self,
        estado: Optional[EstadoVentilacion] = None,
        periodo_s: float = 1.0,
        tiempo_real: bool = True,
        semilla: Optional[int] = None,
    ):
        self.estado = estado or EstadoVentilacion()
        self.periodo_s = periodo_s
        self.tiempo_real = tiempo_real
        self._rng = random.Random(semilla)

        self._t0 = t_boot()
        self._t_proxima = self._t0
        self._t_fin_respiracion = -math.inf   # fuerza calcular la 1a respiración
        self._valores: Dict[str, float] = {}

    def _ruido(self, valor: float, cv: float) -> float:
        return valor * (1.0 + self._rng.gauss(0.0, cv))

    def _nueva_respiracion(self, t_s: float) -> Dict[str, float]:
        """Valores de UN ciclo respiratorio. El Servo-i actualiza sus
        numéricos una vez por respiración, no a 1 Hz."""
        e = self.estado

        # 1. Lo que el paciente recibe/entrega. Se redondea ACÁ, antes de
        #    derivar el resto: así el volumen minuto y las presiones que
        #    se publican cuadran con el VT y la FR que se publican, y el
        #    pipeline no ve inconsistencias de redondeo que podrían
        #    colarse como señal espuria.
        fr = round(max(self._ruido(e.fr_rpm, CV_FR), 1.0), 1)
        vti = round(max(self._ruido(e.vt_ml, CV_VT), 1.0), 0)
        vte = vti * (1.0 - e.fuga_frac) * (1.0 + self._rng.gauss(0.0, CV_VT / 2))
        vte = round(min(vte, vti), 0)        # la espiración nunca supera la inspiración

        # 2. Volumen minuto: derivado, no independiente.
        mvi = round(vti * fr / 1000.0, 2)
        mve = round(vte * fr / 1000.0, 2)

        # 3. Presiones de la vía aérea (ecuación del movimiento). La
        #    compliance deriva lento: reclutamiento/colapso alveolar,
        #    cambios de posición, sedación.
        fase = 2.0 * math.pi * t_s / DERIVA_PERIODO_S
        compliance = e.compliance_ml_cmh2o * (1.0 + DERIVA_COMPLIANCE * math.sin(fase))

        peep = round(self._ruido(e.peep_cmh2o, CV_PRESION / 2), 1)
        pplat = peep + vti / max(compliance, 1e-6)
        ti_s = max((60.0 / fr) * e.ti_ttot, 1e-6)
        flujo_l_s = (vti / 1000.0) / ti_s    # flujo cuadrado en volumen control
        ppeak = pplat + e.resistencia_cmh2o_l_s * flujo_l_s

        ppeak = round(self._ruido(ppeak, CV_PRESION), 1)
        pplat = round(self._ruido(pplat, CV_PRESION), 1)
        pplat = min(max(pplat, peep), ppeak)     # PEEP <= Pplat <= Ppeak tras el ruido

        # Área bajo la curva de presión: inspiración a (Ppeak+Pplat)/2,
        # espiración a PEEP.
        pmean = round(peep + e.ti_ttot * ((ppeak + pplat) / 2.0 - peep), 1)

        # 4. FiO2: es un setting, el sensor solo agrega ruido mínimo.
        fio2 = round(min(max(self._ruido(e.fio2_pct, 0.004), 21.0), 100.0), 0)
        import numpy as np
        return {
            "fr": fr, "vent_vti": vti, "vent_vte": vte, "vent_mvi": mvi, "vent_mve": mve,
            "vent_ppeak": ppeak, "vent_pmean": pmean, "vent_pplat": pplat,
            "vent_peep": peep, "vent_fio2": fio2,
        }

    def leer(self) -> Dict[str, object]:
        """Siguiente muestra: {"t_boot": float, "fr": ..., ...}.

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

        if t_s >= self._t_fin_respiracion:
            self._valores = self._nueva_respiracion(t_s)
            self._t_fin_respiracion = t_s + 60.0 / self._valores["fr"]

        # Se deriva de `t_s` y no de t_boot() directo, para que las marcas
        # avancen un periodo exacto por muestra también con tiempo_real=False.
        return {"t_boot": round(self._t0 + t_s, 3), **self._valores}

    def close(self) -> None:
        pass


# =============================================================================
# Servo-i real: RS-232, modo BASIC del CIE
# -----------------------------------------------------------------------------
# Referencia: "SERVO-i / SERVO-s Computer Interface Emulator, Reference
# Manual" rev 09 (manual.pdf en la raíz del repo). Verificado contra el
# equipo el 2026-11-17.
#
#   * 4.4   9600 baud, 8 bits, paridad par, 1 stop (8E1).
#   * Cada comando y cada respuesta terminan en EOT (0x04).
#   * 5.10  HO      -> "900PCI"   deja el CIE en modo BASIC
#   * 5.7   DB<cc>.. -> "*"       canales de respiración, 2 dígitos c/u
#   * 5.11  RB      -> 4 dígitos por canal, de la última respiración
#                      completa. ER10 si el equipo está en Standby.
#   * 4.6   9999 = valor faltante. Errores "ERnn".
#   * 4.9.1 valor = (crudo - 2048) * 4.883 / escala   [escala en mV/unidad]
#
# El manual exige: no usarlo como alarma remota y verificar los valores
# contra el propio ventilador.
# =============================================================================
EOT = b"\x04"
BAUD_CIE = 9600
FALTANTE_CIE = "9999"
RECONEXION_S = 3.0

# nombre de pipeline: (canal BASIC, escala en mV/unidad, multiplicador)
# Tabla 4.9.1. Los volúmenes vienen en L y se pasan a mL. El modo BASIC no
# tiene volumen minuto inspirado: vent_mvi se calcula como VTi x FR.
CANALES_CIE = {
    "fr":         (8,  50.0,   1.0),     # Resp. rate calc, resp/min
    "vent_vti":   (1,  5000.0, 1000.0),  # Insp. tidal vol., L -> mL
    "vent_vte":   (3,  5000.0, 1000.0),  # Exp. tidal vol., L -> mL
    "vent_mve":   (10, 200.0,  1.0),     # Exp. minute vol., L/min
    "vent_ppeak": (9,  50.0,   1.0),     # Peak pressure, cmH2O
    "vent_pmean": (11, 50.0,   1.0),     # Mean airway pressure, cmH2O
    "vent_pplat": (7,  50.0,   1.0),     # Pause pressure, cmH2O
    "vent_peep":  (29, 100.0,  1.0),     # End exp. pressure, cmH2O
    "vent_fio2":  (4,  50.0,   1.0),     # O2-concentration, %
}


class ErrorCIE(Exception):
    """Respuesta de error del ventilador, o respuesta incompleta."""


def convertir_cie(crudo: str, escala: float, mult: float) -> Optional[float]:
    """Valor crudo de 4 dígitos -> unidad de ingeniería (None si falta)."""
    if crudo == FALTANTE_CIE:
        return None
    return round((int(crudo) - 2048) * 4.883 / escala * mult, 2)


class ServoISerial:
    """Lectura del Maquet Servo-i real por RS-232 (CIE, modo BASIC).

    Polling sincrónico, sin hilo: `leer()` manda RB a cada `periodo_s` y
    devuelve la muestra. Si el equipo no responde (desconectado, apagado,
    en Standby) devuelve None y reintenta abrir y reinicializar, para que
    el pipeline distinga "sin dato" de "dato en cero"."""

    def __init__(self, puerto: str, baud: int = BAUD_CIE,
                 timeout_s: float = 1.0, periodo_s: float = 1.0):
        try:
            import serial
        except ImportError as e:
            raise SystemExit(f"Falta pyserial ({e}). Instalar con: pip install pyserial, "
                             "o usar el simulador (--simular).") from None
        self._serial = serial
        self.puerto = puerto
        self.baud = baud
        self.timeout_s = timeout_s
        self.periodo_s = periodo_s

        self._nombres = list(CANALES_CIE)
        self._ser = None
        self._inicializado = False
        self._t_proxima = t_boot()
        self._n_fallos = 0

    def comando(self, cmd: str) -> str:
        """Manda `cmd` + EOT y devuelve la respuesta sin el EOT."""
        self._ser.reset_input_buffer()
        self._ser.write(cmd.encode("ascii") + EOT)
        resp = self._ser.read_until(EOT)
        if not resp.endswith(EOT):
            raise ErrorCIE(f"Sin respuesta a {cmd!r} (recibido {resp!r}).")
        resp = resp[:-1].decode("ascii", "replace")
        if resp.startswith("ER"):
            raise ErrorCIE(f"{cmd!r} -> {resp}" + (" (¿Standby?)" if resp == "ER10" else ""))
        return resp

    def conectar(self) -> None:
        """Abre el puerto, saluda (HO) y define los canales (DB)."""
        if self._ser is None:
            self._ser = self._serial.Serial(
                self.puerto, self.baud, bytesize=8, parity="E", stopbits=1,
                timeout=self.timeout_s)
            logger.info("Puerto %s abierto (%d 8E1).", self.puerto, self.baud)
        self._ser.write(EOT)                   # descarta basura a medias en el CIE
        self._ser.read_until(EOT)
        logger.info("Servo-i: HO -> %r", self.comando("HO"))
        lista = "".join(f"{CANALES_CIE[n][0]:02d}" for n in self._nombres)
        logger.info("Servo-i: DB%s -> %r", lista, self.comando("DB" + lista))
        time.sleep(0.5)                        # la tabla se activa en <= 500 ms (5.7)
        self._inicializado = True

    def _parsear_rb(self, resp: str) -> Dict[str, Optional[float]]:
        if len(resp) != 4 * len(self._nombres):
            raise ErrorCIE(f"RB con largo inesperado: {resp!r}")
        datos = {}
        for i, nombre in enumerate(self._nombres):
            _, escala, mult = CANALES_CIE[nombre]
            datos[nombre] = convertir_cie(resp[4 * i:4 * i + 4], escala, mult)
        vti, fr = datos["vent_vti"], datos["fr"]
        datos["vent_mvi"] = round(vti * fr / 1000.0, 2) if None not in (vti, fr) else None
        return {n: datos[n] for n in VARIABLES}

    def leer(self) -> Optional[Dict[str, object]]:
        """Siguiente muestra: {"t_boot": ..., <VARIABLES>}, o None si el
        equipo no respondió."""
        espera = self._t_proxima - t_boot()
        if espera > 0:
            time.sleep(espera)
        self._t_proxima = max(self._t_proxima + self.periodo_s, t_boot())

        try:
            if not self._inicializado:
                self.conectar()
                self._t_proxima = t_boot() + self.periodo_s
            resp = self.comando("RB")
            t = round(t_boot(), 3)             # al RECIBIR la respuesta
            valores = self._parsear_rb(resp)
        except (ErrorCIE, self._serial.SerialException, OSError) as e:
            self._n_fallos += 1
            if self._n_fallos == 1 or self._n_fallos % 30 == 0:
                logger.warning("Servo-i sin datos (%s). Reintentando... [%d fallos]", e, self._n_fallos)
            if isinstance(e, ErrorCIE):
                self._inicializado = False     # error de protocolo: re-saludar
            else:
                self.close()                   # error de puerto: reabrir
            self._t_proxima = t_boot() + RECONEXION_S
            return None

        if self._n_fallos:
            logger.info("Servo-i recuperado tras %d fallos.", self._n_fallos)
            self._n_fallos = 0
        return {"t_boot": t, **valores}

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:  # noqa: BLE001
                pass
        self._ser = None
        self._inicializado = False


def crear_fuente(
    simular: Optional[bool] = False,
    puerto: Optional[str] = None,
    baud: int = BAUD_CIE,
    estado: Optional[EstadoVentilacion] = None,
    periodo_s: float = 1.0,
    tiempo_real: bool = True,
    semilla: Optional[int] = None,
):
    """Punto único para elegir la fuente. `simular=None` usa `USAR_SIMULADOR`."""
    if simular is None:
        simular = USAR_SIMULADOR

    if simular:
        logger.info("Fuente Servo-i: SIMULADOR (datos sintéticos).")
        return ServoISimulador(estado, periodo_s, tiempo_real, semilla)

    if not puerto:
        raise ValueError("Para el equipo real hay que indicar el puerto serial (ej. puerto='COM3').")
    logger.info("Fuente Servo-i: EQUIPO REAL en %s (%d baud).", puerto, baud)
    return ServoISerial(puerto, baud, periodo_s=periodo_s)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Generador de señales del ventilador Maquet Servo-i. "
                    "Imprime por pantalla; no guarda nada.",
    )
    fuente = p.add_mutually_exclusive_group()
    fuente.add_argument("--simular", dest="simular", action="store_true", default=None,
                        help="Usar el simulador (defecto: USAR_SIMULADOR).")
    fuente.add_argument("--real", dest="simular", action="store_false",
                        help="Usar el equipo real por RS-232 (protocolo CIE).")
    p.add_argument("--puerto", help="Puerto serial del equipo real (ej. COM3, /dev/ttyUSB0).")
    p.add_argument("--baud", type=int, default=BAUD_CIE, help="Baudrate del equipo real (defecto: 9600).")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="Log de depuración (cada trama enviada/recibida).")
    p.add_argument("--duracion", type=float, default=0,
                   help="Segundos a generar. 0 = hasta Ctrl-C (defecto: 0).")
    p.add_argument("--periodo", type=float, default=1.0,
                   help="Periodo de muestreo en segundos (defecto: 1.0, o sea 1 Hz).")
    p.add_argument("--sin-tiempo-real", dest="tiempo_real", action="store_false",
                   help="Generar lo más rápido posible, sin esperar el reloj.")
    p.add_argument("--semilla", type=int, help="Semilla aleatoria, para corridas reproducibles.")
    p.add_argument("--mqtt", action="store_true",
                   help="Publicar cada muestra al broker MQTT de config.yaml (tópico data/ventilador).")
    p.add_argument("--config", type=Path, default=RUTA_CONFIG,
                   help="Ruta de config.yaml (defecto: la de la raíz del repo).")
    p.add_argument("-q", "--silencioso", action="store_true",
                   help="No imprimir cada muestra (los logs y errores se siguen mostrando).")

    g = p.add_argument_group("paciente / ventilador (solo simulador)")
    g.add_argument("--vt", type=float, help="Volumen tidal, mL (defecto: 450).")
    g.add_argument("--fr", type=float, help="Frecuencia respiratoria, resp/min (defecto: 14).")
    g.add_argument("--peep", type=float, help="PEEP, cmH2O (defecto: 5).")
    g.add_argument("--fio2", type=float, help="FiO2, %% (defecto: 40).")
    g.add_argument("--compliance", type=float, help="Distensibilidad, mL/cmH2O (defecto: 50).")
    g.add_argument("--resistencia", type=float, help="Resistencia, cmH2O/(L/s) (defecto: 10).")
    g.add_argument("--fuga", type=float, help="Fuga del circuito, fracción 0-1 (defecto: 0.03).")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    # Única referencia a hora de pared: queda en el log para poder
    # traducir los t_boot a fecha real después.
    logger.info("Base de tiempo: %s. Arranque del equipo: %s.",
                NOMBRE_RELOJ, fecha_de_boot().isoformat(timespec="seconds"))

    estado = EstadoVentilacion()
    for arg, campo in (("vt", "vt_ml"), ("fr", "fr_rpm"), ("peep", "peep_cmh2o"),
                       ("fio2", "fio2_pct"), ("compliance", "compliance_ml_cmh2o"),
                       ("resistencia", "resistencia_cmh2o_l_s"), ("fuga", "fuga_frac")):
        if getattr(args, arg) is not None:
            setattr(estado, campo, getattr(args, arg))

    try:
        fuente = crear_fuente(args.simular, args.puerto, args.baud,
                              estado, args.periodo, args.tiempo_real, args.semilla)
    except (NotImplementedError, ValueError) as e:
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
        print(f"{'t_boot':>14}" + "".join(f"{c:>12}" for c in VARIABLES))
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
                print(f"{m['t_boot']:>14.3f}" + "".join(f"{str(m[c]):>12}" for c in VARIABLES))
    except KeyboardInterrupt:
        print("\nInterrumpido.", file=sys.stderr)
    finally:
        fuente.close()
        if pub is not None:
            pub.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
