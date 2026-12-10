"""
Ventana principal: arma el menú lateral + las diferentes pantallas de visualización,
conecta el cliente MQTT y chequea cuándo la configuración está "completa" (paciente
confirmado + los 3 equipos asignados).
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QStackedWidget, QVBoxLayout, QWidget

_SRC = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_SRC))
from mqtt_pub import RUTA_CONFIG  # noqa: E402
from reloj import t_boot  # noqa: E402

from . import base_datos
from .config_gui import ROLES
from .estado_mqtt import ClienteMQTT
from .pantallas.datos_paciente import PantallaDatosPaciente
from .pantallas.equipos import PantallaEquipos
from .pantallas.historico import PantallaHistorico
from .pantallas.menu_lateral import MenuLateral
from .pantallas.principal import PantallaPrincipal

RAIZ_REPO = Path(__file__).resolve().parents[3]
RUTA_DB_DEFECTO = RAIZ_REPO / "db" / "registro.db"


class VentanaPrincipal(QWidget):
    def __init__(self, ruta_db: Path = RUTA_DB_DEFECTO, ruta_config: Path = RUTA_CONFIG, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Nivel de sedación")

        self._ruta_db = ruta_db
        self._paciente: Optional[Dict[str, Any]] = None

        self._menu = MenuLateral()

        self._mqtt = ClienteMQTT(ruta_config)
        self._pantalla_principal = PantallaPrincipal(ruta_db, t_boot, self._mqtt.marca_alta)
        self._pantalla_paciente = PantallaDatosPaciente()
        self._pantalla_equipos = PantallaEquipos()
        self._pantalla_historico = PantallaHistorico(ruta_db, t_boot, self._mqtt.marca_alta)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._pantalla_principal)
        self._stack.addWidget(self._pantalla_paciente)
        self._stack.addWidget(self._pantalla_equipos)
        self._stack.addWidget(self._pantalla_historico)

        header = QLabel("Nivel de sedación")
        header.setObjectName("header")

        cuerpo = QHBoxLayout()
        cuerpo.setContentsMargins(0, 6, 0, 6)
        cuerpo.addWidget(self._menu)
        cuerpo.addWidget(self._stack, stretch=1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(header)
        layout.addLayout(cuerpo)

        self._menu.seccion_elegida.connect(self._ir_a)
        self._pantalla_paciente.confirmado.connect(self._confirmar_paciente)
        self._pantalla_paciente.dado_de_alta.connect(self._dar_de_alta)
        self._pantalla_equipos.configuracion_confirmada.connect(self._confirmar_seleccion)

        self._mqtt.paciente_actualizado.connect(self._al_recibir_paciente)
        self._mqtt.configuracion_actualizada.connect(self._al_recibir_configuracion)
        self._mqtt.estatus_actualizado.connect(self._al_recibir_estatus)
        self._mqtt.seleccion_actualizada.connect(self._al_recibir_seleccion)
        self._mqtt.conectar()

        self._ir_a("principal")
        self._actualizar_incompleta()

    # -- navegación -------------------------------------------------------
    def _ir_a(self, seccion: str) -> None:
        widgets = {
            "principal": self._pantalla_principal,
            "paciente": self._pantalla_paciente,
            "equipos": self._pantalla_equipos,
            "historico": self._pantalla_historico,
        }
        if seccion == "paciente":
            p = self._paciente or {}
            self._pantalla_paciente.cargar(p.get("edad"), p.get("sexo"), p.get("imc"))
            self._pantalla_paciente.mostrar_estado()
        elif seccion == "equipos":
            self._pantalla_equipos.mostrar_estado()
        self._stack.setCurrentWidget(widgets[seccion])
        self._menu.marcar_activo(seccion)

    # -- MQTT entrante ------------------------------------------------------
    def _al_recibir_paciente(self, datos: Dict[str, Any]) -> None:
        self._paciente = datos
        self._actualizar_incompleta()

    def _al_recibir_configuracion(self, datos: Dict[str, Any]) -> None:
        self._pantalla_equipos.actualizar_estado(datos)
        self._actualizar_incompleta()

    def _al_recibir_estatus(self, estatus: Dict[str, Any]) -> None:
        """`estatus/equipos`, cada ~1 s: estado en vivo de conexión."""
        self._pantalla_equipos.actualizar_estatus(estatus)
        self._actualizar_badge_equipos()

    def _al_recibir_seleccion(self, seleccion: Dict[str, Any]) -> None:
        """`comando/seleccion_equipos`, retenido: qué equipo se quiso
        asignar a cada rol, independiente de si el gestor ya respondió
        por `equipos/configuracion` para ese rol."""
        self._pantalla_equipos.actualizar_seleccion(seleccion)
        self._actualizar_incompleta()

    # -- confirmaciones desde la GUI -----------------------------------------
    def _confirmar_paciente(self, edad: int, sexo: str, imc: float) -> None:
        self._mqtt.confirmar_paciente(edad, sexo, imc)

    def _dar_de_alta(self) -> None:
        """Limpia la data demografica retenida en el bróker, se marca en
        `eventos` hasta dónde llegó el paciente anterior (para que
        semáforo e histórico dejen de mostrarlo) y se actualiza el badge
        de "falta paciente" del menú, para que quede consistente con un
        paciente recién llegado."""
        ultima = base_datos.ultima_fila(self._ruta_db)
        id_minimo = ultima["id"] if ultima is not None else 0
        self._mqtt.dar_de_alta(id_minimo)
        self._paciente = None
        self._actualizar_incompleta()

    def _confirmar_seleccion(self, seleccion: Dict[str, str]) -> None:
        self._mqtt.confirmar_seleccion(seleccion)

    # -- "configuración incompleta" / badges -----------------------------------
    def _faltantes(self) -> list:
        faltan = []
        if not self._paciente:
            faltan.append("Datos paciente")
        if not self._pantalla_equipos.todos_asignados():
            faltan.append("Equipos")
        return faltan

    def _actualizar_incompleta(self) -> None:
        faltantes = self._faltantes()
        self._pantalla_principal.set_configuracion_lista(not faltantes, faltantes)
        self._menu.set_alerta("paciente", "Datos paciente" in faltantes)
        self._actualizar_badge_equipos()

    def _actualizar_badge_equipos(self) -> None:
        falta_equipo = "Equipos" in self._faltantes()
        algun_desconectado = any(
            self._pantalla_equipos.rol_asignado(r) and not self._pantalla_equipos.rol_conectado(r)
            for r in ROLES
        )
        self._menu.set_alerta("equipos", falta_equipo or algun_desconectado)

    def closeEvent(self, event) -> None:
        self._mqtt.cerrar()
        super().closeEvent(event)
