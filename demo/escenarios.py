"""
Datos sintéticos para grabar demos de la GUI, sin pasar por los
simuladores/MQTT del pipeline real: la predicción random de
`buffer.py --simular` cambia sola y al azar, así que no sirve para
mostrar un nivel fijo o armar 15-20 minutos de histórico con una forma
elegida de antemano.

Cada escenario es una función que recibe `ahora` (el `t_boot()` del
momento en que se genera -- no un valor fijo, para que todo quede
anclado "hace N segundos/minutos" desde el instante real en que se corre
la demo) y devuelve:

    eventos:  filas a insertar en la base de eventos (ver registro.py).
    paciente: dict para `data/demografica`, o None para no tocar lo que
              ya hubiera publicado.
    config:   dict para `equipos/configuracion` -- lo que publicaría el
              gestor real una vez que encuentra cada equipo.
    estatus:  dict para `estatus/equipos` ({clave: 1|0}).

Usar el escenario "reset" entre una demo y otra para no arrastrar el
paciente/equipos del escenario anterior (son datos retenidos).
"""
from __future__ import annotations

import random
from typing import Any, Callable, Dict, List

Evento = Dict[str, Any]

JITTER_MIN_S = 0.6  # igual al jitter real medido entre muestras (~1 Hz, ver curva_niveles.py)
JITTER_MAX_S = 1.4

PACIENTE_DEMO = {"edad": 68, "sexo": "Masculino", "imc": 26.4}

EQUIPOS_CONECTADOS: Dict[str, Any] = {
    "config": {
        "monitor": {"equipo": "intellivue"},
        "ventilador": {"equipo": "servo_i"},
        "eeg": {"equipo": "bis_vista"},
    },
    "estatus": {"intellivue": 1, "servo_i": 1, "bis_vista": 1},
}


def _prediccion(ahora: float, hace_s: float, nivel: int) -> Evento:
    return {"t_boot": ahora - hace_s, "nivel": "INFO", "origen": "modelo",
            "dispositivo": "modelo", "tipo": "prediccion", "mensaje": str(nivel)}


def _alarma(ahora: float, hace_s: float, dispositivo: str, mensaje: str) -> Evento:
    return {"t_boot": ahora - hace_s, "nivel": "WARNING", "origen": dispositivo,
            "dispositivo": dispositivo, "tipo": "estado", "mensaje": mensaje}


def _paciente(ahora: float) -> Dict[str, Any]:
    return {"t_boot": ahora - 600, **PACIENTE_DEMO}


def _nivel_base(nivel: int) -> Callable[[float], Dict[str, Any]]:
    def armar(ahora: float) -> Dict[str, Any]:
        return {
            "eventos": [_prediccion(ahora, 5.0, nivel)],
            "paciente": _paciente(ahora),
            **EQUIPOS_CONECTADOS,
        }
    return armar


def _sin_actualizacion(hace_s_prediccion: float) -> Callable[[float], Dict[str, Any]]:
    def armar(ahora: float) -> Dict[str, Any]:
        return {
            "eventos": [
                _prediccion(ahora, hace_s_prediccion, 1),
                _alarma(ahora, 5.0, "eeg", "Sin datos del EEG"),
            ],
            "paciente": _paciente(ahora),
            **EQUIPOS_CONECTADOS,
        }
    return armar


def _desconexion_equipo(ahora: float) -> Dict[str, Any]:
    estatus = dict(EQUIPOS_CONECTADOS["estatus"])
    estatus["bis_vista"] = 0
    return {
        "eventos": [
            _prediccion(ahora, 400.0, 1),
            _alarma(ahora, 8.0, "eeg", "Equipo EEG desconectado"),
        ],
        "paciente": _paciente(ahora),
        "config": EQUIPOS_CONECTADOS["config"],
        "estatus": estatus,
    }


