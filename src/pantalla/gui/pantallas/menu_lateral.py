"""Menú lateral persistente: Home / Datos paciente / Equipos / Histórico, con un
"!" cuando hay algo pendiente o con problemas en esa sección."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget


class BotonMenu(QPushButton):
    def __init__(self, texto: str, parent=None):
        super().__init__(texto, parent)
        self.setMinimumHeight(64)
        self.setCheckable(True)
        # padding horizontal reducido: con la letra mas grande, el
        # padding global (pensado para botones de ancho libre) hacia
        # que el texto no cupiera en el ancho fijo del menu lateral.
        self.setStyleSheet("padding: 10px 4px;")
        self._alerta = False

    def set_alerta(self, hay_alerta: bool) -> None:
        if hay_alerta == self._alerta:
            return
        self._alerta = hay_alerta
        base = self.text().split(" !")[0]
        self.setText(f"{base} !" if hay_alerta else base)


class MenuLateral(QWidget):
    seccion_elegida = Signal(str)   # "principal" | "paciente" | "equipos" | "historico"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(155)

        self.boton_home = BotonMenu("Home")
        self.boton_paciente = BotonMenu("Datos\npaciente")
        self.boton_equipos = BotonMenu("Equipos")
        self.boton_historico = BotonMenu("Histórico")

        self._botones = {
            "principal": self.boton_home,
            "paciente": self.boton_paciente,
            "equipos": self.boton_equipos,
            "historico": self.boton_historico,
        }
        for clave, boton in self._botones.items():
            boton.clicked.connect(lambda _=False, c=clave: self._elegir(c))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 16, 8, 16)
        layout.addWidget(self.boton_home)
        layout.addSpacing(24)
        layout.addWidget(self.boton_paciente)
        layout.addSpacing(24)
        layout.addWidget(self.boton_equipos)
        layout.addStretch()
        layout.addWidget(self.boton_historico)

    def _elegir(self, clave: str) -> None:
        self.marcar_activo(clave)
        self.seccion_elegida.emit(clave)

    def marcar_activo(self, clave: str) -> None:
        """Marca visualmente qué botón corresponde a `clave`, sin emitir
        `seccion_elegida` -- para usarlo también al navegar a una sección
        por código (ej. "Home" al abrir la app) y no solo al hacer click
        en el menú."""
        for otra_clave, boton in self._botones.items():
            boton.setChecked(otra_clave == clave)
            boton.setObjectName("botonMenuActivo" if otra_clave == clave else "")
            boton.style().unpolish(boton)
            boton.style().polish(boton)

    def set_alerta(self, seccion: str, hay_alerta: bool) -> None:
        if seccion in self._botones:
            self._botones[seccion].set_alerta(hay_alerta)
