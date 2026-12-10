"""
Servicio de registro: se suscribe a `registro/#` y guarda cada evento
(predicciones del modelo, ...) en una base SQLite. Es el único
proceso que escribe la base; los demás le publican por MQTT con
`eventos.PublicadorEventos`, desde el host o desde otro contenedor.

    python src/registro/registro.py                 # db y tope de config.yaml
    python src/registro/registro.py --max-mb 10

Tabla `eventos`: id, t_boot, fecha, nivel, origen, dispositivo, tipo,
mensaje. `t_boot` y `fecha` los marca quien publica, con su propio reloj
(ver `eventos.py`); `fecha` es la hora de pared, para leerla a mano.

    sqlite3 -header -column db/registro.db "SELECT fecha, nivel, dispositivo, mensaje FROM eventos"

Tope de tamaño: cuando los datos pasan `max_mb`, se borra el 10 % más
antiguo de los eventos. SQLite no achica el archivo al borrar, pero
reutiliza las páginas libres, así que el archivo se estabiliza cerca del
tope en vez de crecer sin fin.
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Union

# `reloj` y `mqtt_pub` viven en src/, un nivel arriba de este archivo (src/registro/).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mqtt_pub import RUTA_CONFIG, cargar_config, datos_broker  # noqa: E402
from reloj import NOMBRE_RELOJ, fecha_de_boot  # noqa: E402

import paho.mqtt.client as mqtt  # noqa: E402  (mqtt_pub ya avisa si falta)

RAIZ = Path(__file__).resolve().parents[2]
FRACCION_PURGA = 0.10  # parte de los eventos que se borra al pasar el tope

logger = logging.getLogger("romantic.registro")

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS eventos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    t_boot      REAL NOT NULL,
    fecha       TEXT NOT NULL,
    nivel       TEXT NOT NULL,
    origen      TEXT NOT NULL,
    dispositivo TEXT NOT NULL,
    tipo        TEXT NOT NULL,
    mensaje     TEXT NOT NULL
)
"""


class BaseEventos:
    """Base SQLite de eventos con tope de tamaño. Usar desde un solo hilo."""

    def __init__(self, ruta: Union[str, Path], max_mb: float):
        Path(ruta).parent.mkdir(parents=True, exist_ok=True)
        self.max_bytes = int(max_mb * 1024 * 1024)
        self._con = sqlite3.connect(ruta)
        self._con.execute(_ESQUEMA)
        self._con.commit()
        self._boot = fecha_de_boot()

    def guardar(self, e: Dict[str, Any]) -> None:
        t = float(e["t_boot"])
        # Sin `fecha` (publicador viejo o a mano): derivarla del boot de acá.
        fecha = e.get("fecha") or (self._boot + timedelta(seconds=t)).isoformat(timespec="seconds")
        with self._con:  # commit al salir
            self._con.execute(
                "INSERT INTO eventos (t_boot, fecha, nivel, origen, dispositivo, tipo, mensaje)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (t, fecha, e["nivel"], e["origen"], e["dispositivo"], e["tipo"], e["mensaje"]),
            )
        if self.bytes_usados() > self.max_bytes:
            self._purgar()

    def bytes_usados(self) -> int:
        """Bytes ocupados por datos (sin contar páginas libres reutilizables)."""
        pragma = lambda nombre: self._con.execute(f"PRAGMA {nombre}").fetchone()[0]  # noqa: E731
        return (pragma("page_count") - pragma("freelist_count")) * pragma("page_size")

    def _purgar(self) -> None:
        n = self._con.execute("SELECT COUNT(*) FROM eventos").fetchone()[0]
        borrar = max(1, int(n * FRACCION_PURGA))
        with self._con:
            self._con.execute(
                "DELETE FROM eventos WHERE id IN (SELECT id FROM eventos ORDER BY id LIMIT ?)", (borrar,))
        logger.info("Base sobre %g MB: borrados los %d eventos más antiguos (de %d).",
                    self.max_bytes / 1024 / 1024, borrar, n)

    def cerrar(self) -> None:
        self._con.close()


class ServicioRegistro:
    """Suscriptor de `registro/#` que guarda cada evento en la base."""

    def __init__(self, base: BaseEventos, topico: str, broker: Dict[str, Any]):
        self.base = base
        self.topico = f"{topico}/#"
        self._broker = (broker["host"], broker["port"])
        self._cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="romantic-registro")
        if broker["username"]:
            self._cliente.username_pw_set(broker["username"], broker["password"])
        self._cliente.on_connect = self._on_connect
        self._cliente.on_message = self._on_message
        self._cliente.reconnect_delay_set(min_delay=1, max_delay=30)

    def _on_connect(self, cliente, userdata, flags, reason_code, properties=None):
        if reason_code == 0:
            # En cada (re)conexión: la suscripción no sobrevive a un reinicio del broker.
            cliente.subscribe(self.topico, qos=1)
            logger.info("Conectado a %s:%d, suscrito a %s.", *self._broker, self.topico)
        else:
            logger.warning("El broker rechazó la conexión: %s", reason_code)

    def _on_message(self, cliente, userdata, msg):
        try:
            self.base.guardar(json.loads(msg.payload))
        except Exception:
            logger.exception("Evento inválido en %s.", msg.topic)

    def correr(self) -> None:
        # loop_forever: los callbacks corren en este hilo, el mismo que abrió
        # la conexión SQLite.
        self._cliente.connect_async(*self._broker, keepalive=60)
        try:
            self._cliente.loop_forever(retry_first_connection=True)
        finally:
            self._cliente.disconnect()
            self.base.cerrar()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Guarda en SQLite los eventos publicados en registro/#.")
    p.add_argument("--db", type=Path, help="Base SQLite (defecto: registro.db de config.yaml).")
    p.add_argument("--max-mb", type=float, help="Tope de tamaño en MB (defecto: registro.max_mb de config.yaml).")
    p.add_argument("--config", type=Path, default=RUTA_CONFIG, help="Ruta de config.yaml.")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logger.info("Base de tiempo: %s. Arranque del equipo: %s.",
                NOMBRE_RELOJ, fecha_de_boot().isoformat(timespec="seconds"))

    try:
        cfg = cargar_config(args.config)
    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    reg = cfg.get("registro") or {}
    ruta_db = args.db or RAIZ / reg.get("db", "db/registro.db")
    max_mb = args.max_mb or float(reg.get("max_mb", 50))

    base = BaseEventos(ruta_db, max_mb)
    logger.info("Base %s: %.2f MB de %g MB.", ruta_db, base.bytes_usados() / 1024 / 1024, max_mb)
    try:
        ServicioRegistro(base, reg.get("topic", "registro"), datos_broker(cfg)).correr()
    except KeyboardInterrupt:
        print("\nInterrumpido.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
