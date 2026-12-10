"""
Publicación MQTT para los equipos del proyecto.

Toda la conexión sale de `config.yaml`: la sección `mqtt` (host, puerto,
credenciales) y el `topic` de cada equipo bajo `devices`. Nadie más en el
pipeline debería tener un host o un tópico escrito a mano.

    from mqtt_pub import PublicadorMQTT

    pub = PublicadorMQTT.desde_config("servo_i")
    pub.publicar({"timestamp": ..., "fr": 14.2, ...})   # -> data/ventilador
    pub.close()

El payload va como JSON UTF-8. Los datetime se serializan en ISO 8601.

Las variables de entorno MQTT_HOST, MQTT_PORT, MQTT_USER y MQTT_PASSWORD
pisan lo que diga config.yaml. Hacen falta en Docker: dentro de un
contenedor `localhost` es el propio contenedor, no el broker, así que
docker-compose.yml pasa MQTT_HOST=mqtt (el nombre del servicio). También
sirven para no dejar credenciales escritas en config.yaml.

La conexión es asíncrona y con reconexión automática: si el broker no
está arriba todavía (típico al partir la Raspberry, donde Mosquitto puede
demorar más que este proceso), `conectar()` no bloquea ni falla, y paho
reintenta solo de fondo. Las muestras que caigan en ese rato se pierden
-- es telemetría a 1 Hz con QoS 0, no un log: lo que importa es el valor
actual, no el histórico.

`al_conectar` es un callback opcional, sin argumentos, que se dispara
cada vez que el cliente queda conectado (la primera vez y en cada
reconexión). Lo usan publicadores de eventos puntuales -- no telemetría
continua -- para volver a publicar su último valor si el *broker* se
reinicia solo: el dato vive en memoria del lado del publicador, así que
no hace falta persistencia en disco del broker ni un archivo de respaldo.
Ver `pantalla/gui/estado_mqtt.py` (`ClienteMQTT.confirmar_paciente`), que
usa este patrón para los datos del paciente que confirma la GUI.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

try:
    import yaml
except ImportError:
    raise SystemExit("Falta PyYAML. Instalar con: pip install pyyaml")

try:
    import paho.mqtt.client as mqtt
except ImportError:
    raise SystemExit("Falta paho-mqtt. Instalar con: pip install paho-mqtt")

logger = logging.getLogger("romantic.mqtt")

# config.yaml vive en la raíz del repo; este módulo está en src/.
RUTA_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def cargar_config(ruta: Path = RUTA_CONFIG) -> Dict[str, Any]:
    """Lee config.yaml completo."""
    if not Path(ruta).exists():
        raise FileNotFoundError(f"No se encontró {ruta}")
    with open(ruta, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def datos_broker(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """host/port/username/password del broker, desde la sección `mqtt` de
    config.yaml. El entorno manda sobre el archivo: dentro de Docker el
    broker no está en localhost, y las credenciales no deberían estar en
    el YAML."""
    broker = cfg.get("mqtt") or {}
    return {
        "host": os.environ.get("MQTT_HOST") or broker.get("host", "localhost"),
        "port": int(os.environ.get("MQTT_PORT") or broker.get("port", 1883)),
        "username": os.environ.get("MQTT_USER") or broker.get("username"),
        "password": os.environ.get("MQTT_PASSWORD") or broker.get("password"),
    }


def _json_default(obj: Any) -> str:
    if isinstance(obj, (datetime, date)):
        return obj.isoformat(timespec="milliseconds") if isinstance(obj, datetime) else obj.isoformat()
    raise TypeError(f"No se puede serializar a JSON: {type(obj).__name__}")


class PublicadorMQTT:
    """Cliente MQTT de un solo sentido (solo publica) para un equipo."""

    def __init__(
        self,
        topico: str,
        host: str = "localhost",
        port: int = 1883,
        username: Optional[str] = None,
        password: Optional[str] = None,
        client_id: Optional[str] = None,
        qos: int = 0,
        retain: bool = False,
        al_conectar: Optional[Callable[[], None]] = None,
    ):
        self.topico = topico
        self.host = host
        self.port = port
        self.qos = qos
        self.retain = retain
        self.n_publicadas = 0
        self.n_fallidas = 0
        self._al_conectar = al_conectar
        self._ultimo_envio: Optional[mqtt.MQTTMessageInfo] = None

        self._cliente = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id or f"romantic-{topico.replace('/', '-')}",
        )
        if username:
            self._cliente.username_pw_set(username, password)
        self._cliente.on_connect = self._on_connect
        self._cliente.on_disconnect = self._on_disconnect
        self._cliente.reconnect_delay_set(min_delay=1, max_delay=30)
        self._conectado = False

    @classmethod
    def desde_config(
        cls,
        equipo: str,
        ruta: Path = RUTA_CONFIG,
        **kwargs,
    ) -> "PublicadorMQTT":
        """Construye el publicador del `equipo` (clave de `devices` en
        config.yaml) con el broker y el tópico que declara ese archivo."""
        cfg = cargar_config(ruta)
        dispositivo = (cfg.get("devices") or {}).get(equipo)
        if dispositivo is None:
            raise KeyError(f"{Path(ruta).name} no define el equipo '{equipo}' en devices.")
        topico = dispositivo.get("topic")
        if not topico:
            raise KeyError(f"El equipo '{equipo}' no tiene 'topic' en {Path(ruta).name}.")

        return cls(topico=topico, **datos_broker(cfg), **kwargs)

    # -- callbacks -----------------------------------------------------
    def _on_connect(self, cliente, userdata, flags, reason_code, properties=None):
        if reason_code == 0:
            self._conectado = True
            logger.info("Conectado al broker %s:%d, publicando en %s.", self.host, self.port, self.topico)
            if self._al_conectar is not None:
                try:
                    self._al_conectar()
                except Exception:
                    logger.exception("Error en el callback al_conectar() de %s.", self.topico)
        else:
            logger.warning("El broker %s:%d rechazó la conexión: %s", self.host, self.port, reason_code)

    def _on_disconnect(self, cliente, userdata, flags, reason_code, properties=None):
        self._conectado = False
        if reason_code != 0:
            logger.warning("Se perdió la conexión con el broker (%s). Reintentando...", reason_code)

    # -- interfaz ------------------------------------------------------
    @property
    def conectado(self) -> bool:
        return self._conectado

    def conectar(self) -> "PublicadorMQTT":
        """Arranca la conexión de fondo. No bloquea ni falla si el broker
        todavía no está arriba."""
        self._cliente.connect_async(self.host, self.port, keepalive=60)
        self._cliente.loop_start()
        return self

    def publicar(self, datos: Dict[str, Any], topico: Optional[str] = None) -> bool:
        """Publica `datos` como JSON. Devuelve False si no se pudo (sin
        conexión al broker); no levanta excepción para no botar el
        pipeline de adquisición por un corte de red."""
        payload = json.dumps(datos, default=_json_default, ensure_ascii=False)
        info = self._cliente.publish(topico or self.topico, payload, qos=self.qos, retain=self.retain)
        self._ultimo_envio = info
        if info.rc == mqtt.MQTT_ERR_SUCCESS:
            self.n_publicadas += 1
            return True
        self.n_fallidas += 1
        if self.n_fallidas == 1 or self.n_fallidas % 60 == 0:
            logger.warning("No se pudo publicar en %s (rc=%s). Muestras perdidas: %d.",
                           self.topico, info.rc, self.n_fallidas)
        return False

    def esperar_conexion(self, timeout: float) -> bool:
        """Bloquea hasta quedar conectado al broker o hasta `timeout`
        segundos. Para publicadores de una sola vez, que no pueden contar
        con la "siguiente muestra" si la primera sale sin conexión."""
        limite = time.monotonic() + timeout
        while not self._conectado and time.monotonic() < limite:
            time.sleep(0.1)
        return self._conectado

    def esperar_envio(self, timeout: float) -> bool:
        """Bloquea hasta que el broker confirme la última publicación (según
        su QoS) o hasta `timeout` segundos. True si quedó entregada."""
        info = self._ultimo_envio
        if info is None or info.rc != mqtt.MQTT_ERR_SUCCESS:
            return False
        try:
            info.wait_for_publish(timeout)
        except (RuntimeError, ValueError):  # se cortó la conexión con el mensaje en vuelo
            return False
        return info.is_published()

    def close(self) -> None:
        self._cliente.loop_stop()
        self._cliente.disconnect()
        logger.info("Desconectado. Publicadas: %d, perdidas: %d.", self.n_publicadas, self.n_fallidas)

    def __enter__(self) -> "PublicadorMQTT":
        return self.conectar()

    def __exit__(self, *exc) -> None:
        self.close()
