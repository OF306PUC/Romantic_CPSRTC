"""
Pantalla "Histórico": tres vistas intercambiables sobre `eventos`,
seleccionables con tres botones:

  - Tabla:   una fila por predicción válida del modelo (0/1/2); las
             alarmas (nivel == "WARNING") también aparecen ahí, en su
             lugar cronológico, marcadas como "Sin datos".
  - Línea de tiempo: la misma información como bloques de color
             (ver curva_niveles.py).
  - Alarmas: una fila por evento con nivel == "WARNING".

"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QMessageBox, QPushButton, QScroller, QStackedWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import base_datos
from ..estilos import COLOR_ALARMA_BLOQUE, COLOR_ALARMA_FONDO, NIVELES
from .curva_niveles import VistaCurvaNiveles
from .principal import _formatear_mmss, filas_del_boot_actual, filas_desde_alta
from .texto_largo import truncar

PERIODO_REFRESCO_MS = 1000  # 1 s: la columna "hace" tiene que contar en vivo

# Fila mas alta posible (px), aunque el texto ya venga truncado (ver
# `_item_valor`): asi ningun mensaje puede forzar la tabla -- y con ella
# el resto de la pantalla -- mas alla de lo que cabe en el kiosko.
ALTO_MAXIMO_FILA_PX = 120

# Rol de dato en el `QTableWidgetItem` de la columna de mensaje que
# guarda el texto completo (sin truncar); `UserRole` ya lo usa la
# columna 0 para el `id` de ancla del scroll.
ROL_TEXTO_COMPLETO = Qt.ItemDataRole.UserRole + 1


def _nueva_tabla(encabezado_valor: str) -> QTableWidget:
    tabla = QTableWidget(0, 2)
    tabla.setHorizontalHeaderLabels(["Hace (mm:ss)", encabezado_valor])
    tabla.setWordWrap(True)
    tabla.setColumnWidth(0, 170)
    tabla.horizontalHeader().setStretchLastSection(True)
    tabla.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    tabla.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
    tabla.verticalHeader().setMaximumSectionSize(ALTO_MAXIMO_FILA_PX)
    tabla.cellClicked.connect(lambda fila, columna: _mostrar_texto_completo(tabla, fila, columna))
    QScroller.grabGesture(tabla.viewport(), QScroller.ScrollerGestureType.LeftMouseButtonGesture)
    return tabla


def _item_valor(texto: str) -> QTableWidgetItem:
    """Celda de la columna de mensaje: se muestra truncada (ver
    `texto_largo.truncar`) para que un mensaje largo tome más líneas
    (en vez de una sola) sin poder desarmar el layout -- el texto
    completo queda guardado y aparece al tocar la fila."""
    item = QTableWidgetItem(truncar(texto))
    item.setData(ROL_TEXTO_COMPLETO, texto)
    return item


def _mostrar_texto_completo(tabla: QTableWidget, fila: int, columna: int) -> None:
    if columna != 1:
        return
    item = tabla.item(fila, columna)
    if item is None:
        return
    completo = item.data(ROL_TEXTO_COMPLETO)
    if completo and completo != item.text():
        QMessageBox.information(tabla, "Mensaje completo", completo)


def _refrescar_tabla(tabla: QTableWidget, filas, ahora: float, llenar_fila) -> None:
    """Reconstruye `tabla` con `filas` (de más nueva a más vieja)."""
    barra = tabla.verticalScrollBar()
    al_tope = tabla.rowCount() == 0 or barra.value() <= 2
    id_ancla = None
    if not al_tope:
        primera_visible = tabla.rowAt(0)
        if primera_visible >= 0:
            item = tabla.item(primera_visible, 0)
            if item is not None:
                id_ancla = item.data(Qt.ItemDataRole.UserRole)

    tabla.setRowCount(len(filas))
    fila_ancla_nueva = None
    for i, fila in enumerate(filas):
        llenar_fila(tabla, i, fila, ahora)
        tabla.item(i, 0).setData(Qt.ItemDataRole.UserRole, fila["id"])
        if id_ancla is not None and fila["id"] == id_ancla:
            fila_ancla_nueva = i

    tabla.resizeRowsToContents()
    if al_tope or fila_ancla_nueva is None:
        tabla.scrollToTop()
    else:
        tabla.scrollToItem(tabla.item(fila_ancla_nueva, 0), QTableWidget.ScrollHint.PositionAtTop)


class _VistaTablaNiveles(QWidget):
    """Una fila por predicción válida del modelo (0/1/2)."""

    def __init__(self, ruta_db: Path, obtener_ahora: Callable[[], float],
                 obtener_marca_alta: Callable[[], int] = lambda: 0, parent=None):
        super().__init__(parent)
        self._ruta_db = ruta_db
        self._ahora = obtener_ahora
        self._marca_alta = obtener_marca_alta

        self.tabla = _nueva_tabla("Nivel de sedación")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabla)

    def refrescar(self) -> None:
        ahora = self._ahora()
        filas = base_datos.eventos_recientes(self._ruta_db)
        filas = filas_del_boot_actual(filas, ahora)
        filas = filas_desde_alta(filas, self._marca_alta())
        filas = [f for f in filas
                 if (f["dispositivo"] == "modelo" and f["tipo"] == "prediccion") or f["nivel"] == "WARNING"]

        def llenar(tabla, i, fila, ahora):
            tabla.setItem(i, 0, QTableWidgetItem(_formatear_mmss(ahora - fila["t_boot"])))
            if fila["nivel"] == "WARNING":
                item_valor = _item_valor(f"Sin datos ({fila['mensaje']})")
                item_valor.setBackground(QColor(COLOR_ALARMA_BLOQUE))
                item_valor.setForeground(QColor("#FFFFFF"))  # contraste ~6.9:1 sobre ese gris oscuro
            else:
                try:
                    nombre, color_hex = NIVELES[int(fila["mensaje"])]
                except (KeyError, ValueError, TypeError):
                    nombre, color_hex = "Desconocido", "#CCCCCC"
                item_valor = QTableWidgetItem(nombre)
                item_valor.setBackground(QColor(color_hex))
            tabla.setItem(i, 1, item_valor)

        _refrescar_tabla(self.tabla, filas, ahora, llenar)


class _VistaTablaAlarmas(QWidget):
    """Una fila por evento con nivel == 'WARNING'."""

    def __init__(self, ruta_db: Path, obtener_ahora: Callable[[], float],
                 obtener_marca_alta: Callable[[], int] = lambda: 0, parent=None):
        super().__init__(parent)
        self._ruta_db = ruta_db
        self._ahora = obtener_ahora
        self._marca_alta = obtener_marca_alta

        self.tabla = _nueva_tabla("Alarma")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabla)

    def refrescar(self) -> None:
        ahora = self._ahora()
        filas = base_datos.eventos_recientes(self._ruta_db)
        filas = filas_del_boot_actual(filas, ahora)
        filas = filas_desde_alta(filas, self._marca_alta())
        filas = [f for f in filas if f["nivel"] == "WARNING"]

        def llenar(tabla, i, fila, ahora):
            tabla.setItem(i, 0, QTableWidgetItem(_formatear_mmss(ahora - fila["t_boot"])))
            item_valor = _item_valor(fila["mensaje"])
            item_valor.setBackground(QColor(COLOR_ALARMA_FONDO))
            tabla.setItem(i, 1, item_valor)

        _refrescar_tabla(self.tabla, filas, ahora, llenar)


class PantallaHistorico(QWidget):
    def __init__(self, ruta_db: Path, obtener_ahora: Callable[[], float],
                 obtener_marca_alta: Callable[[], int] = lambda: 0, parent=None):
        super().__init__(parent)

        self._vista_tabla = _VistaTablaNiveles(ruta_db, obtener_ahora, obtener_marca_alta)
        self._vista_curva = VistaCurvaNiveles(ruta_db, obtener_ahora, obtener_marca_alta)
        self._vista_alarmas = _VistaTablaAlarmas(ruta_db, obtener_ahora, obtener_marca_alta)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._vista_tabla)
        self._stack.addWidget(self._vista_curva)
        self._stack.addWidget(self._vista_alarmas)

        boton_tabla = QPushButton("Tabla")
        boton_curva = QPushButton("Línea de\ntiempo")
        boton_alarmas = QPushButton("Alarmas")
        for boton in (boton_tabla, boton_curva, boton_alarmas):
            boton.setCheckable(True)
        boton_tabla.setChecked(True)

        self._grupo_vistas = QButtonGroup(self)
        self._grupo_vistas.setExclusive(True)
        self._grupo_vistas.addButton(boton_tabla, 0)
        self._grupo_vistas.addButton(boton_curva, 1)
        self._grupo_vistas.addButton(boton_alarmas, 2)
        self._grupo_vistas.idClicked.connect(self._cambiar_vista)

        selector = QHBoxLayout()
        selector.addWidget(boton_tabla)
        selector.addWidget(boton_curva)
        selector.addWidget(boton_alarmas)

        layout = QVBoxLayout(self)
        layout.addLayout(selector)
        layout.addWidget(self._stack, stretch=1)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refrescar_vista_actual)
        self._timer.start(PERIODO_REFRESCO_MS)
        self._refrescar_vista_actual()

    def _cambiar_vista(self, indice: int) -> None:
        self._stack.setCurrentIndex(indice)
        self._refrescar_vista_actual()

    def _refrescar_vista_actual(self) -> None:
        self._stack.currentWidget().refrescar()

    def showEvent(self, event):
        super().showEvent(event)
        self._refrescar_vista_actual()
