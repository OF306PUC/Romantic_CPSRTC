"""
Gestor de equipos: el único proceso de adquisición. Espera la selección
de equipos de la pantalla en `comando/seleccion_equipos`, encuentra cada
equipo elegido (en qué puerto serie está y a qué baud, o su IP) y lanza
un hilo por rol que lee la fuente del driver (`eeg/bis.py`,
`ventiladores/servo_i.py`, `monitores/intellivue.py`) y publica cada
muestra en el tópico del equipo (`data/eeg`, `data/ventilador`,
`data/monitor`, de config.yaml).

    python src/gestor/gestor.py --simular                  # simuladores, sin hardware
    python src/gestor/gestor.py                            # busca en los adaptadores USB-serie
    python src/gestor/gestor.py --puertos /dev/ttyUSB0 /dev/ttyUSB1 --ip-monitor 192.168.1.50

Selección (la publica la pantalla, retenida):

    mosquitto_pub -r -t comando/seleccion_equipos \\
        -m '{"eeg": "bis_vista", "ventilador": "servo_i", "monitor": "intellivue"}'

Cada segundo publica en `estatus/equipos` un JSON con el estado de cada
equipo seleccionado: `1` si está entregando datos (última muestra hace
menos de `ESTATUS_S` segundos) o `0` si no.

    {"bis_vista": 1, "servo_i": 0, "intellivue": 1}

Va sin retain: si el gestor se cae, deja de llegar, en vez de quedar un
estado viejo en el broker.

La configuración de cada rol se publica, retenida, en `equipos/configuracion`
(lo lee la pantalla para mostrar "Conectado"):

    {"eeg":        {"equipo": "bis_vista", "puerto": "/dev/ttyUSB1", "baud": 57600, "simulado": false},
     "ventilador": {"equipo": "servo_i", "puerto": null, "baud": null, "simulado": false},
     "monitor":    {"equipo": "intellivue", "ip": "192.168.1.50", "simulado": false}}

Cada selección NUEVA solo toca los roles que cambiaron de equipo: esos
hilos se detienen (cierran su puerto) y se lanzan los nuevos; los demás
siguen adquiriendo. La selección retenida llega de nuevo al reconectarse
al broker, y si es igual a la vigente no pasa nada.

Fallas: todo se resuelve dentro del hilo del rol, sin pasar por MQTT. Si
la fuente no se puede crear (puerto ocupado, monitor que no asocia) o
deja de entregar datos por `--sin-datos` segundos, el hilo la cierra,
marca el rol como desconectado en `equipos/configuracion` (y su estado
en `estatus/equipos` pasa a 0) y, tras `REINTENTO_S`, vuelve a buscar el
equipo y a crear la fuente. Volver a buscar cubre el
caso de un adaptador USB que reaparece con otro nombre (ttyUSB0 ->
ttyUSB1).

Cómo reconoce cada equipo serie: abre cada puerto candidato con cada
baud del equipo y espera un frame válido de SU protocolo (`EQUIPOS`). El
primer (puerto, baud) que responde queda asignado. Los puertos que ya
tiene otro rol no se prueban, y las búsquedas de los distintos hilos van
de a una.

  * BIS: le manda SEND_REVISION_INFO y espera cualquier paquete con
    checksum válido (el ACK cuenta). El BIS no transmite hasta que se le
    pide, así que la sonda ESCRIBE en cada puerto que prueba.
  * Servo-i: igual que el BIS, pero el "paquete valido" es que el
    handshake del protocolo CIE (HO) responda sin error (ver
    `ventiladores/servo_i.py`). A diferencia del BIS, no hace falta
    seguir leyendo despues: un HO exitoso ya confirma el equipo.
  * IntelliVue: va por LAN, no se sondea con puerto serie. Por defecto
    se detecta sola escuchando el "Connect Indication" que el propio
    monitor manda al conseguir IP (ver `monitores/descubrimiento_intellivue.py`);
    `--ip-monitor` la fija a mano (pruebas, o si el autodescubrimiento falla).

Por defecto los candidatos son los puertos de adaptadores USB
(`serial.tools.list_ports`, los que tienen VID).
"""
from __future__ import annotations

import argparse
import json
import logging
import queue
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

