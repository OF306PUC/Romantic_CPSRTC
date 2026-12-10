"""
Pantalla "Equipos", con sus dos sub-vistas:

  * Estado de conexión: lo que se ve siempre que se entra desde el menú.
    Un rol que nunca tuvo una selección confirmada sale "No asignado".
    Un rol ya seleccionado (por esta pantalla o recuperado al conectar,
    ver `comando/seleccion_equipos` en `estado_mqtt.py`) pero del que
    `gestor.py` todavía no publicó nada en `equipos/configuracion`
    -- porque recién está probando puertos/bauds, lo que puede tardar
    bastante más que un instante si el equipo no conecta -- sale
    "Buscando...". Solo con una respuesta real del gestor se muestra
    "Conectado" o "Desconectado".
    "Cambiar configuración" lleva a la selección; volver a la pantalla
    principal es siempre por el menú lateral (ver menu_lateral.py).
  * Selección: grilla Monitor/Ventilador/EEG con las opciones de
    `config_gui.CATALOGO` (las no implementadas -- Puritan Bennett,
    Spacelabs -- quedan deshabilitadas por el momento). Por ahora solo se
    implementa la sede Marcoleta, así que además se ocultan de la grilla
    las opciones exclusivas de Sótero del Río y los checkboxes de
    configuración preferencial por sede (ver `opciones_visibles()` en
    `config_gui.py` y `MOSTRAR_CONFIG_PREFERENCIAL` acá abajo: nada se
    borró, solo se dejó de mostrar). "Confirmar" publica la selección por
    MQTT (`comando/seleccion_equipos`) y vuelve a la vista de estado.
"""
from __future__ import annotations

from typing import Dict, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget,
)

from ..config_gui import (
    CATALOGO, CONFIG_PREFERENCIAL, NOMBRES_ROL, ROLES, id_opcion_por_clave, nombre_equipo,
    opciones_visibles,
)
from ..estilos import (
    COLOR_ERROR, COLOR_HEADER, COLOR_OK, COLOR_SIN_ASIGNAR, COLOR_TARJETA_BORDE,
    COLOR_TARJETA_FONDO, COLOR_TEXTO_BASE, TAM_DETALLE_EQUIPO, TAM_ESTADO_EQUIPO,
)

# Por el momento solo se implementa la sede Marcoleta: se oculta el
# checkbox de "Configuración preferencial" por sede en `_VistaSeleccion`
# (la lógica y los dos checkboxes siguen armados más abajo, solo no se
# agregan a la vista). Si se vuelve a necesitar, basta con poner esto en
# True.
MOSTRAR_CONFIG_PREFERENCIAL = False


class _BotonEquipo(QPushButton):
    def __init__(self, clave: str, id_opcion: str, nombre: str, habilitado: bool):
        super().__init__(nombre)
        self.clave = clave
        self.id_opcion = id_opcion
        self.setObjectName("botonEquipo")
        self.setCheckable(True)
        self.setEnabled(habilitado)
        self.setMinimumHeight(64)


class _ColumnaSeleccion(QWidget):
    """Las opciones de un rol (Monitor/Ventilador/EEG) en la vista de
    selección: un botón por opción (`id_opcion`), un solo elegido a la
    vez. Se identifican por `id_opcion`."""

    def __init__(self, rol: str, parent=None):
        super().__init__(parent)
        self.rol = rol
        self._botones: Dict[str, _BotonEquipo] = {}

        layout = QVBoxLayout(self)
        titulo = QLabel(NOMBRES_ROL[rol])
        titulo.setStyleSheet(f"background: transparent; font-weight: bold; font-size: 14pt; color: {COLOR_HEADER};")
        layout.addWidget(titulo)
        for opcion in opciones_visibles(rol):
            boton = _BotonEquipo(opcion.clave, opcion.id_opcion, opcion.nombre, opcion.habilitado)
            boton.clicked.connect(lambda _=False, i=opcion.id_opcion: self.elegir(i))
            self._botones[opcion.id_opcion] = boton
            layout.addWidget(boton)
        layout.addStretch()

    def elegir(self, id_opcion: Optional[str]) -> None:
        for i, boton in self._botones.items():
            boton.setChecked(i == id_opcion)

    def seleccion_clave(self) -> Optional[str]:
        for boton in self._botones.values():
            if boton.isChecked():
                return boton.clave
        return None


