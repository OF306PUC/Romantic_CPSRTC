"""
Pantalla "Datos paciente", con sus dos sub-vistas (mismo patrón que
"Equipos", ver pantallas/equipos.py):

  * Estado: lo que se ve siempre que se entra desde el menú. Muestra
    edad/sexo/IMC ya confirmados.
    "Cambiar datos" lleva al formulario de edición; volver a la
    pantalla principal es siempre por el menú lateral (ver
    menu_lateral.py).
    "Dar de alta" (con confirmación) limpia el dato del paciente.
  * Edición: el formulario con los selectores de edad/sexo/IMC.
    "Confirmar" publica el dato y vuelve a la vista de estado.

Edad e IMC son selectores de pasos discretos (`_SelectorNumerico`).
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMessageBox, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from ..estilos import COLOR_HEADER, COLOR_SIN_ASIGNAR, COLOR_TARJETA_BORDE, COLOR_TARJETA_FONDO, COLOR_TEXTO_BASE

SEXOS = ("Femenino", "Masculino")

EDAD_MINIMA = 0
EDAD_MAXIMA = 120
EDAD_PASO = 1
EDAD_DEFECTO = 50

IMC_MINIMO = 8.0
IMC_MAXIMO = 100.0
IMC_PASO = 0.1
IMC_DEFECTO = 25.0


class _SelectorSexo(QWidget):
    """Dos botones grandes, uno por sexo, bien separados entre sí: mas
    fácil de diferenciar y de tocar que un desplegable angosto (ver
    `QPushButton#botonSexo` en estilos.py)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._botones = {}

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        for i, sexo in enumerate(SEXOS):
            if i:
                layout.addSpacing(30)
            boton = QPushButton(sexo)
            boton.setObjectName("botonSexo")
            boton.setCheckable(True)
            boton.clicked.connect(lambda _=False, s=sexo: self.elegir(s))
            self._botones[sexo] = boton
            layout.addWidget(boton, stretch=1)
        self.elegir(SEXOS[0])

    def elegir(self, sexo: str) -> None:
        for s, boton in self._botones.items():
            boton.setChecked(s == sexo)

    def sexo_elegido(self) -> str:
        for s, boton in self._botones.items():
            if boton.isChecked():
                return s
        return SEXOS[0]


class _SelectorNumerico(QWidget):
    """Selector de un valor numérico por pasos discretos."""

    valor_cambiado = Signal(object)   # int o float, según `decimales`

    def __init__(self, minimo: float, maximo: float, paso: float, valor_inicial: float,
                 decimales: int = 0, sufijo: str = "", parent=None):
        super().__init__(parent)
        self._minimo = minimo
        self._maximo = maximo
        self._paso = paso
        self._decimales = decimales
        self._sufijo = sufijo
        self._valor = valor_inicial

        self.boton_menos = QPushButton("−")   # signo menos
        self.boton_mas = QPushButton("+")
        for boton in (self.boton_menos, self.boton_mas):
            boton.setObjectName("botonStepper")
        self.boton_menos.clicked.connect(lambda: self._cambiar(-self._paso))
        self.boton_mas.clicked.connect(lambda: self._cambiar(self._paso))

        self.etiqueta_valor = QLabel()
        self.etiqueta_valor.setObjectName("etiquetaValorStepper")
        self.etiqueta_valor.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.etiqueta_valor.setMinimumWidth(130)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.boton_menos)
        layout.addWidget(self.etiqueta_valor, stretch=1)
        layout.addWidget(self.boton_mas)

        self._refrescar()

    def _cambiar(self, delta: float) -> None:
        self.set_valor(self._valor + delta)
        self.valor_cambiado.emit(self.valor())

    def _refrescar(self) -> None:
        texto = f"{self._valor:.{self._decimales}f}" if self._decimales else str(int(round(self._valor)))
        if self._sufijo:
            texto = f"{texto} {self._sufijo}"
        self.etiqueta_valor.setText(texto)
        self.boton_menos.setEnabled(self._valor > self._minimo + 1e-9)
        self.boton_mas.setEnabled(self._valor < self._maximo - 1e-9)

    def valor(self):
        return round(self._valor, self._decimales) if self._decimales else int(round(self._valor))

    def set_valor(self, valor: float) -> None:
        self._valor = max(self._minimo, min(self._maximo, valor))
        self._refrescar()


