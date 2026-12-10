"""
Puente entre MQTT y la GUI (Qt). Todo lo que la pantalla necesita "en
vivo" y que no está en la base SQLite:

  * Datos del paciente confirmados (`data/demografica`, retenido).
  * Selección de equipos confirmada (`comando/seleccion_equipos`,
    retenido): qué equipo se quiso asignar a cada rol -- la propia GUI
    la publica, pero también se suscribe a ella para saber, apenas se
    conecta o reconecta, qué roles ya tienen un equipo elegido aunque
    `equipos/configuracion` todavía no responda para ese rol (ver
    `pantallas/equipos.py`).
  * Configuración de equipos asignada por el gestor (`equipos/configuracion`,
    retenido): quién quedó asignado a cada rol (equipo, puerto/ip).
  * Estado en vivo de cada equipo (`estatus/equipos`, SIN retener):
    `gestor.py` publica cada 1 s un JSON `{clave_equipo: 1|0}` con los
    equipos que tienen un hilo de adquisición corriendo. La clave es el
    EQUIPO (ej. "bis_vista").

Publica también: confirmar paciente, dar de alta (limpia el dato del
paciente y marca, con `comando/alta_paciente`, el `id` de `eventos` desde
el cual ya el historial pertenece al paciente anterior y confirmar
selección de equipos.

Gracias a que el broker corre con `persistence true` (ver
`docker/mosquitto/mosquitto.conf`), estos tópicos retenidos sobreviven a
un reinicio de la Raspberry: no hace falta que la GUI guarde un archivo
propio para "recordar" la última configuración, basta con suscribirse
de nuevo al reconectar.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from PySide6.QtCore import QObject, Signal

# `mqtt_pub` y `reloj` viven en src/, dos niveles arriba de este archivo
# (src/pantalla/gui/).
_SRC = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_SRC))
from mqtt_pub import PublicadorMQTT, RUTA_CONFIG, cargar_config, datos_broker  # noqa: E402
from reloj import t_boot  # noqa: E402

import paho.mqtt.client as mqtt  # noqa: E402  (mqtt_pub ya avisa si falta)

TOPICO_DEMOGRAFICA = "data/demografica"
TOPICO_CONFIG_EQUIPOS = "equipos/configuracion"
TOPICO_ESTATUS_EQUIPOS = "estatus/equipos"
TOPICO_SELECCION = "comando/seleccion_equipos"
TOPICO_ALTA = "comando/alta_paciente"




class ClienteMQTT(QObject):
    """Un solo cliente MQTT para toda la GUI: se suscribe a lo que
    necesita mostrar y expone dos métodos para publicar lo que la GUI
    confirma. Vive en el hilo de Qt; paho corre su propio hilo de red
    (`loop_start`) y solo emite señales Qt (thread-safe) desde sus
    callbacks."""

    paciente_actualizado = Signal(dict)
    configuracion_actualizada = Signal(dict)
    estatus_actualizado = Signal(dict)   # {clave_equipo: 1|0}, cada ~1 s
    seleccion_actualizada = Signal(dict)  # {rol: clave}, retenido: lo ultimo confirmado
    conectado_al_broker = Signal(bool)

    def __init__(self, ruta_config: Path = RUTA_CONFIG, parent: Optional[QObject] = None):
        super().__init__(parent)
        cfg = cargar_config(ruta_config)
        broker = datos_broker(cfg)
        self._broker = (broker["host"], broker["port"])
        self._config_actual: Dict[str, Any] = {}
        self._marca_alta_actual: int = 0

        self._cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="romantic-gui")
        if broker["username"]:
            self._cliente.username_pw_set(broker["username"], broker["password"])
        self._cliente.on_connect = self._on_connect
        self._cliente.on_disconnect = self._on_disconnect
        self._cliente.on_message = self._on_message
        self._cliente.reconnect_delay_set(min_delay=1, max_delay=30)

        # Publicadores de eventos puntuales (no telemetría): qos alto,
        # retenidos, y re-publican su último valor si el cliente se
        # reconecta.
        self._pub_paciente = PublicadorMQTT(
            topico=TOPICO_DEMOGRAFICA, qos=2, retain=True,
            client_id="romantic-gui-paciente", **broker,
        )
        self._pub_seleccion = PublicadorMQTT(
            topico=TOPICO_SELECCION, qos=1, retain=True,
            client_id="romantic-gui-seleccion", **broker,
        )
        self._pub_alta = PublicadorMQTT(
            topico=TOPICO_ALTA, qos=2, retain=True,
            client_id="romantic-gui-alta", **broker,
        )

    # -- ciclo de vida -------------------------------------------------
    def conectar(self) -> None:
        self._cliente.connect_async(*self._broker, keepalive=60)
        self._cliente.loop_start()
        self._pub_paciente.conectar()
        self._pub_seleccion.conectar()
        self._pub_alta.conectar()

    def cerrar(self) -> None:
        self._cliente.loop_stop()
        self._cliente.disconnect()
        self._pub_paciente.close()
        self._pub_seleccion.close()
        self._pub_alta.close()

    # -- callbacks paho (hilo de red; solo tocan estructuras simples y
    #    emiten señales Qt, que sí son thread-safe) ---------------------
    def _on_connect(self, cliente, userdata, flags, reason_code, properties=None):
        if reason_code == 0:
            cliente.subscribe(TOPICO_DEMOGRAFICA, qos=2)
            cliente.subscribe(TOPICO_CONFIG_EQUIPOS, qos=1)
            cliente.subscribe(TOPICO_ESTATUS_EQUIPOS, qos=0)
            cliente.subscribe(TOPICO_SELECCION, qos=1)
            cliente.subscribe(TOPICO_ALTA, qos=2)
            self.conectado_al_broker.emit(True)
        else:
            self.conectado_al_broker.emit(False)

    def _on_disconnect(self, cliente, userdata, flags, reason_code, properties=None):
        self.conectado_al_broker.emit(False)

    def _on_message(self, cliente, userdata, msg):
        try:
            datos = json.loads(msg.payload) if msg.payload else {}
        except ValueError:
            return
        if msg.topic == TOPICO_DEMOGRAFICA:
            self.paciente_actualizado.emit(datos)
        elif msg.topic == TOPICO_CONFIG_EQUIPOS:
            self._config_actual = datos
            self.configuracion_actualizada.emit(datos)
        elif msg.topic == TOPICO_ESTATUS_EQUIPOS:
            self.estatus_actualizado.emit(datos)
        elif msg.topic == TOPICO_SELECCION:
            self.seleccion_actualizada.emit(datos)
        elif msg.topic == TOPICO_ALTA:
            self._marca_alta_actual = int(datos.get("id_minimo", 0))

    def configuracion_actual(self) -> Dict[str, Any]:
        return dict(self._config_actual)

    def marca_alta(self) -> int:
        """`id` de `eventos` desde el cual mostrar historial (0 si nunca
        hubo una alta): todo lo que haya con `id` menor o igual es del
        paciente anterior y las pantallas de semáforo e histórico deben
        ignorarlo."""
        return self._marca_alta_actual

    # -- publicar lo que la GUI confirma --------------------------------
    def confirmar_paciente(self, edad: int, sexo: str, imc: float) -> bool:
        return self._pub_paciente.publicar({
            "t_boot": round(t_boot(), 3), "edad": edad, "sexo": sexo, "imc": imc,
        })

    def confirmar_seleccion(self, seleccion: Dict[str, str]) -> bool:
        """`seleccion`: {"monitor": "intellivue", "ventilador": "servo_i",
        "eeg": "bis"} -- mismas claves que espera `gestor/gestor.py`."""
        return self._pub_seleccion.publicar(seleccion)

    def dar_de_alta(self, id_minimo: int) -> bool:
        """Limpia el dato retenido de `data/demografica` (mismo tópico y
        mecanismo que `confirmar_paciente`): publica un payload vacío,
        también retenido, para que el paciente dado de alta no vuelva a
        aparecer si la pantalla se reinicia. 

        También publica (retenido) `id_minimo`: el `id` de la última fila
        de `eventos` al momento del alta. El semáforo y el histórico usan
        esa marca para dejar de mostrar nivel, alarmas o historial del
        paciente anterior."""
        ok_paciente = self._pub_paciente.publicar({})
        ok_alta = self._pub_alta.publicar({"id_minimo": id_minimo})
        return ok_paciente and ok_alta
