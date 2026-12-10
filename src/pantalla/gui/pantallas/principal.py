"""
Pantalla principal: el semáforo. Lee `db/registro.db` por polling:

  1. Si Datos paciente o Equipos no están confirmados todavía ->
     "Configuracion incompleta", listando qué falta.
  2. Si no, toma la última fila de `eventos`:
       - si es una predicción válida (0/1/2): muestra el nivel 
         correspondiente, y si hay alguna alarma la muestra en el banner.
       - si no es una predicción válida: busca la última predicción
         válida anterior. Si pasaron menos de 5 minutos desde ella,
         muestra ese nivel con la alarma vigente. Si pasaron 5 minutos o
         más sin ninguna predicción válida, pantalla gris "Sin datos"
         con la última alarma registrada en ese tramo (el mensaje ya
         trae todas las causas vigentes a ese momento, no hace falta
         juntar varias).

El contador "tiempo desde la última actualización" se mide con `t_boot()`.

Al dar de alta a un paciente (ver `datos_paciente.py`), se publica por
MQTT (retenido) el `id` de la última fila de `eventos` en ese momento;
`filas_desde_alta` usa esa marca para que nada de antes de esa alta
vuelva a mostrarse.

Layout: una columna angosta con el contador y la
leyenda y a la derecha el panel
grande de color con el nivel/alarma/causas.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .. import base_datos
from ..estilos import (
    COLOR_ALARMA_BORDE, COLOR_ALARMA_FONDO, COLOR_ALARMA_TEXTO, COLOR_ERROR,
    COLOR_SIN_DATOS, COLOR_TEXTO_SOBRE_PANEL, NIVELES,
)
from .texto_largo import EtiquetaTocable, truncar

# `mqtt_pub` vive en src/, tres niveles arriba de este archivo
# (src/pantalla/gui/pantallas/).
_SRC = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_SRC))
from mqtt_pub import RUTA_CONFIG, cargar_config  # noqa: E402


def _periodo_modelo_s() -> float:
    """Cadencia real con la que se publican la predicción y las
    advertencias del modelo (ver `modelo: periodo_s` en config.yaml /
    `--periodo-modelo` de buffer.py) -- no la de las alarmas de
    equipo/EEG, que se publican aparte (ver `_periodo_s`). Si
    config.yaml no esta disponible o no tiene la seccion `modelo`, se
    asume 1.0 s en vez de reventar la pantalla por esto."""
    try:
        cfg_modelo = cargar_config(RUTA_CONFIG).get("modelo") or {}
        return float(cfg_modelo.get("periodo_s", 1.0))
    except Exception:
        return 1.0


def _periodo_s() -> float:
    """Cadencia real del buffer de 10 s (ver `buffer: periodo_s` en
    config.yaml / `--periodo` de buffer.py) -- la de las alarmas de
    equipo/EEG, que se publican cada ciclo, no la del modelo (ver
    `_periodo_modelo_s`). Mismo fallback que esa: 1.0 s si config.yaml
    no esta disponible o no tiene la seccion `buffer`."""
    try:
        cfg_buffer = cargar_config(RUTA_CONFIG).get("buffer") or {}
        return float(cfg_buffer.get("periodo_s", 1.0))
    except Exception:
        return 1.0


def _ventana_sin_datos_s_config() -> float:
    """Umbral configurable (ver `pantalla: ventana_sin_datos_s` en
    config.yaml) de segundos sin ninguna predicción válida antes de
    pasar a la pantalla gris "Sin datos". 300 s (5 min) si config.yaml
    no está disponible o no tiene la sección `pantalla` -- mismo
    fallback que `_periodo_modelo_s`/`_periodo_s`."""
    try:
        cfg_pantalla = cargar_config(RUTA_CONFIG).get("pantalla") or {}
        return float(cfg_pantalla.get("ventana_sin_datos_s", 300.0))
    except Exception:
        return 300.0


_VENTANA_SIN_DATOS_S_DEFECTO = _ventana_sin_datos_s_config()
_PERIODO_MODELO_S = _periodo_modelo_s()
_PERIODO_S = _periodo_s()

# Si el despliegue cambia la cadencia del modelo (`--periodo-modelo`) a
# algo mas lento que `pantalla: ventana_sin_datos_s`, ese valor deja de
# tener sentido (la pantalla alarmaria "sin datos" aunque todo funcione
# bien): en ese caso se usa 2 veces la cadencia real del modelo en vez
# del valor configurado.
VENTANA_SIN_DATOS_S = (
    _VENTANA_SIN_DATOS_S_DEFECTO
    if _VENTANA_SIN_DATOS_S_DEFECTO >= _PERIODO_MODELO_S
    else 2.0 * _PERIODO_MODELO_S
)
PERIODO_REFRESCO_MS = 1000


def _formatear_mmss(segundos: float) -> str:
    segundos = max(0, int(segundos))
    m, s = divmod(segundos, 60)
    if m >= 100:
        h, m = divmod(m, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def filas_del_boot_actual(filas, ahora: float):
    """`filas` viene de mas nueva a mas antigua (por id). Si hubo un reinicio
    puede originarse un reinicio de `t_boot` (el reloj vuelve a 0), por lo cual
    tales filas no son comparables con el t_boot del `ahora`. Esta función descarta
    las filas de un boot anterior, y devuelve solo las del boot actual.
    Compartida por las pantallas de Historico (tabla y curva) para que
    usen exactamente el mismo criterio de corte."""
    vigentes = []
    t_boot_anterior = None
    for fila in filas:
        if t_boot_anterior is not None and fila["t_boot"] > t_boot_anterior:
            break
        if ahora < fila["t_boot"]:
            break
        vigentes.append(fila)
        t_boot_anterior = fila["t_boot"]
    return vigentes


def filas_desde_alta(filas, marca_alta: int):
    """`filas`: filas de `eventos` (en cualquier orden). Descarta las
    que quedaron de antes de la última alta de paciente (`id <=
    marca_alta`); `marca_alta == 0` (nunca hubo alta) no descarta nada."""
    return [f for f in filas if f["id"] > marca_alta]


class _Leyenda(QWidget):
    """Estática: los 4 estados posibles del semáforo, siempre visibles."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        titulo = QLabel("Leyenda:")
        titulo.setStyleSheet("background: transparent; font-weight: bold;")
        layout.addWidget(titulo)

        filas = [(color, nombre) for _, (nombre, color) in sorted(NIVELES.items())]
        filas.append((COLOR_SIN_DATOS, "Sin datos."))
        for color, texto in filas:
            layout.addWidget(self._fila(color, texto))
        layout.addStretch()

    @staticmethod
    def _fila(color: str, texto: str) -> QWidget:
        fila = QWidget()
        h = QHBoxLayout(fila)
        h.setContentsMargins(0, 2, 0, 2)
        cuadro = QLabel("")
        cuadro.setFixedSize(22, 22)
        cuadro.setStyleSheet(f"background-color: {color}; border: 1px solid #777; border-radius: 3px;")
        etiqueta = QLabel(texto)
        etiqueta.setStyleSheet("background: transparent;")
        etiqueta.setWordWrap(True)
        h.addWidget(cuadro)
        h.addWidget(etiqueta, stretch=1)
        return fila