class _VistaEstadoPaciente(QWidget):
    cambiar_datos = Signal()
    dar_de_alta = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)

        self.etiqueta_titulo = QLabel("Datos del paciente")
        self.etiqueta_titulo.setStyleSheet(
            f"background: transparent; font-weight: bold; font-size: 14pt; color: {COLOR_HEADER};"
        )
        self.etiqueta_edad = QLabel("No asignado")
        self.etiqueta_sexo = QLabel("No asignado")
        self.etiqueta_imc = QLabel("No asignado")
        for etiqueta in (self.etiqueta_edad, self.etiqueta_sexo, self.etiqueta_imc):
            etiqueta.setStyleSheet(self._estilo_tarjeta(COLOR_TEXTO_BASE))

        layout = QVBoxLayout(self)
        layout.addWidget(self.etiqueta_titulo)
        layout.addSpacing(16)
        layout.addWidget(self._fila("Edad", self.etiqueta_edad))
        layout.addSpacing(10)
        layout.addWidget(self._fila("Sexo", self.etiqueta_sexo))
        layout.addSpacing(10)
        layout.addWidget(self._fila("IMC", self.etiqueta_imc))
        layout.addStretch()

        boton_alta = QPushButton("Dar de alta")
        boton_alta.setObjectName("botonAccion")
        boton_cambiar = QPushButton("Cambiar datos")
        boton_cambiar.setObjectName("botonAccion")
        boton_alta.clicked.connect(self._confirmar_alta)
        boton_cambiar.clicked.connect(self.cambiar_datos.emit)

        fila_botones = QHBoxLayout()
        fila_botones.addWidget(boton_alta)
        fila_botones.addStretch()
        fila_botones.addWidget(boton_cambiar)
        layout.addLayout(fila_botones)

    def _confirmar_alta(self) -> None:
        """Pide confirmación antes de dar de alta."""
        cuadro = QMessageBox(self)
        cuadro.setWindowTitle("Dar de alta")
        cuadro.setText("¿Confirma el alta del paciente actual?")
        cuadro.setInformativeText("Se va a borrar el dato de edad, sexo e IMC mostrado.")
        boton_cancelar = cuadro.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        boton_confirmar = cuadro.addButton("Dar de alta", QMessageBox.ButtonRole.DestructiveRole)
        cuadro.setDefaultButton(boton_cancelar)  
        cuadro.exec()
        if cuadro.clickedButton() is boton_confirmar:
            self.dar_de_alta.emit()

    @staticmethod
    def _estilo_tarjeta(color_texto: str) -> str:
        return (
            f"background-color: {COLOR_TARJETA_FONDO}; color: {color_texto};"
            f" border: 1px solid {COLOR_TARJETA_BORDE}; border-radius: 4px;"
            " padding: 12px; font-size: 16pt;"
        )

    @staticmethod
    def _fila(etiqueta: str, campo: QWidget) -> QWidget:
        fila = QWidget()
        h = QHBoxLayout(fila)
        h.setContentsMargins(0, 0, 0, 0)
        titulo = QLabel(etiqueta)
        titulo.setFixedWidth(95)
        titulo.setStyleSheet("background: transparent; font-weight: bold; font-size: 15pt;")
        h.addWidget(titulo)
        h.addWidget(campo, stretch=1)
        return fila

    def actualizar(self, edad: Optional[int], sexo: Optional[str], imc: Optional[float]) -> None:
        if edad is None and sexo is None and imc is None:
            for etiqueta in (self.etiqueta_edad, self.etiqueta_sexo, self.etiqueta_imc):
                etiqueta.setText("No asignado")
                etiqueta.setStyleSheet(self._estilo_tarjeta(COLOR_SIN_ASIGNAR))
            return
        self.etiqueta_edad.setText(f"{edad} años" if edad is not None else "No asignado")
        self.etiqueta_sexo.setText(sexo or "No asignado")
        self.etiqueta_imc.setText(f"{imc:.1f} kg/m2" if imc is not None else "No asignado")
        for etiqueta in (self.etiqueta_edad, self.etiqueta_sexo, self.etiqueta_imc):
            etiqueta.setStyleSheet(self._estilo_tarjeta(COLOR_TEXTO_BASE))