# `reloj`, `mqtt_pub` y los drivers (eeg/, monitores/, ventiladores/)
# viven en src/; `bis_protocol` en src/eeg/.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eeg"))
from eeg import bis  # noqa: E402
from monitores import descubrimiento_intellivue, intellivue  # noqa: E402
from mqtt_pub import RUTA_CONFIG, PublicadorMQTT, cargar_config, datos_broker  # noqa: E402
from reloj import NOMBRE_RELOJ, fecha_de_boot, t_boot  # noqa: E402
from ventiladores import servo_i  # noqa: E402

import paho.mqtt.client as mqtt  # noqa: E402  (mqtt_pub ya avisa si falta)

logger = logging.getLogger("romantic.gestor")

TOPICO_SELECCION = "comando/seleccion_equipos"
TOPICO_CONFIG = "equipos/configuracion"
TOPICO_ESTATUS = "estatus/equipos"
TIMEOUT_SONDA_S = 3.0  # espera de un frame válido por (puerto, baud)
SIN_DATOS_S = 30.0     # sin muestras por este tiempo = equipo caído, se reconecta
REINTENTO_S = 10.0     # espera entre un intento fallido y el siguiente
ESTATUS_S = 3.0        # última muestra más vieja que esto = estatus 0
PERIODO_ESTATUS_S = 1.0

Entrada = Dict[str, Any]  # estado de un rol en equipos/configuracion


def sondear_bis(puerto: str, baud: int, timeout_s: float) -> bool:
    """True si en `puerto` a `baud` llega algún paquete BIS con checksum
    válido dentro de `timeout_s`."""
    import serial
    import bis_protocol as proto

    parser = proto.PacketStreamParser()
    try:
        with serial.Serial(port=puerto, baudrate=baud, bytesize=serial.EIGHTBITS,
                           parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE, timeout=0.2) as ser:
            ser.reset_input_buffer()
            ser.write(proto.frame_command(proto.SEND_REVISION_INFO, 0, b"", 0))
            limite = t_boot() + timeout_s
            while t_boot() < limite:
                if parser.feed(ser.read(256)):
                    return True
    except (serial.SerialException, OSError) as e:
        logger.info("No se pudo abrir %s @ %d: %s", puerto, baud, e)
    return False


def sondear_servo_i(puerto: str, baud: int, timeout_s: float) -> bool:
    """True si en `puerto` a `baud` el Servo-i responde al protocolo CIE
    (handshake HO, ver `ventiladores/servo_i.py`). Reutiliza
    `ServoISerial.conectar()` en vez de reimplementar el protocolo: si el
    handshake (HO + DB) completa sin error, el equipo esta ahi."""
    import serial

    fuente = servo_i.ServoISerial(puerto, baud, timeout_s=timeout_s)
    try:
        fuente.conectar()
        return True
    except (servo_i.ErrorCIE, serial.SerialException, OSError) as e:
        logger.info("No se pudo abrir %s @ %d: %s", puerto, baud, e)
        return False
    finally:
        fuente.close()


def _crear_bis(e: Entrada, opciones: Dict[str, Any]):
    return bis.crear_fuente(e["simulado"], puerto=e.get("puerto"), baud=e.get("baud") or bis.BAUD_BIS,
                            monitor="vista" if e["equipo"] == "bis_vista" else "advance",
                            escenario=opciones.get("escenario", "original"))


def _crear_servo_i(e: Entrada, opciones: Dict[str, Any]):
    return servo_i.crear_fuente(e["simulado"], puerto=e.get("puerto"), baud=e.get("baud") or 9600)


def _crear_intellivue(e: Entrada, opciones: Dict[str, Any]):
    return intellivue.crear_fuente(e["simulado"], ip=e.get("ip"),
                                   puerto=e.get("puerto") or intellivue.PUERTO_LAN)


