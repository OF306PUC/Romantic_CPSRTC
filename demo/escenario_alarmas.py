"""
Demo "en vivo" pensada para probar la visualización de alarmas (banner
sobre el nivel, pantalla "Sin datos", y las vistas de Histórico/Alarmas)
con la variedad real de mensajes que arma `buffer.py`: equipo sin datos
en alguna(s) variable(s), EEG desconectado/corrupto/con artefacto,
ráfagas de varias alarmas casi juntas, y un mensaje largo combinando
varias causas a la vez (para probar el truncado + "tocar para ver
completo" del histórico y del banner).

    docker compose up -d mqtt    # si el broker no está arriba
    python -m demo.escenario_alarmas
    # en otra terminal, apenas el script lo indique:
    python -m src.pantalla.gui.app --ruta-db demo/db/registro_demo.db

Dura ~3 minutos en total; el script va imprimiendo qué esperar ver en
pantalla en cada tramo, para no tener que adivinar el momento justo.
Antes de la parte "en vivo" deja además un tramo ya armado "hacia
atrás" (como `historico_completo` de `escenarios.py`): al abrir la GUI
se ve de entrada la pantalla gris "Sin datos" (con la última alarma de
ese tramo) para no tener que esperar los 5 minutos reales que toma
llegar a ese estado desde cero.

Mientras dura cada alarma, el script la vuelve a insertar cada ~1 s (en
vez de insertarla una sola vez y quedarse en silencio): así el pipeline
real nunca deja de escribir un evento por ciclo (predicción o alarma),
y la Línea de tiempo no muestra huecos en blanco que no representan
nada real -- un hueco en blanco ahí sólo debería verse si de verdad no
llegó ni una predicción ni una alarma en ese tramo (p. ej. el pipeline
completo caído).

Los mensajes usan los mismos nombres clínicos y tipos de causa que
`buffer.py` arma de verdad (`NOMBRES_CLINICOS`, `CANALES_EEG_CLINICO`,
`ARTIFACT_TYPES`), y el mismo formato de fila (`dispositivo=""`,
`tipo="alarma"`, varias causas unidas con " | ") -- no son alarmas
inventadas para la demo, sino las mismas que vendrían del pipeline real
ante esas condiciones."""
from __future__ import annotations

import random
import sqlite3
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import List

_RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RAIZ / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from mqtt_pub import RUTA_CONFIG, cargar_config, datos_broker  # noqa: E402
from reloj import fecha_de_boot, t_boot  # noqa: E402

from escenarios import EQUIPOS_CONECTADOS, PACIENTE_DEMO, JITTER_MAX_S, JITTER_MIN_S  # noqa: E402
from generar_escenario import (  # noqa: E402
    RUTA_DB_DEMO, TOPICO_CONFIG_EQUIPOS, TOPICO_DEMOGRAFICA, TOPICO_ESTATUS_EQUIPOS,
    _armar_base, _publicar,
)

rng = random.Random()


def _anunciar(mensaje: str) -> None:
    print(f"\n[{time.strftime('%H:%M:%S')}] {mensaje}")


def _insertar_prediccion(con: sqlite3.Connection, boot, t: float, nivel: int) -> None:
    fecha = (boot + timedelta(seconds=t)).isoformat(timespec="seconds")
    con.execute(
        "INSERT INTO eventos (t_boot, fecha, nivel, origen, dispositivo, tipo, mensaje)"
        " VALUES (?, ?, 'INFO', 'modelo', 'modelo', 'prediccion', ?)",
        (t, fecha, str(nivel)),
    )
    con.commit()


def _insertar_alarma(con: sqlite3.Connection, boot, t: float, causas: List[str]) -> None:
    """Misma forma que `Pipeline.paso()` en `buffer.py`: `dispositivo=""`,
    `tipo="alarma"`, el mensaje ya trae el o los prefijos "Equipo: "
    armados a mano, unidos con " | " si hay más de una causa a la vez."""
    fecha = (boot + timedelta(seconds=t)).isoformat(timespec="seconds")
    con.execute(
        "INSERT INTO eventos (t_boot, fecha, nivel, origen, dispositivo, tipo, mensaje)"
        " VALUES (?, ?, 'WARNING', 'buffer', '', 'alarma', ?)",
        (t, fecha, " | ".join(causas)),
    )
    con.commit()