class _VistaEdicionPaciente(QWidget):
    confirmado = Signal(int, str, float)   # edad, sexo, imc

    def __init__(self, parent=None):
        super().__init__(parent)

        self.selector_edad = _SelectorNumerico(
            EDAD_MINIMA, EDAD_MAXIMA, EDAD_PASO, EDAD_DEFECTO, decimales=0, sufijo="años",
        )

        self.selector_sexo = _SelectorSexo()

        self.selector_imc = _SelectorNumerico(
            IMC_MINIMO, IMC_MAXIMO, IMC_PASO, IMC_DEFECTO, decimales=1, sufijo="kg/m2",
        )

        layout = QVBoxLayout(self)
        layout.addWidget(self._fila("Edad", self.selector_edad))
        layout.addSpacing(10)
        layout.addWidget(self._fila("Sexo", self.selector_sexo))
        layout.addSpacing(10)
        layout.addWidget(self._fila("IMC", self.selector_imc))
        layout.addStretch()

        boton_confirmar = QPushButton("Confirmar")
        boton_confirmar.setObjectName("botonAccion")
        boton_confirmar.clicked.connect(self._confirmar)

        fila_boton = QHBoxLayout()
        fila_boton.addStretch()
        fila_boton.addWidget(boton_confirmar)
        layout.addLayout(fila_boton)

    @staticmethod
    def _fila(etiqueta: str, campo: QWidget) -> QWidget:
        fila = QWidget()
        h = QHBoxLayout(fila)
        titulo = QLabel(etiqueta)
        titulo.setFixedWidth(95)
        titulo.setStyleSheet("background: transparent; font-weight: bold; font-size: 15pt;")
        h.addWidget(titulo)
        h.addWidget(campo, stretch=1)
        return fila

    def precargar(self, edad: Optional[int], sexo: Optional[str], imc: Optional[float]) -> None:
        self.selector_edad.set_valor(edad if edad is not None else EDAD_DEFECTO)
        self.selector_sexo.elegir(sexo if sexo in SEXOS else SEXOS[0])
        self.selector_imc.set_valor(imc if imc is not None else IMC_DEFECTO)

    def _confirmar(self) -> None:
        self.confirmado.emit(self.selector_edad.valor(), self.selector_sexo.sexo_elegido(), self.selector_imc.valor())


class PantallaDatosPaciente(QWidget):
    """Contenedor de las dos sub-vistas. `confirmado` se emite cuando el
    usuario confirma un dato nuevo del formulario; `dado_de_alta`,
    cuando se confirma el alta (el dato del paciente ya se limpió)."""

    confirmado = Signal(int, str, float)   # edad, sexo, imc
    dado_de_alta = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.vista_estado = _VistaEstadoPaciente()
        self.vista_edicion = _VistaEdicionPaciente()
        self._ultimo: Optional[tuple] = None

        self._stack = QStackedWidget()
        self._stack.addWidget(self.vista_estado)
        self._stack.addWidget(self.vista_edicion)

        layout = QVBoxLayout(self)
        layout.addWidget(self._stack)

        self.vista_estado.cambiar_datos.connect(self._mostrar_edicion)
        self.vista_estado.dar_de_alta.connect(self._dar_de_alta)
        self.vista_edicion.confirmado.connect(self._confirmar)

    def _mostrar_edicion(self) -> None:
        if self._ultimo is not None:
            self.vista_edicion.precargar(*self._ultimo)
        self._stack.setCurrentWidget(self.vista_edicion)

    def _confirmar(self, edad: int, sexo: str, imc: float) -> None:
        self.confirmado.emit(edad, sexo, imc)
        self.cargar(edad, sexo, imc)
        self._stack.setCurrentWidget(self.vista_estado)

    def cargar(self, edad: Optional[int], sexo: Optional[str], imc: Optional[float]) -> None:
        """Precarga la vista de estado con el último dato confirmado -- 
        o "No asignado" si se inicializa el equipo por primera vez."""
        self._ultimo = (edad, sexo, imc)
        self.vista_estado.actualizar(edad, sexo, imc)

    def mostrar_estado(self) -> None:
        self._stack.setCurrentWidget(self.vista_estado)

    def _dar_de_alta(self) -> None:
        self.cargar(None, None, None)
        self.dado_de_alta.emit()