class _VistaSeleccion(QWidget):
    confirmado = Signal(dict)   # {"monitor": clave, "ventilador": clave, "eeg": clave}

    def __init__(self, parent=None):
        super().__init__(parent)
        self._columnas = {rol: _ColumnaSeleccion(rol) for rol in ROLES}

        self.check_marcoleta = QCheckBox("Configuración preferencial\nHospital UC Christus\nMarcoleta")
        self.check_sotero = QCheckBox("Configuración preferencial\nHospital Sótero\ndel Río")
        for check in (self.check_marcoleta, self.check_sotero):
            check.setObjectName("checkPreferencial")
            check.setMinimumWidth(210)
        self.check_marcoleta.clicked.connect(lambda: self._preferencial("marcoleta"))
        self.check_sotero.clicked.connect(lambda: self._preferencial("sotero"))

        fila_checks = QHBoxLayout()
        fila_checks.addWidget(self.check_marcoleta)
        fila_checks.addSpacing(50)
        fila_checks.addWidget(self.check_sotero)
        fila_checks.addStretch()

        grilla = QGridLayout()
        for i, rol in enumerate(ROLES):
            grilla.addWidget(self._columnas[rol], 0, i)

        boton_confirmar = QPushButton("Confirmar")
        boton_confirmar.setObjectName("botonAccion")
        boton_confirmar.clicked.connect(self._confirmar)

        layout = QVBoxLayout(self)
        if MOSTRAR_CONFIG_PREFERENCIAL:
            layout.addLayout(fila_checks)
            layout.addSpacing(10)
        layout.addLayout(grilla)
        layout.addStretch()
        fila_boton = QHBoxLayout()
        fila_boton.addStretch()
        fila_boton.addWidget(boton_confirmar)
        layout.addLayout(fila_boton)

    def _preferencial(self, sede: str) -> None:
        if sede == "marcoleta":
            self.check_sotero.setChecked(False)
        else:
            self.check_marcoleta.setChecked(False)
        activo = self.check_marcoleta.isChecked() if sede == "marcoleta" else self.check_sotero.isChecked()
        if not activo:
            return
        for rol, id_opcion in CONFIG_PREFERENCIAL[sede].items():
            self._columnas[rol].elegir(id_opcion)

    def precargar(self, seleccion: Dict[str, str]) -> None:
        """`seleccion`: rol -> clave (lo último confirmado o pendiente).
        Se resuelve a `id_opcion` para marcar el botón correspondiente."""
        for rol, clave in seleccion.items():
            if rol in self._columnas:
                self._columnas[rol].elegir(id_opcion_por_clave(rol, clave))

    def _confirmar(self) -> None:
        seleccion = {rol: col.seleccion_clave() for rol, col in self._columnas.items()}
        seleccion = {rol: clave for rol, clave in seleccion.items() if clave}
        if seleccion:
            self.confirmado.emit(seleccion)