def _serie(ahora: float, hace_desde: float, hace_hasta: float, rng: random.Random,
           armar_fila: Callable[[float], Evento]) -> List[Evento]:
    """Una fila por cada ~1 s (con el mismo jitter 0.6-1.4 s real, ver
    curva_niveles.py) desde `hace_desde` hasta `hace_hasta` (`hace_desde`
    > `hace_hasta`, de más vieja a más nueva) -- para que la curva las
    funda en un bloque continuo, en vez de puntos sueltos separados por
    silencio (que la curva lee como "sin dato ahí", no como "mismo
    nivel seguido")."""
    filas = []
    t = hace_desde
    while t > hace_hasta:
        filas.append(armar_fila(t))
        t -= rng.uniform(JITTER_MIN_S, JITTER_MAX_S)
    return filas


def _historico_completo(ahora: float) -> Dict[str, Any]:
    rng = random.Random(42)  # fijo: mismo resultado cada vez que se genera este escenario
    eventos: List[Evento] = []

    # Tramos de predicción, de más viejo a más nuevo (en "hace" segundos).
    eventos += _serie(ahora, 1290, 1170, rng, lambda t: _prediccion(ahora, t, 0))  # verde
    eventos += _serie(ahora, 1170, 1115, rng, lambda t: _prediccion(ahora, t, 1))  # amarillo
    # alarma corta (gris, una sola fila): un hueco real de ~7 s sin
    # predicción, solo con alarma -- no llega a los 5 min seguidos, así
    # que queda como bloque gris corto y no como "Sin datos".
    eventos += _serie(ahora, 1115, 1108, rng, lambda t: _alarma(ahora, t, "eeg", "Señal de EEG inestable"))
    eventos += _serie(ahora, 1108, 1050, rng, lambda t: _prediccion(ahora, t, 1))  # amarillo (sigue)
    eventos += _serie(ahora, 1050, 930, rng, lambda t: _prediccion(ahora, t, 2))   # rojo

    # Hueco real: 420 s seguidos de alarma y SIN predicción -> pasados los
    # 5 min seguidos (ver _clasificar_alarmas), lo que excede se dibuja
    # como franja "Sin datos" cruzando las tres bandas (los primeros 5
    # min quedan como bloque gris corto, sin cambiar después, por el
    # diseño "no retroactivo").
    eventos += _serie(ahora, 930, 510, rng, lambda t: _alarma(ahora, t, "eeg", "Equipo EEG desconectado"))

    # Último tramo, largo y sin alarmas: que quede un buen rato mostrando
    # que todo volvió a la normalidad, no solo unos segundos.
    eventos += _serie(ahora, 510, 10, rng, lambda t: _prediccion(ahora, t, 0))     # verde, hasta hace 10 s

    return {
        "eventos": eventos,
        "paciente": {"t_boot": ahora - 20 * 60, "edad": 71, "sexo": "Femenino", "imc": 24.1},
        **EQUIPOS_CONECTADOS,
    }


def _reset(ahora: float) -> Dict[str, Any]:
    # "seleccion" (-> comando/seleccion_equipos) también se limpia acá:
    # sin esto, una selección confirmada en una demo anterior queda
    # retenida en el bróker y la pantalla Equipos se queda mostrando
    # "Buscando..." en vez de "No asignado" / "!" después de un reset,
    # aunque equipos/configuracion ya esté vacío.
    return {"eventos": [], "paciente": {}, "config": {}, "estatus": {}, "seleccion": {}}


ESCENARIOS: Dict[str, Callable[[float], Dict[str, Any]]] = {
    "semaforo_verde": _nivel_base(0),
    "semaforo_amarillo": _nivel_base(1),
    "semaforo_rojo": _nivel_base(2),
    "semaforo_sin_actualizacion_breve": _sin_actualizacion(60.0),
    "semaforo_sin_actualizacion_larga": _sin_actualizacion(400.0),
    "semaforo_desconexion_equipo": _desconexion_equipo,
    "historico_completo": _historico_completo,
    "reset": _reset,
}