def _emitir_nivel(con: sqlite3.Connection, boot, nivel: int, duracion_s: float) -> None:
    """Predicciones válidas cada ~1 s (con jitter real) durante
    `duracion_s`: "todo bien", limpia cualquier alarma anterior del
    panel principal."""
    fin = time.monotonic() + duracion_s
    while time.monotonic() < fin:
        _insertar_prediccion(con, boot, t_boot(), nivel)
        time.sleep(rng.uniform(JITTER_MIN_S, JITTER_MAX_S))


def _mantener_alarma(con: sqlite3.Connection, boot, causas: List[str], duracion_s: float) -> None:
    """La(s) misma(s) causa(s) cada ~1 s (con jitter real) durante
    `duracion_s`, en vez de insertarla una sola vez y quedarse en
    silencio: el pipeline real nunca deja de escribir un evento por
    ciclo mientras la condición siga, así que la Línea de tiempo no
    debería mostrar un hueco en blanco mientras dura la alarma."""
    fin = time.monotonic() + duracion_s
    while time.monotonic() < fin:
        _insertar_alarma(con, boot, t_boot(), causas)
        time.sleep(rng.uniform(JITTER_MIN_S, JITTER_MAX_S))


def main() -> int:
    ahora = t_boot()
    boot = fecha_de_boot()

    # -- tramo ya armado "hacia atrás": para que la pantalla ya arranque
    # en "Sin datos" sin tener que esperar los 5 minutos reales. --------
    eventos_iniciales = [
        {"t_boot": ahora - 1200.0, "nivel": "INFO", "origen": "modelo", "dispositivo": "modelo",
         "tipo": "prediccion", "mensaje": "1"},
        {"t_boot": ahora - 30.0, "nivel": "WARNING", "origen": "buffer", "dispositivo": "", "tipo": "alarma",
         "mensaje": "EEG: canal 1 desconectado (sin datos) | Ventilador: Frecuencia respiratoria no entrega datos"},
    ]
    _armar_base(eventos_iniciales)
    print(f"Base de demo lista: {RUTA_DB_DEMO}")

    broker = datos_broker(cargar_config(RUTA_CONFIG))
    _publicar(TOPICO_DEMOGRAFICA, {"t_boot": ahora - 1800, **PACIENTE_DEMO}, broker)
    _publicar(TOPICO_CONFIG_EQUIPOS, EQUIPOS_CONECTADOS["config"], broker)
    _publicar(TOPICO_ESTATUS_EQUIPOS, EQUIPOS_CONECTADOS["estatus"], broker)

    _anunciar(
        "Abrí la GUI AHORA, apuntada a este escenario:\n"
        "    python -m src.pantalla.gui.app --ruta-db demo/db/registro_demo.db\n"
        "Deberías ver el panel gris 'Sin datos', diciendo que pasaron ~20 minutos desde la\n"
        "última predicción válida, y como última alarma registrada la línea del EEG + Ventilador\n"
        "de más arriba. Tenés 10 s antes de que el escenario empiece a avanzar en vivo."
    )
    time.sleep(10)

    con = sqlite3.connect(RUTA_DB_DEMO)
    try:
        _anunciar("Recuperación: nivel Intermedia (verde), sin alarma, por 15 s.")
        _emitir_nivel(con, boot, 1, 15)

        _anunciar(
            "Alarma simple de un sensor del Monitor ('SpO2 no entrega datos'): debería verse\n"
            "como banner amarillo SOBRE el nivel Intermedia (no pantalla gris, porque la\n"
            "última predicción válida sigue reciente). Dura 12 s."
        )
        _mantener_alarma(con, boot, ["Monitor: SpO2 no entrega datos"], 12)

        _anunciar("Recuperación: nivel Intermedia, sin alarma, por 10 s.")
        _emitir_nivel(con, boot, 1, 10)

        _anunciar(
            "Alarma EEG combinada (dos causas en el mismo chequeo): un canal desconectado y el\n"
            "otro con artefacto. Dura 12 s."
        )
        _mantener_alarma(con, boot, [
            "EEG: canal 1 desconectado (sin datos), artefacto en canal 2 (peak_diff_gt_50uV)",
        ], 12)

        _anunciar("Recuperación y cambio de nivel: Agitada (naranja), sin alarma, por 12 s.")
        _emitir_nivel(con, boot, 2, 12)

        _anunciar(
            "Equipo con TODAS sus variables en NaN (el mensaje lista las variables,\n"
            "sin asumir la causa). Dura 12 s."
        )
        _mantener_alarma(con, boot, [
            "Monitor: SpO2, Frecuencia cardiaca, Presion arterial sistolica, "
            "Presion arterial diastolica no entrega datos",
        ], 12)

        _anunciar("Recuperación: nivel Profunda (celeste), sin alarma, por 12 s.")
        _emitir_nivel(con, boot, 0, 12)

        _anunciar(
            "Desconexión puntual del EEG (sin tocar la selección ni 'equipos/configuracion' --\n"
            "distinto del caso 'Buscando...': acá el equipo sigue asignado, solo deja de\n"
            "responder un rato): andá a Equipos y mirá la tarjeta de EEG pasar sola a\n"
            "'Desconectado' y, a los ~14 s, volver sola a 'Conectado'."
        )
        estatus_eeg_caido = dict(EQUIPOS_CONECTADOS["estatus"])
        estatus_eeg_caido["bis_vista"] = 0
        _publicar(TOPICO_ESTATUS_EQUIPOS, estatus_eeg_caido, broker)
        _mantener_alarma(con, boot, [
            "EEG: canal 1 desconectado (sin datos), canal 2 desconectado (sin datos)",
        ], 14)
        _publicar(TOPICO_ESTATUS_EQUIPOS, EQUIPOS_CONECTADOS["estatus"], broker)
        _anunciar("EEG reconectado solo. Recuperación: nivel Profunda (celeste), por 10 s.")
        _emitir_nivel(con, boot, 0, 10)

        _anunciar(
            "RÁFAGA: 5 alarmas casi juntas (como llegan de verdad cuando fallan varios\n"
            "chequeos seguidos). En el panel principal debería verse solo la ÚLTIMA. Andá\n"
            "después a Histórico > Alarmas: ahí sí deberían aparecer las 5 filas."
        )
        for causas in (
            ["Monitor: Frecuencia cardiaca no entrega datos"],
            ["Ventilador: Frecuencia respiratoria no entrega datos"],
            ["EEG: canal 1 con datos corruptos (NaN)"],
            ["Monitor: SpO2, Presion arterial sistolica no entrega datos",
             "Ventilador: Frecuencia respiratoria no entrega datos"],
            ["Modelo: QC_REVIEW: Advertencia de prueba del adaptador dummy (t=123 s)."],
        ):
            _insertar_alarma(con, boot, t_boot(), causas)
            time.sleep(rng.uniform(0.4, 0.9))
        _mantener_alarma(con, boot, ["Modelo: QC_REVIEW: Advertencia de prueba del adaptador dummy (t=123 s)."], 10)

        _anunciar(
            "Mensaje largo (varias causas de varios equipos a la vez, mucho más de lo que\n"
            "entra en una línea): en el panel principal y en Histórico debería verse truncado\n"
            "con '…', y tocarlo tiene que mostrar el texto completo. Dura 15 s -- aprovechá\n"
            "de tocarlo en ambas pantallas."
        )
        _mantener_alarma(con, boot, [
            "Monitor: SpO2, Frecuencia cardiaca, Presion arterial sistolica, "
            "Presion arterial diastolica no entrega datos",
            "Ventilador: Frecuencia respiratoria no entrega datos",
            "EEG: canal 1 desconectado (sin datos), artefacto en canal 2 (flat_run_gt_300ms)",
            "Modelo: QC_REVIEW: Advertencia de prueba del adaptador dummy (t=200 s).",
        ], 15)

        _anunciar("Recuperación final: nivel Intermedia (verde), sin alarma, por 15 s. Fin de la demo.")
        _emitir_nivel(con, boot, 1, 15)

        _anunciar("Listo. Ctrl+C para cortar, o dejalo: se queda en este último nivel.")
        while True:
            time.sleep(rng.uniform(JITTER_MIN_S, JITTER_MAX_S))
            _insertar_prediccion(con, boot, t_boot(), 1)
    except KeyboardInterrupt:
        print("\nDetenido.")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