class _FilaEstado(QWidget):
    def __init__(self, rol: str, parent=None):
        super().__init__(parent)
        self.rol = rol
        self.etiqueta_titulo = QLabel(NOMBRES_ROL[rol])
        self.etiqueta_titulo.setStyleSheet(f"background: transparent; font-weight: bold; font-size: 14pt; color: {COLOR_HEADER};")
        self.etiqueta_equipo = QLabel("No asignado")
        self.etiqueta_equipo.setStyleSheet(self._estilo_tarjeta(COLOR_TEXTO_BASE, 14))
        self.etiqueta_estado = QLabel("No asignado")
        self.etiqueta_estado.setStyleSheet(self._estilo_tarjeta(COLOR_SIN_ASIGNAR, 10, negrita=True))
        self.etiqueta_detalle = QLabel("")
        self.etiqueta_detalle.setStyleSheet(f"background: transparent; color: {COLOR_ERROR}; font-size: {TAM_DETALLE_EQUIPO}pt;")
        self.etiqueta_detalle.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.addWidget(self.etiqueta_titulo)
        layout.addSpacing(6)
        layout.addWidget(QLabel("Configuración:"))
        layout.addWidget(self.etiqueta_equipo)
        layout.addSpacing(16)
        layout.addWidget(QLabel("Estado de conexión:"))
        layout.addWidget(self.etiqueta_estado)
        layout.addWidget(self.etiqueta_detalle)
        layout.addStretch()

    @staticmethod
    def _estilo_tarjeta(color_texto: str, relleno: int, tam: int = 15, negrita: bool = False) -> str:
        peso = "font-weight: bold;" if negrita else ""
        return (
            f"background-color: {COLOR_TARJETA_FONDO}; color: {color_texto};"
            f" border: 1px solid {COLOR_TARJETA_BORDE}; border-radius: 4px;"
            f" padding: {relleno}px; font-size: {tam}pt; {peso}"
        )

    def actualizar(self, entrada: Optional[dict], clave_seleccionada: Optional[str], conectado: bool) -> None:
        """`entrada`: última de `equipos/configuracion` para este rol
        (None si el gestor todavía no publicó nada para él). `clave_seleccionada`:
        lo último confirmado para este rol en `comando/seleccion_equipos`
        (None si nunca se le asignó nada). `conectado` ya viene resuelto
        por quien llama, cruzando `entrada` con el último mensaje de
        `estatus/equipos`."""
        clave_equipo = (entrada or {}).get("equipo") or clave_seleccionada
        self.etiqueta_equipo.setText(nombre_equipo(self.rol, clave_equipo))
        if clave_seleccionada is None:
            self.etiqueta_estado.setText("No asignado")
            self.etiqueta_estado.setStyleSheet(self._estilo_tarjeta(COLOR_SIN_ASIGNAR, 10, TAM_ESTADO_EQUIPO, negrita=True))
            self.etiqueta_detalle.setText("")
        elif entrada is None:
            self.etiqueta_estado.setText("Buscando...")
            self.etiqueta_estado.setStyleSheet(self._estilo_tarjeta(COLOR_SIN_ASIGNAR, 10, TAM_ESTADO_EQUIPO, negrita=True))
            self.etiqueta_detalle.setText("")
        elif conectado:
            self.etiqueta_estado.setText("Conectado")
            self.etiqueta_estado.setStyleSheet(self._estilo_tarjeta(COLOR_OK, 10, TAM_ESTADO_EQUIPO, negrita=True))
            self.etiqueta_detalle.setText("")
        else:
            self.etiqueta_estado.setText("Desconectado")
            self.etiqueta_estado.setStyleSheet(self._estilo_tarjeta(COLOR_ERROR, 10, TAM_ESTADO_EQUIPO, negrita=True))
            self.etiqueta_detalle.setText("Reconectando... Si el problema persiste, verifique la conexión.")


def _conectado(entrada: Optional[dict], estatus: Dict[str, int]) -> bool:
    """Cruza la asignación de un rol (`equipos/configuracion`) con el
    último `estatus/equipos` recibido: un equipo sin asignar, con error,
    o que no aparece (todavía) en `estatus` cuenta como desconectado."""
    clave = (entrada or {}).get("equipo")
    if not clave or (entrada or {}).get("error"):
        return False
    return bool(estatus.get(clave))


