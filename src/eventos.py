"""
Envío de eventos (predicciones del modelo, ...) al servicio de
registro, que es el único que escribe la base SQLite (ver
`registro/registro.py`).

Los eventos viajan por MQTT a `registro/<origen>`, así que cualquier
proceso o contenedor que llegue al broker puede registrar sin tocar la
base:

    from eventos import PublicadorEventos

    eventos = PublicadorEventos("modelo").conectar()
    eventos.registrar("INFO", "modelo", "prediccion", "1")
    eventos.close()

Payload: {"t_boot", "fecha", "nivel", "origen", "dispositivo", "tipo", "mensaje"}.
`t_boot` y `fecha` se marcan acá, al ocurrir el evento y con el reloj de
quien publica: el servicio de registro puede estar en otro contenedor (o,
en el Mac, en la VM de Docker, con otro reloj de boot).

Va con QoS 1: a diferencia de la telemetría, un evento perdido no lo
reemplaza la muestra siguiente.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from mqtt_pub import RUTA_CONFIG, PublicadorMQTT, cargar_config, datos_broker
from reloj import t_boot


class PublicadorEventos:
    """Publica eventos de `origen` en `registro/<origen>`."""

    def __init__(self, origen: str, ruta_config: Path = RUTA_CONFIG):
        cfg = cargar_config(ruta_config)
        base = (cfg.get("registro") or {}).get("topic", "registro")
        self.origen = origen
        self._pub = PublicadorMQTT(
            topico=f"{base}/{origen}",
            **datos_broker(cfg),
            # Distinto del client_id que el servicio ya use para suscribirse:
            # el broker desconecta al cliente anterior si se repite.
            client_id=f"romantic-{origen}-eventos",
            qos=1,
        )

    def conectar(self) -> "PublicadorEventos":
        self._pub.conectar()
        return self

    def registrar(self, nivel: str, dispositivo: str, tipo: str, mensaje: str) -> bool:
        return self._pub.publicar({
            "t_boot": round(t_boot(), 3),
            "fecha": datetime.now().isoformat(timespec="seconds"),
            "nivel": nivel,
            "origen": self.origen,
            "dispositivo": dispositivo,
            "tipo": tipo,
            "mensaje": mensaje,
        })

    def close(self) -> None:
        self._pub.close()
