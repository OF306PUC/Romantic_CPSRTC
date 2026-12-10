"""
Arma los datos de un escenario de demo (ver `escenarios.py`) y los deja
listos para abrir la GUI apuntándola a esa base, sin tocar `db/registro.db`
ni lo que haya publicado el pipeline real.

    docker compose up -d mqtt      # si el broker no está arriba
    python -m demo.generar_escenario                     # lista los escenarios
    python -m demo.generar_escenario semaforo_verde
    python -m demo.generar_escenario historico_completo --seguir   # + sigue "en vivo" (Ctrl+C corta)
    python -m src.pantalla.gui.app --ruta-db demo/db/registro_demo.db

`--seguir`: después de armar la base, sigue agregando predicciones cada
~1 s al último nivel válido del escenario (igual jitter que el pipeline
real), para que el "hace" de la última predicción no seque envejeciendo
mientras se graba -- útil para los escenarios de niveles e histórico; no
tiene sentido en los de "sin actualización"/desconexión, que justamente
quieren mostrar que dejó de llegar data.

Publica paciente/equipos retenidos igual que lo haría un operador real o
el gestor (ver `estado_mqtt.py` / `gestor.py`), para que la GUI arranque
ya con "configuración lista". También `estatus/equipos`, que en el
pipeline real NO es retenido (se repite cada 1 s): acá sí, a propósito,
porque se publica ANTES de abrir la GUI y si no quedara retenido se
perdería -- si después corre el gestor real en el mismo broker, lo pisa
solo, publicando el suyo cada segundo como siempre.

Correr el escenario "reset" entre una demo y otra (paciente/equipos
quedan retenidos en el broker; si no, se arrastran de la demo anterior).
"""
from __future__ import annotations

import argparse
import random
import sqlite3
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

_RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RAIZ / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from mqtt_pub import PublicadorMQTT, RUTA_CONFIG, cargar_config, datos_broker  # noqa: E402
from reloj import fecha_de_boot, t_boot  # noqa: E402

from escenarios import ESCENARIOS  # noqa: E402

RUTA_DB_DEMO = Path(__file__).resolve().parent / "db" / "registro_demo.db"

