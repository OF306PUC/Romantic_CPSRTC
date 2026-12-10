"""
Vista "Línea de tiempo" del Histórico: la misma información que la tabla de
niveles (una predicción válida del modelo por punto), como bloques de
color a todo el alto de su banda (Ligero/Moderado/Profundo).

Reglas de dibujo:
  - Predicción vigente: bloque sólido del color de su nivel.
  - Alarma SIN predicción: bloque gris en
    la fila del último nivel válido antes de ella.
  - Alarmas grises contiguas que suman 5 min o más: en vez del
    bloque gris en una sola fila, se muestra una franja que cruza las
    tres bandas con el aviso "Sin datos".
  - Sin predicción y sin alarma: el hueco queda vacío.

Ventana fija de 15 minutos; para ver historia mas atrás hay una barra
deslizante.

Nota sobre TOLERANCIA_S / TOLERANCIA_ALARMA_S: ni las predicciones ni
las alarmas llegan exactamente cada `--periodo-modelo` / `--periodo`
segundos -- medido en datos reales (bajo la cadencia por defecto,
~1 Hz), el intervalo entre muestras consecutivas varía entre ~0.6 y
~1.4 s (jitter normal del pipeline). Por eso cada punto se extiende
hasta el siguiente punto real de su mismo tipo, pero nunca más de su
tolerancia -- una para predicciones, otra para alarmas, porque se
publican a cadencias distintas (ver `Pipeline.paso()` en buffer.py).
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QScrollBar, QVBoxLayout, QWidget

from .. import base_datos
from ..estilos import (
    COLOR_ALARMA_BLOQUE, COLOR_FONDO, COLOR_SIN_DATOS, COLOR_TARJETA_BORDE, COLOR_TEXTO_BASE, NIVELES, TAM_TABLA,
)
from .principal import (
    VENTANA_SIN_DATOS_S, _PERIODO_MODELO_S, _PERIODO_S, _formatear_mmss, filas_del_boot_actual, filas_desde_alta,
)

# Margen fijo para el jitter real entre muestras (nunca es exactamente
# periodico); independiente de la cadencia. Las tolerancias en si deben
# escalar con la cadencia real de lo que extienden -- si no, un bloque
# deja de extenderse mucho antes de que llegue el siguiente dato real
# del mismo tipo, cuando la cadencia es mas lenta que ~1 Hz. Dos
# tolerancias porque predicciones y alarmas se publican por separado,
# a cadencias independientes (ver `Pipeline.paso()` en buffer.py):
#   - TOLERANCIA_S: bloques de prediccion, escala con la cadencia del
#     modelo (_PERIODO_MODELO_S, config.yaml `modelo: periodo_s`).
#   - TOLERANCIA_ALARMA_S: bloques de alarma, escala con la cadencia
#     del buffer de 10 s (_PERIODO_S, config.yaml `buffer: periodo_s`).
_MARGEN_JITTER_S = 2.0
TOLERANCIA_S = _PERIODO_MODELO_S + _MARGEN_JITTER_S
TOLERANCIA_ALARMA_S = _PERIODO_S + _MARGEN_JITTER_S

VENTANA_S = 10 * 60.0  # fija en 10 minutos

_ORDEN_NIVELES = [2, 1, 0]  # Ligero (nivel 2) arriba, Profundo (nivel 0) abajo

MARGEN_IZQ = 90
MARGEN_SUP = 10
MARGEN_INF = 24


def _fundir_contiguos(segmentos: List[Tuple[float, float, int]]) -> List[Tuple[float, float, int]]:
    """Junta en uno solo los tramos consecutivos del mismo nivel."""
    if not segmentos:
        return []
    segmentos = sorted(segmentos)
    fundidos = [list(segmentos[0])]
    for desde, hasta, nivel in segmentos[1:]:
        ultimo = fundidos[-1]
        if nivel == ultimo[2] and abs(desde - ultimo[1]) < 1e-6:
            ultimo[1] = hasta
        else:
            fundidos.append([desde, hasta, nivel])
    return [tuple(s) for s in fundidos]


def _extender(tiempos: List[float], ahora: float, tolerancia_s: float) -> List[float]:
    """Para cada tiempo en `tiempos` (ordenados), hasta dónde se
    extiende su bloque: hasta el siguiente tiempo real, o hasta
    `tolerancia_s` después de sí mismo -- lo que ocurra primero."""
    hastas = []
    for i, t in enumerate(tiempos):
        fin_natural = tiempos[i + 1] if i + 1 < len(tiempos) else ahora
        hastas.append(min(fin_natural, t + tolerancia_s, ahora))
    return hastas


def _bloques(puntos: List[Tuple[float, int]], ahora: float) -> List[Tuple[float, float, int]]:
    """`puntos`: (t_boot, nivel), de más vieja a más nueva. Los tramos contiguos
      del mismo nivel se funden en uno."""
    tiempos = [t for t, _ in puntos]
    hastas = _extender(tiempos, ahora, TOLERANCIA_S)
    crudos = [(t, h, nivel) for (t, nivel), h in zip(puntos, hastas) if h > t]
    return _fundir_contiguos(crudos)


def _restar_intervalos(intervalo: Tuple[float, float], cubrir: List[Tuple[float, float]]
                        ) -> List[Tuple[float, float]]:
    """`intervalo` menos las partes que caen dentro de alguno de
    `cubrir` (lista de (desde, hasta))."""
    restantes = [intervalo]
    for c, d in cubrir:
        nuevos = []
        for a, b in restantes:
            if d <= a or c >= b:
                nuevos.append((a, b))
                continue
            if c > a:
                nuevos.append((a, c))
            if d < b:
                nuevos.append((d, b))
        restantes = nuevos
    return restantes


def _ultimo_nivel_antes(bloques_prediccion: List[Tuple[float, float, int]], t: float) -> Optional[int]:
    """El nivel de la última predicción."""
    candidato = None
    for desde, hasta, nivel in bloques_prediccion:
        if hasta <= t + 1e-6:
            candidato = nivel
        elif desde > t:
            break
    return candidato


def _clasificar_alarmas(alarmas: List[float], bloques_prediccion: List[Tuple[float, float, int]], ahora: float
                         ) -> Tuple[List[Tuple[float, float, int]], List[Tuple[float, float]]]:
    """Separa las alarmas sin predicción simultánea en dos grupos:
      - tramos grises (desde, hasta, nivel): se dibujan en la fila de
        `nivel`.
      - tramos "Sin datos" (desde, hasta): cruzan las tres bandas.
        "Sin datos" solo aparece creciendo hacia adelante una vez
        pasado el minuto 5 de alarmas de "Sin predicción".
    """
    cubiertos = [(b[0], b[1]) for b in bloques_prediccion]
    hastas = _extender(alarmas, ahora, TOLERANCIA_ALARMA_S)
    crudos = []
    for t, hasta in zip(alarmas, hastas):
        if hasta <= t:
            continue
        for x, y in _restar_intervalos((t, hasta), cubiertos):
            nivel = _ultimo_nivel_antes(bloques_prediccion, x)
            if nivel is not None:
                crudos.append((x, y, nivel))
    fundidos = _fundir_contiguos(crudos)

    cortos: List[Tuple[float, float, int]] = []
    sin_datos: List[Tuple[float, float]] = []
    for desde, hasta, nivel in fundidos:
        if hasta - desde < VENTANA_SIN_DATOS_S:
            cortos.append((desde, hasta, nivel))
        else:
            corte = desde + VENTANA_SIN_DATOS_S
            cortos.append((desde, corte, nivel))
            sin_datos.append((corte, hasta))
    return cortos, sin_datos


def _recortar(segmentos, desde: float, hasta: float):
    """Recorta a la ventana visible [desde, hasta]."""
    recortados = []
    for s in segmentos:
        a, b = s[0], s[1]
        a2, b2 = max(a, desde), min(b, hasta)
        if b2 > a2:
            recortados.append((a2, b2) + tuple(s[2:]))
    return recortados


class _LienzoCurva(QWidget):

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(220)
        self._bloques_pred: List[Tuple[float, float, int]] = []
        self._bloques_alarma: List[Tuple[float, float, int]] = []
        self._bloques_sin_datos: List[Tuple[float, float]] = []
        self._ventana_desde = 0.0
        self._ventana_hasta = VENTANA_S
        self._ahora_real = 0.0
        self._al_arrastrar: Optional[Callable[[float], None]] = None
        self._arrastre_activo = False
        self._x_arrastre_anterior = 0.0
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def conectar_arrastre(self, callback: Callable[[float], None]) -> None:
        """`callback` recibe cuánto debe cambiar `ventana_desde`, en
        segundos (ya con el signo correcto: arrastrar hacia la derecha
        retrocede en el tiempo, como un carrete)."""
        self._al_arrastrar = callback

    def mousePressEvent(self, event) -> None:
        self._arrastre_activo = True
        self._x_arrastre_anterior = event.position().x()
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:
        if not self._arrastre_activo:
            return
        x = event.position().x()
        dx = x - self._x_arrastre_anterior
        self._x_arrastre_anterior = x
        if self._al_arrastrar is not None and dx != 0:
            ancho = max(1.0, self.width() - MARGEN_IZQ - 12)
            duracion = self._ventana_hasta - self._ventana_desde
            self._al_arrastrar(-dx / ancho * duracion)

    def mouseReleaseEvent(self, event) -> None:
        self._arrastre_activo = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def actualizar(self, bloques_pred, bloques_alarma, bloques_sin_datos,
                    ventana_desde: float, ventana_hasta: float, ahora_real: float) -> None:
        self._bloques_pred = bloques_pred
        self._bloques_alarma = bloques_alarma
        self._bloques_sin_datos = bloques_sin_datos
        self._ventana_desde = ventana_desde
        self._ventana_hasta = ventana_hasta
        self._ahora_real = ahora_real
        self.update()

    def _x(self, t_boot: float, ancho: float) -> float:
        frac = (t_boot - self._ventana_desde) / (self._ventana_hasta - self._ventana_desde)
        return MARGEN_IZQ + frac * ancho

    def paintEvent(self, event) -> None:
        pintor = QPainter(self)
        # Antialiasing ON: a 15 min de ventana en una pantalla de ~800px, muchos
        # bloques son mas angostos que 1 pixel. Sin antialiasing, Qt redondea esa
        # geometria sub-pixel al pixel mas cercano, y como la ventana se desliza en
        # vivo, ese redondeo provoca saltos al refrescar la vista.
        pintor.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        alto_total = self.height()
        ancho = max(1.0, self.width() - MARGEN_IZQ - 12)
        alto = max(1.0, alto_total - MARGEN_SUP - MARGEN_INF)
        alto_banda = alto / len(_ORDEN_NIVELES)

        pintor.fillRect(self.rect(), QColor(COLOR_FONDO)) 

        fuente_banda = QFont()
        fuente_banda.setPointSize(max(8, TAM_TABLA - 3))
        fuente_banda.setBold(True)
        pintor.setFont(fuente_banda)

        def y_de_nivel(nivel: int) -> float:
            i = _ORDEN_NIVELES.index(nivel)
            return MARGEN_SUP + i * alto_banda

        for nivel in _ORDEN_NIVELES:
            nombre, color_hex = NIVELES[nivel]
            y0 = y_de_nivel(nivel)
            color = QColor(color_hex)
            color.setAlpha(45)
            pintor.fillRect(MARGEN_IZQ, int(y0), int(ancho), int(alto_banda) + 1, color)
            pintor.setPen(QColor(COLOR_TEXTO_BASE))
            pintor.drawText(
                4, int(y0), MARGEN_IZQ - 10, int(alto_banda),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                nombre.split("/")[0],
            )

        for t_desde, t_hasta, nivel in self._bloques_pred:
            x0, x1 = self._x(t_desde, ancho), self._x(t_hasta, ancho)
            y0 = y_de_nivel(nivel)
            _, color_hex = NIVELES[nivel]
            pintor.fillRect(QRectF(QPointF(x0, y0), QPointF(x1, y0 + alto_banda)), QColor(color_hex))

        color_alarma = QColor(COLOR_ALARMA_BLOQUE)
        for t_desde, t_hasta, nivel in self._bloques_alarma:
            x0, x1 = self._x(t_desde, ancho), self._x(t_hasta, ancho)
            y0 = y_de_nivel(nivel)
            pintor.fillRect(QRectF(QPointF(x0, y0), QPointF(x1, y0 + alto_banda)), color_alarma)

        color_sin_datos = QColor(COLOR_SIN_DATOS)
        fuente_sin_datos = QFont()
        fuente_sin_datos.setPointSize(max(8, TAM_TABLA - 2))
        for t_desde, t_hasta in self._bloques_sin_datos:
            x0, x1 = self._x(t_desde, ancho), self._x(t_hasta, ancho)
            rect = QRectF(QPointF(x0, MARGEN_SUP), QPointF(x1, MARGEN_SUP + alto))
            pintor.fillRect(rect, color_sin_datos)
            if x1 - x0 > 30:
                pintor.setFont(fuente_sin_datos)
                pintor.setPen(QColor("#2A2A2A"))
                pintor.drawText(rect, Qt.AlignmentFlag.AlignCenter, "\U0001F514\nSin datos")

        pintor.setPen(QColor(COLOR_TARJETA_BORDE))
        pintor.drawRect(MARGEN_IZQ, MARGEN_SUP, int(ancho), int(alto))
        for i in range(1, len(_ORDEN_NIVELES)):
            y = MARGEN_SUP + i * alto_banda
            pintor.drawLine(QPointF(MARGEN_IZQ, y), QPointF(MARGEN_IZQ + ancho, y))

        fuente_eje = QFont()
        fuente_eje.setPointSize(max(8, TAM_TABLA - 4))
        pintor.setFont(fuente_eje)
        pintor.setPen(QColor(COLOR_TEXTO_BASE))
        duracion = self._ventana_hasta - self._ventana_desde
        ancho_etiqueta = 80
        for frac_tiempo in (0.0, 0.5, 1.0):
            t = self._ventana_desde + frac_tiempo * duracion
            x = self._x(t, ancho)
            hace = self._ahora_real - t  # respecto al "ahora" real, no al borde de la ventana
            texto_etiqueta = "ahora" if hace < 0.5 else f"-{_formatear_mmss(hace)}"
            # Centrada en `x`, pero sin salirse nunca del widget (el borde
            # derecho, si no, queda cortado por el límite del recuadro).
            x_etiqueta = max(0, min(x - ancho_etiqueta / 2, self.width() - ancho_etiqueta))
            pintor.drawText(
                int(x_etiqueta), alto_total - MARGEN_INF + 2, ancho_etiqueta, MARGEN_INF,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, texto_etiqueta,
            )


class VistaCurvaNiveles(QWidget):
    """Lee la base de datos, arma los bloques y maneja la barra de
    desplazamiento. Expone `refrescar()`, igual que las vistas de
    tabla, para que `PantallaHistorico` las trate todas por igual."""

    def __init__(self, ruta_db: Path, obtener_ahora: Callable[[], float],
                 obtener_marca_alta: Callable[[], int] = lambda: 0, parent=None):
        super().__init__(parent)
        self._ruta_db = ruta_db
        self._ahora = obtener_ahora
        self._marca_alta = obtener_marca_alta
        self._siguiendo_ahora = True
        self._valor_barra_fijo = 0.0  # usado solo cuando no se sigue "ahora"

        self._lienzo = _LienzoCurva()

        self._barra = QScrollBar(Qt.Orientation.Horizontal)
        self._barra.setMinimum(0)
        self._barra.setMaximum(0)
        self._barra.setPageStep(int(VENTANA_S))
        self._barra.sliderMoved.connect(self._al_mover_barra)
        self._lienzo.conectar_arrastre(self._al_arrastrar_lienzo)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._lienzo, stretch=1)
        layout.addWidget(self._barra)

    def _al_arrastrar_lienzo(self, delta_ventana_desde_s: float) -> None:
        """Arrastrar la curva misma cambia la ventana igual que mover
        la barra."""
        ahora = self._ahora()
        maximo = self._barra.maximum()
        hasta_actual = ahora if self._siguiendo_ahora else ahora - (maximo - self._valor_barra_fijo)
        nuevo_hasta = hasta_actual + delta_ventana_desde_s
        valor = maximo - (ahora - nuevo_hasta)
        valor = max(0.0, min(float(maximo), valor))
        self._valor_barra_fijo = valor
        self._siguiendo_ahora = valor >= maximo
        self.refrescar()

    def _al_mover_barra(self, valor: int) -> None:
        if valor >= self._barra.maximum():
            self._siguiendo_ahora = True
        else:
            self._siguiendo_ahora = False
            self._valor_barra_fijo = float(valor)
        self.refrescar()

    def refrescar(self) -> None:
        ahora = self._ahora()

        filas = base_datos.eventos_recientes(self._ruta_db)
        filas = filas_del_boot_actual(filas, ahora)
        filas = filas_desde_alta(filas, self._marca_alta())
        filas = list(reversed(filas))  # de más vieja a más nueva

        puntos: List[Tuple[float, int]] = []
        alarmas: List[float] = []
        t_min_historia = ahora
        for fila in filas:
            t_min_historia = min(t_min_historia, fila["t_boot"])
            if fila["nivel"] == "WARNING":
                alarmas.append(fila["t_boot"])
                continue
            if fila["dispositivo"] != "modelo" or fila["tipo"] != "prediccion":
                continue
            try:
                nivel = int(fila["mensaje"])
            except (TypeError, ValueError):
                continue
            if nivel in NIVELES:
                puntos.append((fila["t_boot"], nivel))

        bloques_pred_totales = _bloques(puntos, ahora)
        bloques_alarma_totales, bloques_sin_datos_totales = _clasificar_alarmas(alarmas, bloques_pred_totales, ahora)

        rango_total = max(VENTANA_S, ahora - t_min_historia)
        maximo = max(0, int(rango_total - VENTANA_S))
        self._barra.blockSignals(True)
        self._barra.setMaximum(maximo)
        if self._siguiendo_ahora:
            self._barra.setValue(maximo)
            ventana_hasta = ahora
        else:
            valor = min(self._valor_barra_fijo, maximo)
            self._barra.setValue(int(valor))
            ventana_hasta = ahora - (maximo - valor)
        self._barra.blockSignals(False)

        ventana_desde = ventana_hasta - VENTANA_S

        bloques_pred = _recortar(bloques_pred_totales, ventana_desde, ventana_hasta)
        bloques_alarma_ = _recortar(bloques_alarma_totales, ventana_desde, ventana_hasta)
        bloques_sin_datos_ = _recortar(bloques_sin_datos_totales, ventana_desde, ventana_hasta)
        self._lienzo.actualizar(bloques_pred, bloques_alarma_, bloques_sin_datos_, ventana_desde, ventana_hasta, ahora)

    def showEvent(self, event):
        super().showEvent(event)
        self.refrescar()