# Equipos conocidos, por el nombre que usa la selección (claves de
# `devices` en config.yaml). `bauds`: los que se prueban, en orden.
# `crear`: la fuente del driver a partir de la entrada del rol.
EQUIPOS: Dict[str, Dict[str, Any]] = {
    "bis_vista": {"tipo": "serial", "bauds": [57600], "sonda": sondear_bis, "crear": _crear_bis},   # 57600 de fábrica (spec 070-0017)
    "bis_advance": {"tipo": "serial", "bauds": [57600], "sonda": sondear_bis, "crear": _crear_bis}, # mismo protocolo/driver que bis_vista
    "servo_i": {"tipo": "serial", "bauds": [9600], "sonda": sondear_servo_i, "crear": _crear_servo_i},  # CIE modo BASIC, ver servo_i.py
    "intellivue": {"tipo": "lan", "crear": _crear_intellivue},
}

# Lo que entrega --simular para cada equipo: misma forma que la
# detección real.
SIMULACION: Dict[str, Dict[str, Any]] = {
    "bis_vista": {"puerto": "/dev/ttyUSB0", "baud": 57600},
    "bis_advance": {"puerto": "/dev/ttyUSB3", "baud": 57600},
    "servo_i": {"puerto": "/dev/ttyUSB1", "baud": 9600},
    "intellivue": {"ip": "192.168.1.50"},
}


def leer_seleccion(payload: bytes) -> Optional[Dict[str, str]]:
    """{rol: equipo} desde el mensaje de la pantalla, o None si no se
    entiende. Acepta también `{eeg: bis, ...}` sin comillas, que es lo que
    llega si el JSON se manda entre comillas dobles desde el shell."""
    texto = payload.decode("utf-8", errors="replace").strip()
    try:
        datos = json.loads(texto)
    except ValueError:
        pares = re.findall(r"([\w-]+)\s*:\s*([\w-]+)", texto)
        if not (texto.startswith("{") and pares):
            return None
        logger.warning("La selección no es JSON válido (¿comillas del shell?): %s", texto)
        datos = dict(pares)
    if not isinstance(datos, dict):
        return None
    return {str(rol): str(equipo) for rol, equipo in datos.items()}


def puertos_usb() -> List[str]:
    """Puertos serie de adaptadores USB conectados."""
    from serial.tools import list_ports

    puertos = []
    for p in sorted(list_ports.comports(), key=lambda p: p.device):
        if p.vid is not None:
            logger.info("Puerto %s: %s [%s]", p.device, p.description, p.hwid)
            puertos.append(p.device)
    return puertos


def detectar_serie(equipo: str, puertos: List[str], timeout_s: float = TIMEOUT_SONDA_S) -> Dict[str, Any]:
    """Primer (puerto, baud) de `puertos` donde responde la sonda de `equipo`."""
    datos = EQUIPOS[equipo]
    sonda = datos["sonda"]
    if sonda is None:
        logger.warning("%s: sin sonda, no se puede identificar su puerto.", equipo)
        return {"puerto": None, "baud": None}
    for puerto in puertos:
        for baud in datos["bauds"]:
            logger.info("Probando %s en %s @ %d...", equipo, puerto, baud)
            if sonda(puerto, baud, timeout_s):
                logger.info("%s: encontrado en %s @ %d.", equipo, puerto, baud)
                return {"puerto": puerto, "baud": baud}
    logger.warning("%s: no respondió en %s.", equipo, ", ".join(puertos) or "ningún puerto")
    return {"puerto": None, "baud": None}


def conectado(entrada: Entrada) -> bool:
    """Misma regla que la pantalla."""
    return not entrada.get("error") and bool(entrada.get("puerto") or entrada.get("ip"))