TOPICO_DEMOGRAFICA = "data/demografica"
TOPICO_CONFIG_EQUIPOS = "equipos/configuracion"
TOPICO_ESTATUS_EQUIPOS = "estatus/equipos"
TOPICO_SELECCION = "comando/seleccion_equipos"

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS eventos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    t_boot      REAL NOT NULL,
    fecha       TEXT NOT NULL,
    nivel       TEXT NOT NULL,
    origen      TEXT NOT NULL,
    dispositivo TEXT NOT NULL,
    tipo        TEXT NOT NULL,
    mensaje     TEXT NOT NULL
)
"""


def _armar_base(eventos: List[Dict[str, Any]]) -> None:
    """Recrea `registro_demo.db` desde cero con exactamente estas filas
    (de más vieja a más nueva, igual que las insertaría `registro.py`)."""
    RUTA_DB_DEMO.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(RUTA_DB_DEMO)
    try:
        con.execute("DROP TABLE IF EXISTS eventos")
        con.execute(_ESQUEMA)
        boot = fecha_de_boot()
        for e in sorted(eventos, key=lambda e: e["t_boot"]):
            fecha = (boot + timedelta(seconds=e["t_boot"])).isoformat(timespec="seconds")
            con.execute(
                "INSERT INTO eventos (t_boot, fecha, nivel, origen, dispositivo, tipo, mensaje)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (e["t_boot"], fecha, e["nivel"], e["origen"], e["dispositivo"], e["tipo"], e["mensaje"]),
            )
        con.commit()
    finally:
        con.close()


def _publicar(topico: str, datos: Dict[str, Any], broker: Dict[str, Any]) -> None:
    pub = PublicadorMQTT(topico=topico, qos=2, retain=True,
                          client_id=f"romantic-demo-{topico.replace('/', '-')}", **broker)
    pub.conectar()
    try:
        if not pub.esperar_conexion(5.0):
            print(f"  (!) no se pudo conectar al broker para publicar en {topico} "
                  f"-- ¿está arriba 'docker compose up -d mqtt'?")
            return
        pub.publicar(datos)
        pub.esperar_envio(3.0)
        print(f"  publicado en {topico}: {datos}")
    finally:
        pub.close()


def _ultima_prediccion(eventos: List[Dict[str, Any]]) -> Optional[int]:
    """Nivel (0/1/2) de la predicción más nueva del escenario, o None si
    no armó ninguna (ej. "reset")."""
    predicciones = [e for e in eventos if e["dispositivo"] == "modelo" and e["tipo"] == "prediccion"]
    if not predicciones:
        return None
    return int(max(predicciones, key=lambda e: e["t_boot"])["mensaje"])


RELLENO_MAXIMO_S = 120.0  # tope de lo que se rellena al "empalmar" (ver seguir())


def seguir(nivel: int) -> None:
    """Sigue agregando predicciones a `nivel`, una cada ~1 s (mismo
    jitter que el pipeline real), directo a la base -- hasta Ctrl+C.

    Entre que `generar()` arma el escenario (con un `ahora` ya fijo) y
    que esta función arranca (conectando al broker, publicando
    paciente/equipos...) pasan unos segundos reales. Si se empezara a
    insertar recién desde el `t_boot()` de ESE momento, quedaría un
    tramo sin predicción y sin alarma justo ahí -- que la línea de
    tiempo no sabe que es "normal", lo deja en blanco como si fuera un
    corte real. Por eso primero se rellena ese hueco con el mismo
    nivel, para empalmar sin corte con lo que ya armó el escenario."""
    print(f"Manteniendo nivel {nivel} en vivo (Ctrl+C para detener)...")
    rng = random.Random()
    boot = fecha_de_boot()
    con = sqlite3.connect(RUTA_DB_DEMO)

    def insertar(t: float) -> None:
        fecha = (boot + timedelta(seconds=t)).isoformat(timespec="seconds")
        con.execute(
            "INSERT INTO eventos (t_boot, fecha, nivel, origen, dispositivo, tipo, mensaje)"
            " VALUES (?, ?, 'INFO', 'modelo', 'modelo', 'prediccion', ?)",
            (t, fecha, str(nivel)),
        )
        con.commit()

    try:
        ultimo_t = con.execute("SELECT MAX(t_boot) FROM eventos").fetchone()[0]
        if ultimo_t is not None and t_boot() - ultimo_t <= RELLENO_MAXIMO_S:
            while ultimo_t < t_boot():
                ultimo_t += rng.uniform(0.6, 1.4)
                insertar(ultimo_t)
        while True:
            time.sleep(rng.uniform(0.6, 1.4))
            insertar(t_boot())
    except KeyboardInterrupt:
        print("\nDetenido.")
    finally:
        con.close()


def generar(nombre: str) -> Optional[int]:
    ahora = t_boot()
    datos = ESCENARIOS[nombre](ahora)

    _armar_base(datos["eventos"])
    print(f"Base de demo lista: {RUTA_DB_DEMO} ({len(datos['eventos'])} eventos)")

    broker = datos_broker(cargar_config(RUTA_CONFIG))
    for topico, clave in (
        (TOPICO_DEMOGRAFICA, "paciente"),
        (TOPICO_CONFIG_EQUIPOS, "config"),
        (TOPICO_ESTATUS_EQUIPOS, "estatus"),
        (TOPICO_SELECCION, "seleccion"),
    ):
        valor = datos.get(clave)
        if valor is not None:
            _publicar(topico, valor, broker)

    print(f"\nListo. Ahora corré:\n    python -m src.pantalla.gui.app --ruta-db {RUTA_DB_DEMO}")
    return _ultima_prediccion(datos["eventos"])


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    p = argparse.ArgumentParser(description="Arma los datos de un escenario de demo.", add_help=False)
    p.add_argument("escenario", nargs="?")
    p.add_argument("--seguir", action="store_true")
    args, _ = p.parse_known_args(argv)

    if args.escenario is None or args.escenario not in ESCENARIOS:
        print("Uso: python -m demo.generar_escenario <escenario> [--seguir]\n\nEscenarios disponibles:")
        for nombre in ESCENARIOS:
            print(f"  - {nombre}")
        return 0 if args.escenario is None else 1

    nivel = generar(args.escenario)
    if args.seguir:
        if nivel is None:
            print("Este escenario no dejó ninguna predicción para mantener en vivo.")
        else:
            seguir(nivel)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
