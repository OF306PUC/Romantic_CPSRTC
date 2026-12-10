"""
Lectura de `db/registro.db` para la GUI. Es un consumidor más: nunca
escribe (el único escritor es `registro/registro.py`, ver su docstring).
Se abre en modo read-only.

Columnas de `eventos` (ver `registro/registro.py`):
    id, t_boot, fecha, nivel, origen, dispositivo, tipo, mensaje

"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import List, Optional


def _conectar(ruta_db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{Path(ruta_db).as_posix()}?mode=ro", uri=True, timeout=2.0, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


def existe_base(ruta_db: Path) -> bool:
    return Path(ruta_db).exists()


def ultima_fila(ruta_db: Path) -> Optional[sqlite3.Row]:
    """La fila más reciente de `eventos`, sea predicción o alarma."""
    if not existe_base(ruta_db):
        return None
    with _conectar(ruta_db) as con:
        return con.execute("SELECT * FROM eventos ORDER BY id DESC LIMIT 1").fetchone()


def ultima_prediccion_valida(ruta_db: Path) -> Optional[sqlite3.Row]:
    """La predicción válida (0/1/2) más reciente."""
    if not existe_base(ruta_db):
        return None
    with _conectar(ruta_db) as con:
        return con.execute(
            "SELECT * FROM eventos WHERE dispositivo = 'modelo' AND tipo = 'prediccion' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()


def ultima_alarma(ruta_db: Path, t_boot_desde: float, t_boot_hasta: float, id_desde: int) -> Optional[sqlite3.Row]:
    """La alarma (`nivel='WARNING'`) más reciente con `t_boot_desde <
    t_boot <= t_boot_hasta` e `id > id_desde` (del paciente actual, de
    este boot). None si no hay ninguna en ese rango.

    Se usa una sola alarma (la última) y no todas las del tramo: los
    mensajes ya vienen armados por dispositivo con todas las causas
    vigentes a ese momento (ver `buffer.py`), así que la más reciente ya
    es el diagnóstico completo."""
    if not existe_base(ruta_db):
        return None
    with _conectar(ruta_db) as con:
        return con.execute(
            "SELECT * FROM eventos WHERE nivel = 'WARNING' AND t_boot > ? AND t_boot <= ? "
            "AND id > ? ORDER BY id DESC LIMIT 1",
            (t_boot_desde, t_boot_hasta, id_desde),
        ).fetchone()


def eventos_recientes(ruta_db: Path, limite: int = 2000) -> List[sqlite3.Row]:
    """Las últimas `limite` filas de `eventos`, de más nueva a más
    antigua -- para la pantalla de Histórico."""
    if not existe_base(ruta_db):
        return []
    with _conectar(ruta_db) as con:
        return con.execute(
            "SELECT * FROM eventos ORDER BY id DESC LIMIT ?", (limite,)
        ).fetchall()
