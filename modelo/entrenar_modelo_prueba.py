"""
Entrena un modelo de prueba (NO clinico, NO entrenado con datos reales)
y lo guarda como `modelo_inferencia.joblib`, en el mismo formato que se
espera pueda tener el modelo real (un estimador scikit-learn con
`.predict_proba()`).

Sirve para dos cosas:
  1. Dejar un ejemplo END TO END de como se entrena, guarda y carga un
     modelo con joblib, para que quede clarisimo el patron que hay que
     replicar con el modelo real (ver `ejecutar_modelo_inferencia()` en
     `src/buffer/buffer.py` y la Seccion 4 del Manual de integracion).
  2. Dejar un `.joblib` real (aunque sea de prueba) para poder probar
     `ejecutar_modelo_inferencia()` de punta a punta sin depender del
     modelo real.

Los datos de entrenamiento son 100% sinteticos (generados aleatoriamente
dentro de rangos fisiologicamente plausibles) y la "regla" que define la
clase es arbitraria -- esto NO es un modelo de sedacion valido, es
unicamente un ejemplo de mecanica (cargar/entrenar/guardar/predecir).

Uso:
    python modelo/entrenar_modelo_prueba.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import RandomForestClassifier

# Mismo orden y nombres que CAMPOS_MODELO en src/buffer/buffer.py -- si
# el modelo real espera un orden distinto, es responsabilidad del
# bloque del modelo (Seccion 4 del manual) reordenar antes de llamar al
# estimador, nunca al reves.
CAMPOS_MODELO = (
    "fc", "pas", "pad", "sato2", "fr", "edad", "sexo", "imc",
    "total_power_db", "delta_power_db_abs", "theta_power_db_abs",
    "alpha_power_db_abs", "beta_power_db_abs", "delta_power_rel",
    "theta_power_rel", "alpha_power_rel", "beta_power_rel",
    "SEF_95", "SEF_90", "SEF_50", "LZc", "PermEntropy", "BurstSuppression_%",
)

# Rango plausible (no clinico, solo para que el sintetico no sea
# absurdo) de cada feature, en el mismo orden que CAMPOS_MODELO.
RANGOS = {
    "fc": (40, 160), "pas": (70, 200), "pad": (40, 110), "sato2": (85, 100),
    "fr": (8, 40), "edad": (18, 95), "sexo": (0, 1), "imc": (15, 45),
    "total_power_db": (-10, 35), "delta_power_db_abs": (-10, 30),
    "theta_power_db_abs": (-10, 25), "alpha_power_db_abs": (-10, 20),
    "beta_power_db_abs": (-15, 10), "delta_power_rel": (0.0, 1.0),
    "theta_power_rel": (0.0, 1.0), "alpha_power_rel": (0.0, 1.0),
    "beta_power_rel": (0.0, 1.0), "SEF_95": (2, 30), "SEF_90": (1.5, 23),
    "SEF_50": (0.5, 9), "LZc": (0.1, 0.6), "PermEntropy": (0.4, 0.95),
    "BurstSuppression_%": (0, 80),
}

RUTA_SALIDA = Path(__file__).resolve().parent / "modelo_inferencia.joblib"


def generar_dataset_sintetico(n_filas: int, semilla: int) -> tuple[np.ndarray, np.ndarray]:
    """n_filas vectores de 23 features, uniformes dentro de RANGOS, con
    una clase 0/1/2 asignada por una regla arbitraria (no clinica) sobre
    BurstSuppression_% y total_power_db, solo para que el modelo de
    prueba no prediga lo mismo siempre."""
    rng = np.random.default_rng(semilla)
    columnas = []
    for campo in CAMPOS_MODELO:
        lo, hi = RANGOS[campo]
        if campo == "sexo":
            columnas.append(rng.integers(0, 2, n_filas).astype(float))
        else:
            columnas.append(rng.uniform(lo, hi, n_filas))
    X = np.column_stack(columnas)

    idx_burst = CAMPOS_MODELO.index("BurstSuppression_%")
    idx_potencia = CAMPOS_MODELO.index("total_power_db")
    burst = X[:, idx_burst]
    potencia = X[:, idx_potencia]
    y = np.where(burst > 25, 0, np.where(potencia < 10, 1, 2))
    return X, y


def main(argv=None) -> int:
    X, y = generar_dataset_sintetico(n_filas=2000, semilla=42)
    clf = RandomForestClassifier(n_estimators=200, max_depth=8, random_state=42)
    clf.fit(X, y)

    joblib.dump(clf, RUTA_SALIDA)
    print(f"Modelo de prueba guardado en: {RUTA_SALIDA}")
    print(f"Clases vistas en entrenamiento: {sorted(set(y.tolist()))}")
    print("Exactitud sobre el propio set de entrenamiento (solo sanity check, "
          f"no es una metrica de validacion): {clf.score(X, y):.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
