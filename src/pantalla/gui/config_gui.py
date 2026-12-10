"""
Catálogo de equipos que ofrece la pantalla "Equipos", y configuraciones
preferenciales por sede.

Esto es DISTINTO de `devices` en config.yaml: config.yaml es la fuente de
verdad de lo que el pipeline sabe adquirir de verdad. Acá se listan
también los equipos que todavía no tienen driver/sonda implementada
(Puritan Bennett, Spacelabs Xprezzon), para dejar el layout final ya
armado, pero deshabilitados (no seleccionables) hasta que
`gestor.py`/config.yaml los reconozcan. Cuando se implementen, basta con
poner `habilitado=True` acá (y agregar el equipo real en el resto del
pipeline).

`clave` es la misma clave de `devices` en config.yaml / de
`comando/seleccion_equipos` -- así se puede armar directamente la
selección que espera `gestor/gestor.py`. Para EEG, Bis-Vista y
BIS-Advance comparten el mismo driver y protocolo (`src/eeg/bis.py`),
pero son dos equipos: se seleccionan, detectan y publican por
separado (`clave="bis_vista"` / `clave="bis_advance"`, cada una con su
propia entrada en `devices` de config.yaml). El driver recibe cuál de
las dos le tocó vía `equipos/configuracion` y de ahí deriva el flag
`--monitor vista|advance`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass(frozen=True)
class OpcionEquipo:
    clave: str              # lo que se publica en comando/seleccion_equipos
    nombre: str              # lo que ve el operador, ej. "Maquet\nServo-i"
    habilitado: bool = True
    id_opcion: str = field(default="")   # identificador único del botón en la grilla

    def __post_init__(self) -> None:
        if not self.id_opcion:
            object.__setattr__(self, "id_opcion", self.clave)


# rol -> lista de opciones, en el orden en que se muestran las columnas/filas.
CATALOGO: Dict[str, List[OpcionEquipo]] = {
    "monitor": [
        OpcionEquipo("intellivue", "Philips\nIntelliVue", habilitado=True),
        OpcionEquipo("spacelabs", "Spacelabs\nXprezzon", habilitado=False),
    ],
    "ventilador": [
        OpcionEquipo("servo_i", "Maquet\nServo-i", habilitado=True),
        OpcionEquipo("puritan_bennett", "Puritan\nBennett\n980/840", habilitado=False),
    ],
    "eeg": [
        OpcionEquipo("bis_vista", "Bis-Vista", habilitado=True),
        OpcionEquipo("bis_advance", "BIS-Advance", habilitado=True),
    ],
}

ROLES = ("monitor", "ventilador", "eeg")
NOMBRES_ROL = {"monitor": "Monitor", "ventilador": "Ventilador", "eeg": "EEG"}

# Configuraciones preferenciales por sede: rol -> id_opcion de la grilla
CONFIG_PREFERENCIAL: Dict[str, Dict[str, str]] = {
    "marcoleta": {"monitor": "intellivue", "ventilador": "servo_i", "eeg": "bis_vista"},
    "sotero": {"monitor": "spacelabs", "ventilador": "puritan_bennett", "eeg": "bis_vista"},
}

# Por el momento solo se implementa la sede Marcoleta: la sede Sotero del
# Rio queda oculta de la grilla de seleccion (sin sacar sus equipos de
# CATALOGO ni tocar CONFIG_PREFERENCIAL de arriba), para poder mostrarla
# de nuevo el dia que se agregue esa sede con solo sacarla de este set.
SEDES_OCULTAS = {"sotero"}

# clave de OpcionEquipo -> sede a la que pertenece en exclusiva. Un
# equipo que usan varias sedes (como el EEG, bis_vista/bis_advance) no
# aparece aca y nunca se oculta por sede.
CLAVE_SEDE_EXCLUSIVA: Dict[str, str] = {
    "spacelabs": "sotero",
    "puritan_bennett": "sotero",
}


def opciones_visibles(rol: str) -> List[OpcionEquipo]:
    """`CATALOGO[rol]` filtrado: sin las opciones de una sede listada en
    `SEDES_OCULTAS`. No elimina nada de `CATALOGO`, solo decide que se
    muestra en la pantalla de seleccion."""
    return [
        opcion for opcion in CATALOGO.get(rol, [])
        if CLAVE_SEDE_EXCLUSIVA.get(opcion.clave) not in SEDES_OCULTAS
    ]


def nombre_equipo(rol: str, clave: Optional[str]) -> str:
    """Nombre para mostrar de `clave` dentro de `rol`, o 'No asignado'."""
    if not clave:
        return "No asignado"
    for opcion in CATALOGO.get(rol, []):
        if opcion.clave == clave:
            return opcion.nombre.replace("\n", " ")
    return clave


def equipo_habilitado(rol: str, clave: str) -> bool:
    for opcion in CATALOGO.get(rol, []):
        if opcion.clave == clave:
            return opcion.habilitado
    return False


def id_opcion_por_clave(rol: str, clave: Optional[str]) -> Optional[str]:
    """La opción de `rol` cuya `clave` coincide (para precargar la grilla
    de selección a partir de una `clave` ya confirmada, ej. al volver a
    abrir "Cambiar configuración")."""
    if not clave:
        return None
    for opcion in CATALOGO.get(rol, []):
        if opcion.clave == clave:
            return opcion.id_opcion
    return None