class PantallaPrincipal(QWidget):
    """`configuracion_lista` lo decide quien la contiene (ventana
    principal), según si ya hay paciente + equipos confirmados."""

    def __init__(self, ruta_db: Path, t_boot_actual, marca_alta_actual=lambda: 0, parent=None):
        super().__init__(parent)
        self._ruta_db = ruta_db
        self._t_boot_actual = t_boot_actual   # función, para poder testear con un reloj falso
        self._marca_alta_actual = marca_alta_actual   # función -> id de la última alta (0 si nunca hubo)
        self._configuracion_lista = False
        self._faltantes: List[str] = []

        # -- columna angosta: contador + leyenda, siempre visible -------
        self.etiqueta_contador_titulo = QLabel("Tiempo desde la última\nactualización:")
        self.etiqueta_contador_titulo.setStyleSheet("background: transparent;")
        self.etiqueta_contador_titulo.setWordWrap(True)
        self.etiqueta_contador_valor = QLabel("--:--")
        self.etiqueta_contador_valor.setStyleSheet(
            "background-color: white; color: #16213E; border: 1px solid #999;"
            " border-radius: 4px; padding: 6px; font-size: 14pt; font-weight: bold;"
        )
        self.etiqueta_contador_valor.setAlignment(Qt.AlignmentFlag.AlignCenter)

        columna_info = QVBoxLayout()
        columna_info.addWidget(self.etiqueta_contador_titulo)
        columna_info.addWidget(self.etiqueta_contador_valor)
        columna_info.addSpacing(20)
        columna_info.addWidget(_Leyenda())
        columna_info.addStretch()
        contenedor_info = QWidget()
        contenedor_info.setFixedWidth(170)
        contenedor_info.setLayout(columna_info)

        # -- panel grande de color: banner + nivel/causas ----------------
        self.panel = QWidget()
        self.panel.setObjectName("panelSemaforo")
        # `EtiquetaTocable`: el mensaje de alarma viene de `buffer.py` y
        # puede concatenar varias causas; se trunca para no poder
        # desbordar el panel, y el texto completo queda a un toque.
        self.etiqueta_banner = EtiquetaTocable()
        self.etiqueta_banner.setMaximumHeight(90)
        self.etiqueta_banner.hide()
        self.etiqueta_principal = QLabel("")
        self.etiqueta_principal.setWordWrap(True)
        self.etiqueta_principal.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.etiqueta_detalle = QLabel("")
        self.etiqueta_detalle.setWordWrap(True)
        self.etiqueta_detalle.setMaximumHeight(160)

        layout_panel = QVBoxLayout(self.panel)
        layout_panel.addWidget(self.etiqueta_banner)
        layout_panel.addStretch()
        layout_panel.addWidget(self.etiqueta_principal)
        layout_panel.addWidget(self.etiqueta_detalle)
        layout_panel.addStretch()

        layout = QHBoxLayout(self)
        layout.addWidget(contenedor_info)
        layout.addWidget(self.panel, stretch=1)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refrescar)
        self._timer.start(PERIODO_REFRESCO_MS)

    def set_configuracion_lista(self, lista: bool, faltantes: List[str]) -> None:
        self._configuracion_lista = lista
        self._faltantes = faltantes
        self.refrescar()

    def refrescar(self) -> None:
        ahora = self._t_boot_actual()
        marca_alta = self._marca_alta_actual()
        prediccion = base_datos.ultima_prediccion_valida(self._ruta_db)
        if prediccion is not None and (self._antes_de_reinicio(prediccion, ahora) or prediccion["id"] <= marca_alta):
            # Esta prediccion quedo guardada en un boot anterior (t_boot ya
            # no es comparable con `ahora`), o es de antes de la ultima
            # alta de paciente: no vale como "vigente".
            prediccion = None
        self._actualizar_contador(prediccion, ahora)

        if not self._configuracion_lista:
            self._mostrar_incompleta()
            return

        ultima = base_datos.ultima_fila(self._ruta_db)
        if ultima is not None and ultima["id"] <= marca_alta:
            ultima = None
        if ultima is None:
            self._mostrar_sin_datos(None, sin_historial=True)
            return

        if (ultima["dispositivo"] == "modelo" and ultima["tipo"] == "prediccion"
                and not self._antes_de_reinicio(ultima, ahora)):
            self._mostrar_nivel(ultima, ultima)
            return

        if prediccion is not None and (ahora - prediccion["t_boot"]) < VENTANA_SIN_DATOS_S:
            self._mostrar_nivel(prediccion, ultima)
            return

        desde = prediccion["t_boot"] if prediccion is not None else max(0.0, ahora - VENTANA_SIN_DATOS_S)
        desde = max(desde, ahora - VENTANA_SIN_DATOS_S)
        # `t_boot <= ahora` descarta alarmas de un boot anterior; `id >
        # marca_alta`, las de antes de la ultima alta de paciente.
        alarma = base_datos.ultima_alarma(self._ruta_db, desde, ahora, marca_alta)
        causa = None
        if alarma is not None:
            causa = f"{alarma['dispositivo']}: {alarma['mensaje']}" if alarma["dispositivo"] else alarma["mensaje"]
        minutos = int((ahora - prediccion["t_boot"]) // 60) if prediccion is not None else None
        self._mostrar_sin_datos(causa, minutos)

    def _actualizar_contador(self, prediccion, ahora: float) -> None:
        if prediccion is None:
            self.etiqueta_contador_valor.setText("--:--")
            return
        self.etiqueta_contador_valor.setText(_formatear_mmss(ahora - prediccion["t_boot"]))

    @staticmethod
    def _antes_de_reinicio(fila, ahora: float) -> bool:
        """True si `fila` quedo guardada en un boot anterior: su `t_boot`
        ya no es comparable con el `ahora` de esta sesion (el reloj
        volvio a partir de 0 con el reinicio)."""
        return ahora < fila["t_boot"]

    # -- estados visuales ------------------------------------------------
    def _mostrar_incompleta(self) -> None:
        # Selector `QWidget#panelSemaforo`, no una hoja de estilo "plana": sin
        # selector, Qt aplica el borde también a los QLabel hijos (el título,
        # los detalles), no solo al contorno del panel.
        self.panel.setStyleSheet(
            f"QWidget#panelSemaforo {{ background-color: {COLOR_SIN_DATOS}; border: 3px solid {COLOR_ERROR}; }}")
        self._ocultar_banner()
        self.etiqueta_principal.setText("Configuración incompleta")
        self.etiqueta_principal.setStyleSheet(
            f"background: transparent; font-size: 18pt; font-weight: bold; color: {COLOR_TEXTO_SOBRE_PANEL};")
        items = "".join(f"<li><b>{f}</b></li>" for f in self._faltantes)
        self.etiqueta_detalle.setStyleSheet(f"background: transparent; color: {COLOR_TEXTO_SOBRE_PANEL};")
        self.etiqueta_detalle.setText(f"<p>Por favor seleccione:</p><ul>{items}</ul>")

    def _mostrar_nivel(self, fila, ultimo_evento) -> None:
        nivel = int(fila["mensaje"])
        nombre, color = NIVELES.get(nivel, ("Desconocido", COLOR_SIN_DATOS))
        self.panel.setStyleSheet(f"QWidget#panelSemaforo {{ background-color: {color}; border: 3px solid {color}; }}")
        self.etiqueta_principal.setStyleSheet(
            f"background: transparent; font-size: 20pt; font-weight: bold; color: {COLOR_TEXTO_SOBRE_PANEL};")
        self.etiqueta_principal.setText(f"Nivel de sedación:\n{nombre}")
        self.etiqueta_detalle.setText("")

        if ultimo_evento is not None and ultimo_evento["nivel"] == "WARNING":
            # Si viene sin dispositivo (alarma de varias causas
            # concatenadas), el mensaje ya trae el prefijo armado a mano
            # -- no se le pone uno encima.
            texto = (f"{ultimo_evento['dispositivo']}: {ultimo_evento['mensaje']}"
                     if ultimo_evento["dispositivo"] else ultimo_evento["mensaje"])
            self._mostrar_banner(f"⚠ {texto}")
        else:
            self._ocultar_banner()

    def _mostrar_sin_datos(self, causa: Optional[str], minutos: Optional[int] = None, sin_historial: bool = False) -> None:
        self.panel.setStyleSheet(
            f"QWidget#panelSemaforo {{ background-color: {COLOR_SIN_DATOS}; border: 3px solid #7A7A7A; }}")
        self._ocultar_banner()
        self.etiqueta_principal.setStyleSheet(
            f"background: transparent; font-size: 20pt; font-weight: bold; color: {COLOR_TEXTO_SOBRE_PANEL};")
        # "⚠" y no el emoji de campana: el emoji necesita una fuente de
        # emoji a color que la Raspberry no tiene instalada -- se veía
        # como un cuadrado vacío. "⚠" es el mismo símbolo que ya se usa
        # en el banner de alarma, que sí se ve bien con la fuente del kiosko.
        self.etiqueta_principal.setText("⚠\nNivel de sedación:\nSin datos")
        self.etiqueta_detalle.setStyleSheet(f"background: transparent; color: {COLOR_TEXTO_SOBRE_PANEL};")
        if sin_historial:
            self.etiqueta_detalle.setText("Todavía no hay ninguna lectura válida.")
            return
        # `minutos`: tiempo real desde la última predicción válida, no un
        # "5 minutos" fijo -- si ya pasaron 20, eso es lo que tiene que
        # decir, para que el operador no subestime cuánto lleva sin dato.
        intro = (f"<p>No fue posible determinar el nivel de sedación en los últimos {minutos} minutos.</p>"
                 if minutos is not None else "<p>No fue posible determinar el nivel de sedación.</p>")
        # Truncado por la misma razón que `etiqueta_banner`: el mensaje
        # viene de `buffer.py` y puede ser largo.
        texto_causa = truncar(causa) if causa else "Causa desconocida"
        self.etiqueta_detalle.setText(intro + f"<p><b>Última alarma registrada:</b> {texto_causa}</p>")

    # -- banner de alarma (tarjeta gris con borde amarillo) --
    def _mostrar_banner(self, texto: str) -> None:
        self.etiqueta_banner.setStyleSheet(
            f"background-color: {COLOR_ALARMA_FONDO}; color: {COLOR_ALARMA_TEXTO};"
            f" border: 2px solid {COLOR_ALARMA_BORDE}; border-radius: 4px; padding: 6px;"
        )
        self.etiqueta_banner.set_texto(texto)
        self.etiqueta_banner.show()

    def _ocultar_banner(self) -> None:
        self.etiqueta_banner.set_texto("")
        self.etiqueta_banner.hide()