class Adquisicion(threading.Thread):
    """Hilo de un rol: busca el equipo, crea su fuente y publica cada
    muestra hasta que se le pide parar. Si la fuente falla o se queda
    sin datos, la cierra y vuelve a empezar."""

    def __init__(self, gestor: "Gestor", rol: str, equipo: str):
        super().__init__(name=f"adq-{rol}", daemon=True)
        self.gestor = gestor
        self.rol = rol
        self.equipo = equipo
        self.parar = threading.Event()
        self.ultima_muestra: Optional[float] = None  # t_boot de la última muestra publicada
        self._topico = gestor.topicos[equipo]

    @property
    def ok(self) -> bool:
        return self.ultima_muestra is not None and t_boot() - self.ultima_muestra <= ESTATUS_S

    def run(self) -> None:
        g = self.gestor
        while not self.parar.is_set():
            entrada: Entrada = {"equipo": self.equipo, "simulado": g.simular}
            try:
                entrada = g.buscar(self.rol, self.equipo)
                g.actualizar(self.rol, entrada)
                if not conectado(entrada):
                    self.parar.wait(REINTENTO_S)
                    continue
                fuente = EQUIPOS[self.equipo]["crear"](entrada, g.opciones)
            except Exception as e:  # noqa: BLE001  (NotImplementedError, ConnectionError, SerialException, ...)
                self._falla(entrada, f"No se pudo iniciar: {e}")
                continue
            logger.info("%s (%s): adquiriendo -> %s.", self.rol, self.equipo, self._topico)
            try:
                motivo = self._adquirir(fuente)
            finally:
                fuente.close()
            if motivo:
                self._falla(entrada, motivo)
        g.actualizar(self.rol, None)
        logger.info("%s (%s): detenido.", self.rol, self.equipo)

    def _adquirir(self, fuente) -> Optional[str]:
        """Lee y publica hasta `parar` (devuelve None) o hasta que pasen
        `sin_datos_s` sin muestras (devuelve el motivo)."""
        ultima = t_boot()
        while not self.parar.is_set():
            try:
                m = fuente.leer()
            except Exception as e:  # noqa: BLE001
                return f"Error leyendo: {e}"
            if m is None:  # solo los equipos reales: timeout sin datos
                if t_boot() - ultima > self.gestor.sin_datos_s:
                    return f"Sin datos hace {self.gestor.sin_datos_s:.0f} s"
                continue
            ultima = self.ultima_muestra = t_boot()
            self.gestor.datos.publicar(m, topico=self._topico)
        return None

    def _falla(self, entrada: Entrada, motivo: str) -> None:
        logger.warning("%s (%s): %s. Reintentando en %.0f s.", self.rol, self.equipo, motivo, REINTENTO_S)
        sin_conexion = {k: None for k in ("puerto", "ip") if k in entrada}
        self.gestor.actualizar(self.rol, {**entrada, **sin_conexion, "error": motivo})
        self.parar.wait(REINTENTO_S)