class _VistaEstado(QWidget):
    cambiar_configuracion = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._filas = {rol: _FilaEstado(rol) for rol in ROLES}

        grilla = QGridLayout()
        for i, rol in enumerate(ROLES):
            grilla.addWidget(self._filas[rol], 0, i)

        boton_cambiar = QPushButton("Cambiar configuración")
        boton_cambiar.setObjectName("botonAccion")
        boton_cambiar.clicked.connect(self.cambiar_configuracion.emit)

        fila_botones = QHBoxLayout()
        fila_botones.addStretch()
        fila_botones.addWidget(boton_cambiar)

        layout = QVBoxLayout(self)
        layout.addLayout(grilla)
        layout.addStretch()
        layout.addLayout(fila_botones)

    def actualizar(self, configuracion: Dict[str, dict], estatus: Dict[str, int],
                   seleccion: Dict[str, str]) -> None:
        for rol, fila in self._filas.items():
            entrada = configuracion.get(rol)
            fila.actualizar(entrada, seleccion.get(rol), _conectado(entrada, estatus))


class PantallaEquipos(QWidget):
    """Contenedor de las dos sub-vistas. `configuracion_confirmada` se
    emite cuando el operador confirma una selección nueva."""

    configuracion_confirmada = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.vista_estado = _VistaEstado()
        self.vista_seleccion = _VistaSeleccion()
        self._configuracion: Dict[str, dict] = {}
        self._estatus: Dict[str, int] = {}
        self._seleccion: Dict[str, str] = {}   # rol -> clave, lo ultimo confirmado

        self._stack = QStackedWidget()
        self._stack.addWidget(self.vista_estado)
        self._stack.addWidget(self.vista_seleccion)

        layout = QVBoxLayout(self)
        layout.addWidget(self._stack)

        self.vista_estado.cambiar_configuracion.connect(self._mostrar_seleccion)
        self.vista_seleccion.confirmado.connect(self._confirmar_seleccion)

    def mostrar_estado(self) -> None:
        self._stack.setCurrentWidget(self.vista_estado)

    def _mostrar_seleccion(self) -> None:
        self.vista_seleccion.precargar(dict(self._seleccion))
        self._stack.setCurrentWidget(self.vista_seleccion)

    def _confirmar_seleccion(self, seleccion: dict) -> None:
        self._seleccion = dict(seleccion)
        self.configuracion_confirmada.emit(seleccion)
        self.mostrar_estado()
        self._refrescar_vista_estado()

    def actualizar_seleccion(self, seleccion: Dict[str, str]) -> None:
        """`comando/seleccion_equipos` (retenido): la última selección
        confirmada, incluso si esta pantalla recién se conectó al
        broker -- así un rol ya elegido nunca vuelve a mostrarse "No
        asignado" solo porque la GUI se reinició."""
        self._seleccion = dict(seleccion)
        self._refrescar_vista_estado()

    def actualizar_estado(self, configuracion: Dict[str, dict]) -> None:
        self._configuracion = configuracion
        self._refrescar_vista_estado()

    def actualizar_estatus(self, estatus: Dict[str, int]) -> None:
        """Un mensaje nuevo de `estatus/equipos` (cada ~1 s): refresca la
        vista con el estado en vivo."""
        self._estatus = estatus
        self._refrescar_vista_estado()

    def _refrescar_vista_estado(self) -> None:
        self.vista_estado.actualizar(self._configuracion, self._estatus, self._seleccion)

    def rol_asignado(self, rol: str) -> bool:
        """Para `ventana_principal.py`: si este rol ya tiene un equipo
        elegido, aunque el gestor todavía no haya respondido por
        `equipos/configuracion`."""
        return rol in self._seleccion

    def todos_asignados(self) -> bool:
        return all(self.rol_asignado(rol) for rol in ROLES)

    def rol_conectado(self, rol: str) -> bool:
        """Para el badge de alerta del menú (ver ventana_principal.py). Un
        rol recién seleccionado que todavía está "Buscando..." no cuenta
        como desconexión todavía."""
        if rol not in self._seleccion:
            return True
        entrada = self._configuracion.get(rol)
        if entrada is None:
            return True
        return _conectado(entrada, self._estatus)
