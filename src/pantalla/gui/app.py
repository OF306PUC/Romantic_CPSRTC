"""
Punto de entrada de la GUI.

    python -m src.pantalla.gui.app              # ventana normal (desarrollo)
    python -m src.pantalla.gui.app --kiosko      # pantalla completa sin bordes (Raspberry)
    python -m src.pantalla.gui.app --ruta-db demo/db/registro_demo.db   # ver una base aparte (demos)

Se corre en el HOST de la Raspberry, solo
necesita: (1) el archivo `db/registro.db` en disco (ya montado del
contenedor `registro` al host vía `./db:/app/db`) y (2) el puerto MQTT
publicado (`1883:1883`) para conectarse a `localhost`. Ver
`GUI_README.md` para el detalle de cómo desplegarla como servicio
systemd. `--ruta-db` es solo para grabar demos con datos armados a mano
(ver `demo/`): apunta la GUI a otra base sin tocar `db/registro.db`.
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from .estilos import ALTO_PANTALLA, ANCHO_PANTALLA, QSS_GLOBAL
from .ventana_principal import RUTA_DB_DEFECTO, VentanaPrincipal


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="GUI del semáforo de sedación ROMANTIC.")
    p.add_argument("--kiosko", action="store_true", help="Pantalla completa, sin bordes de ventana.")
    p.add_argument("--ruta-db", type=Path, default=RUTA_DB_DEFECTO,
                    help="Base de eventos a leer (por defecto, db/registro.db del repo).")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    app = QApplication(sys.argv[:1])
    app.setStyleSheet(QSS_GLOBAL)

    ventana = VentanaPrincipal(ruta_db=args.ruta_db)
    if args.kiosko:
        # Tamaño fijo (no solo `resize`, que es apenas un valor inicial):
        # ningún widget interno -- ni un mensaje de alarma más largo de
        # lo esperado -- puede pedirle más espacio a la ventana y
        # empujar el resto de la pantalla (p. ej. el menú lateral) fuera
        # del área visible del panel de 7".
        ventana.setFixedSize(ANCHO_PANTALLA, ALTO_PANTALLA)
        ventana.setWindowFlags(ventana.windowFlags() | Qt.WindowType.FramelessWindowHint)
        ventana.showFullScreen()
    else:
        ventana.resize(ANCHO_PANTALLA, ALTO_PANTALLA)
        ventana.show()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