class Gestor:
    """Suscrito a la selección; mantiene un hilo `Adquisicion` por rol."""

    def __init__(self, simular: bool, puertos: Optional[List[str]], ip_monitor: Optional[str],
                 timeout_s: float, ruta_config: Path = RUTA_CONFIG, sin_datos_s: float = SIN_DATOS_S,
                 escenario: str = "original",
                 timeout_lan_s: float = descubrimiento_intellivue.TIMEOUT_DEFECTO_S,
                 ruta_leases: Path = descubrimiento_intellivue.RUTA_LEASES):
        self.simular = simular
        self.puertos = puertos
        self.ip_monitor = ip_monitor
        self.ruta_leases = ruta_leases
        self.timeout_s = timeout_s
        self.timeout_lan_s = timeout_lan_s
        self.sin_datos_s = sin_datos_s
        self.opciones = {"escenario": escenario}
        self._hilos: Dict[str, Adquisicion] = {}
        self._config: Dict[str, Entrada] = {}
        self._lock_config = threading.Lock()
        self._lock_busqueda = threading.Lock()  # las sondas, de a una
        self._mensajes: "queue.Queue[mqtt.MQTTMessage]" = queue.Queue()

        cfg = cargar_config(ruta_config)
        devices = cfg.get("devices") or {}
        self.topicos = {e: d["topic"] for e, d in devices.items() if e in EQUIPOS}

        broker = datos_broker(cfg)
        self._broker = (broker["host"], broker["port"])
        self._cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="romantic-gestor")
        if broker["username"]:
            self._cliente.username_pw_set(broker["username"], broker["password"])
        self._cliente.on_connect = self._on_connect
        self._cliente.on_message = lambda c, u, msg: self._mensajes.put(msg)
        self._cliente.reconnect_delay_set(min_delay=1, max_delay=30)
        # Telemetría de todos los equipos por una sola conexión; el tópico
        # va en cada publicar().
        self.datos = PublicadorMQTT(topico="data", **broker, client_id="romantic-gestor-datos")

    def _on_connect(self, cliente, userdata, flags, reason_code, properties=None):
        if reason_code == 0:
            # En cada (re)conexión: la suscripción no sobrevive a un reinicio del broker.
            cliente.subscribe(TOPICO_SELECCION, qos=1)
            logger.info("Conectado a %s:%d. Esperando selección en %s...", *self._broker, TOPICO_SELECCION)
        else:
            logger.warning("El broker rechazó la conexión: %s", reason_code)

    # -- llamado desde los hilos de adquisición --------------------------
    def buscar(self, rol: str, equipo: str) -> Entrada:
        """Entrada del rol: dónde está `equipo` ahora."""
        entrada: Entrada = {"equipo": equipo, "simulado": self.simular}
        if self.simular:
            return {**entrada, **SIMULACION[equipo]}
        if EQUIPOS[equipo]["tipo"] == "lan":
            # Sin _lock_busqueda: no comparte puerto con las sondas serie,
            # y la escucha del Connect Indication puede durar hasta
            # `timeout_lan_s` (75 s) -- si compartiera el lock, bloquearía
            # la búsqueda del BIS y del Servo-i mientras tanto.
            return {**entrada, **self._buscar_lan()}
        with self._lock_busqueda:
            with self._lock_config:
                ocupados = {c.get("puerto") for r, c in self._config.items() if r != rol}
            candidatos = [p for p in (self.puertos or puertos_usb()) if p not in ocupados]
            return {**entrada, **detectar_serie(equipo, candidatos, self.timeout_s)}

    def _buscar_lan(self) -> Dict[str, Any]:
        """IP y puerto del Data Export del IntelliVue. Si se fijó
        `--ip-monitor` se usa esa (pruebas, o si el autodescubrimiento no
        funciona); si no, se escucha el Connect Indication que el propio
        monitor manda solo (ver `descubrimiento_intellivue.py`), para no
        tener que ingresar la IP a mano cada vez que cambia el monitor
        conectado al cable."""
        if self.ip_monitor:
            return {"ip": self.ip_monitor, "puerto": intellivue.PUERTO_LAN}
        # Primero el lease DHCP de eth0 (instantáneo; el monitor no siempre
        # manda el Connect Indication, y con la red bridge de Docker el
        # broadcast ni siquiera llega). Si no hay lease, se escucha.
        ip = descubrimiento_intellivue.ip_desde_leases(self.ruta_leases)
        if ip:
            return {"ip": ip, "puerto": intellivue.PUERTO_LAN}
        resultado = descubrimiento_intellivue.descubrir_monitor(timeout_s=self.timeout_lan_s)
        if resultado is None:
            return {"ip": None, "puerto": None}
        ip, puerto = resultado
        return {"ip": ip, "puerto": puerto}

    def actualizar(self, rol: str, entrada: Optional[Entrada]) -> None:
        """Cambia la entrada del rol (None = quitarlo) y publica el estado."""
        with self._lock_config:
            if entrada is None:
                self._config.pop(rol, None)
            else:
                self._config[rol] = entrada
            config = json.dumps(self._config)
            info = self._cliente.publish(TOPICO_CONFIG, config, qos=1, retain=True)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            logger.error("No se pudo publicar en %s (rc=%s).", TOPICO_CONFIG, info.rc)

    # -- loop principal --------------------------------------------------
    def _procesar_seleccion(self, payload: bytes) -> None:
        seleccion = leer_seleccion(payload)
        if seleccion is None:
            logger.warning("Selección inválida, se ignora: %r", payload[:200])
            return
        for equipo in sorted({e for e in seleccion.values() if e not in EQUIPOS}):
            logger.warning("Equipo desconocido en la selección: %r.", equipo)

        # Detener los roles que cambiaron de equipo o ya no están.
        for rol, hilo in list(self._hilos.items()):
            if seleccion.get(rol) != hilo.equipo:
                logger.info("Deteniendo %s (%s).", rol, hilo.equipo)
                hilo.parar.set()
                hilo.join()
                del self._hilos[rol]
        with self._lock_config:
            sobrantes = [r for r in self._config if r not in seleccion and r not in self._hilos]
        for rol in sobrantes:
            self.actualizar(rol, None)
        for rol, equipo in seleccion.items():
            if rol in self._hilos:
                continue
            if equipo not in EQUIPOS:
                self.actualizar(rol, {"equipo": equipo, "simulado": self.simular, "error": "equipo desconocido"})
                continue
            logger.info("Iniciando %s (%s).", rol, equipo)
            self._hilos[rol] = Adquisicion(self, rol, equipo)
            self._hilos[rol].start()

    def _publicar_estatus(self) -> None:
        """Cada `PERIODO_ESTATUS_S`: {equipo: 1/0} de los equipos con hilo."""
        t_proximo = t_boot()
        while True:
            estatus = {h.equipo: int(h.ok) for h in list(self._hilos.values())}
            self._cliente.publish(TOPICO_ESTATUS, json.dumps(estatus), qos=0)
            t_proximo += PERIODO_ESTATUS_S
            time.sleep(max(0.0, t_proximo - t_boot()))

    def correr(self) -> None:
        self.datos.conectar()
        threading.Thread(target=self._publicar_estatus, name="estatus", daemon=True).start()
        self._cliente.connect_async(*self._broker, keepalive=60)
        self._cliente.loop_start()
        try:
            while True:
                self._procesar_seleccion(self._mensajes.get().payload)
        finally:
            for hilo in self._hilos.values():
                hilo.parar.set()
            for hilo in self._hilos.values():
                hilo.join(timeout=10.0)
            self._cliente.loop_stop()
            self._cliente.disconnect()
            self.datos.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Espera la selección de equipos, los encuentra y publica sus datos por MQTT.")
    p.add_argument("--simular", action="store_true",
                   help="No buscar puertos: usar los simuladores de cada equipo.")
    p.add_argument("--puertos", nargs="+", metavar="PUERTO",
                   help="Puertos a probar (defecto: los adaptadores USB-serie conectados).")
    p.add_argument("--ip-monitor", help="IP del IntelliVue (menú Network Status del monitor). "
                                        "Opcional: por defecto se detecta sola escuchando el "
                                        "Connect Indication del monitor; pasar esto la fija a mano "
                                        "(pruebas, o si el autodescubrimiento no funciona).")
    p.add_argument("--timeout-lan", type=float, default=descubrimiento_intellivue.TIMEOUT_DEFECTO_S,
                   help="Segundos esperando el Connect Indication del IntelliVue antes de reintentar "
                        f"(defecto: {descubrimiento_intellivue.TIMEOUT_DEFECTO_S:.0f}; no aplica si se usa --ip-monitor).")
    p.add_argument("--leases", type=Path, default=descubrimiento_intellivue.RUTA_LEASES,
                   help="Leases DHCP de eth0 donde buscar la IP del IntelliVue "
                        f"(defecto: {descubrimiento_intellivue.RUTA_LEASES}).")
    p.add_argument("--timeout", type=float, default=TIMEOUT_SONDA_S,
                   help=f"Segundos de espera por puerto y baud (defecto: {TIMEOUT_SONDA_S:.0f}).")
    p.add_argument("--sin-datos", type=float, default=SIN_DATOS_S,
                   help=f"Segundos sin muestras antes de reconectar un equipo (defecto: {SIN_DATOS_S:.0f}).")
    p.add_argument("--escenario", choices=bis.ESCENARIOS_VALIDOS, default="original",
                   help="(Solo --simular) escenario de EEG pre-grabado del BIS (defecto: 'original').")
    p.add_argument("--config", type=Path, default=RUTA_CONFIG, help="Ruta de config.yaml.")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logger.info("Base de tiempo: %s. Arranque del equipo: %s.",
                NOMBRE_RELOJ, fecha_de_boot().isoformat(timespec="seconds"))
    if args.simular:
        logger.info("Modo simulación: no se buscan puertos.")

    try:
        gestor = Gestor(args.simular, args.puertos, args.ip_monitor, args.timeout, args.config,
                        args.sin_datos, args.escenario, timeout_lan_s=args.timeout_lan,
                        ruta_leases=args.leases)
    except (FileNotFoundError, KeyError) as e:
        print(f"Error leyendo {args.config}: {e}", file=sys.stderr)
        return 1
    try:
        gestor.correr()
    except KeyboardInterrupt:
        print("\nInterrumpido.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
