"""
Utilidad compartida para mensajes de largo variable (alarmas armadas en
`buffer.py` concatenando varias causas, ver `NOMBRES_CLINICOS`): se
truncan a `LARGO_MAXIMO` caracteres para que nunca puedan forzar un
layout a crecer más de lo que cabe en pantalla (kiosko 800x480), y el
texto completo queda siempre disponible: en la tabla de histórico, y en
el panel principal, al tocar el mensaje truncado.
"""
from __future__ import annotations

from PySide6.QtWidgets import QLabel, QMessageBox

LARGO_MAXIMO = 160


def truncar(texto: str, largo_maximo: int = LARGO_MAXIMO) -> str:
    texto = texto or ""
    if len(texto) <= largo_maximo:
        return texto
    return texto[:largo_maximo].rstrip() + "…"


class EtiquetaTocable(QLabel):
    """QLabel para un mensaje que puede venir muy largo: muestra una
    versión truncada (con "…") y, si de verdad se truncó, al tocarla
    aparece el texto completo en un diálogo. Si el texto entra entero,
    tocarla no hace nada."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._texto_completo = ""
        self.setWordWrap(True)

    def set_texto(self, texto: str) -> None:
        self._texto_completo = texto or ""
        self.setText(truncar(self._texto_completo))

    def mousePressEvent(self, event) -> None:
        if self._texto_completo and self._texto_completo != self.text():
            QMessageBox.information(self, "Mensaje completo", self._texto_completo)
        super().mousePressEvent(event)
