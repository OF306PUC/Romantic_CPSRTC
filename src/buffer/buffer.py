"""
Buffer de señales: se suscribe a `data/#`, guarda las últimas
`retencion_s` segundos de cada variable y, cada `periodo_s`, le pasa una
ventana de `ventana_s` segundos (ventana_s <= retencion_s) a los pasos de
procesamiento. Es el bloque "Buffer de 10 segundos" de
`docs/figuras/integracion_senales.png`.

    python src/buffer/buffer.py --retencion 10 --ventana 10 --periodo 1

Cada variable de cada tópico es su propia serie [(t_boot, valor), ...]:

  * Telemetría a 1 Hz (ventilador, monitor): una muestra por mensaje, con
    el `t_boot` del mensaje. Los None (p. ej. NIBP que aún no mide) no se
    guardan.
  * EEG: cada mensaje trae un paquete de N muestras y el `t_boot` de la
    ÚLTIMA (ver `eeg/bis.py`). Se desarma en N muestras, hacia atrás a
    1/sampling_rate_hz de config.yaml.
  * Tópicos sin `sampling_rate_hz` (data/demografica): no son series, se
    guarda solo el último mensaje, sin vencimiento.

Las ventanas se miden contra `t_boot()` local, no contra la última
muestra recibida: si un equipo deja de publicar, su ventana se vacía en
vez de quedarse mostrando datos viejos. Funciona porque todos los
procesos corren en la misma Raspberry y comparten el reloj de boot.

Dos niveles de agregación antes de llegar al modelo:

  1. Cada ciclo (`--periodo`), `vector_features()` arma el vector de las
     23 entradas del modelo sobre la ventana de 10 s (`--ventana`):
     siempre las 23 claves, con NaN en la que falte o sea inválida.
  2. `BufferModelo` junta esos vectores sobre una ventana más larga,
     configurable (`--ventana-modelo`), con su propia cadencia de salida
     (`--periodo-modelo`): cada feature se resuelve por separado según
     `--protocolo-nan` (estricta/nanmean/umbral), salvo las demográficas
     (edad/sexo/imc), que no se promedian -- se usa el último valor
     válido de la ventana. Si al final de este proceso cualquiera de las
     23 sigue en NaN, no se llama al modelo ese ciclo. Por defecto la
     ventana del segundo buffer es de un solo ciclo, así que replica el
     comportamiento de no tener este buffer (un vector, se manda ese).

Cada ciclo también revisa monitor, ventilador y EEG en busca de equipos
desconectados o sensores puntuales sin datos (`_alarma_grupo`,
`procesar_eeg`), con nombres clínicos para mostrar en pantalla
(`NOMBRES_CLINICOS`). Esas alarmas reflejan el estado actual del
hardware y se publican cada ciclo (`--periodo`), sin esperar al segundo
buffer -- si se publicaran solo a la cadencia del modelo, podrían verse
en pantalla hasta `--periodo-modelo` segundos después de haber ocurrido
(o ya resuelto). La predicción y las advertencias del modelo sí solo
existen a esa cadencia, porque es el único momento en que el modelo
corre o no corre.

`modelo()` hoy llama a `ejecutar_modelo_dummy()`: un adaptador DUMMY que
imita la forma completa de la respuesta que daría el modelo real (éxito
con `predicted_class`, o falla con `error_code`/`detail`, nunca ambos a
la vez) y de ahí se extrae la tupla reducida `(prediccion, warnings)`
que usa el resto del pipeline. También existe `ejecutar_modelo_inferencia()`,
que muestra el mismo patrón pero cargando y llamando de verdad a un
modelo serializado con joblib (hoy, un modelo de prueba en
`modelo/modelo_inferencia.joblib`; ver `modelo/entrenar_modelo_prueba.py`). Conectar
el modelo real es: (1) guardar el `.joblib` real en `modelo/`, (2)
editar `ejecutar_modelo_inferencia()` para que lo cargue y arme la
entrada/salida que ese modelo use, y (3) cambiar, dentro de `modelo()`,
la llamada a `ejecutar_modelo_dummy()` por `ejecutar_modelo_inferencia()`.
Ver el Manual de integración del modelo de inferencia, Sección 4.

Las predicciones y las alarmas se publican como eventos en
`registro/modelo` (ver `eventos.py`), de donde los guarda
`registro/registro.py`.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple
import numpy as np

# `reloj` y `mqtt_pub` viven en src/, un nivel arriba de este archivo (src/buffer/).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eventos import PublicadorEventos  # noqa: E402
from mqtt_pub import RUTA_CONFIG, cargar_config, datos_broker  # noqa: E402
from reloj import NOMBRE_RELOJ, fecha_de_boot, t_boot  # noqa: E402

# `eeg_features.py` (y `funcsLZ.py`, del que depende) viven en este
# mismo directorio -- réplica fiel del pipeline offline de features EEG.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from eeg_features import (  # noqa: E402
    ARTIFACT_TYPES,
    EEG_FEATURES_LABELS,
    compute_epoch_features_v3,
)

import paho.mqtt.client as mqtt  # noqa: E402  (mqtt_pub ya avisa si falta)

TOPICO = "data/#"

# Nombre de cada feature, en el orden en que sale de su paso.
FEATURES = {
    "data/eeg": EEG_FEATURES_LABELS,
    "data/monitor": ['sato2', 'fc', 'pas', 'pad'],
    "data/ventilador": ['fr'],
    "data/demografica": ['edad', 'sexo', 'imc'],
}

# Nombres clinicos para mostrar en las alarmas: las claves
# internas (iguales a las de CAMPOS_MODELO) no son nombres que un
# clinico reconozca a simple vista. Lo que no esta aca se muestra tal cual.
NOMBRES_CLINICOS = {
    "sato2": "SpO2",
    "fc": "Frecuencia cardiaca",
    "pas": "Presion arterial sistolica",
    "pad": "Presion arterial diastolica",
    "fr": "Frecuencia respiratoria",
}

# Canales EEG tal como los publica `eeg/bis.py` (= devices.bis.variables
# en config.yaml). Frecuencia real del BIS (= devices.bis.sampling_rate_hz),
# usada solo como parámetro de `compute_epoch_features_v3` -- el largo de
# la ventana en sí lo decide el buffer (--ventana), no procesar_eeg.
CANALES_EEG = ("bis_eeg_ch1", "bis_eeg_ch2")
CANALES_EEG_CLINICO = {"bis_eeg_ch1": "canal 1", "bis_eeg_ch2": "canal 2"}
FRECUENCIA_EEG_HZ = 128.0

logger = logging.getLogger("romantic.buffer")

Serie = Deque[Tuple[float, float]]
Ventana = Dict[str, Dict[str, Tuple[List[float], List[float]]]]  # tópico -> variable -> (t, valores)


class BufferSenales:
    """Últimos `retencion_s` segundos de cada variable de `data/#`.
    Thread-safe: escribe el hilo de paho, lee el loop principal."""

    def __init__(self, retencion_s: float, frecuencias: Dict[str, Optional[float]]):
        self.retencion_s = retencion_s
        self._fs = frecuencias  # tópico -> Hz (None = evento, no serie)
        self._series: Dict[str, Dict[str, Serie]] = {}
        self._ultimo: Dict[str, Dict[str, Any]] = {}  # tópicos sin frecuencia
        self._lock = threading.Lock()

    def agregar(self, topico: str, mensaje: Dict[str, Any]) -> None:
        fs = self._fs.get(topico)
        with self._lock:
            if fs is None:
                self._ultimo[topico] = mensaje
                return
            t = float(mensaje["t_boot"])
            series = self._series.setdefault(topico, {})
            for var, valor in mensaje.items():
                if var == "t_boot" or valor is None:
                    continue
                serie = series.setdefault(var, deque())
                if isinstance(valor, list):  # paquete EEG: t es la última muestra
                    n = len(valor)
                    serie.extend((t - (n - 1 - i) / fs, v) for i, v in enumerate(valor))
                else:
                    serie.append((t, valor))
                while serie and serie[0][0] < t - self.retencion_s:
                    serie.popleft()

    def ventana(self, segundos: float) -> Ventana:
        """Muestras de los últimos `segundos` (a lo más `retencion_s`) de
        cada variable, como (tiempos, valores)."""
        if segundos > self.retencion_s:
            raise ValueError(f"ventana de {segundos} s > retención de {self.retencion_s} s")
        desde = t_boot() - segundos
        salida: Ventana = {}
        with self._lock:
            for topico, series in self._series.items():
                salida[topico] = {}
                for var, serie in series.items():
                    muestras = [m for m in serie if m[0] >= desde]
                    salida[topico][var] = ([t for t, _ in muestras], [v for _, v in muestras])
        return salida

    def ultimo(self, topico: str) -> Optional[Dict[str, Any]]:
        """Último mensaje de un tópico sin frecuencia (p. ej. data/demografica)."""
        with self._lock:
            return self._ultimo.get(topico)


# -- pasos de procesamiento (bloques del diagrama) --------------------------

def procesar_eeg(eeg: Dict[str, Tuple[List[float], List[float]]]) -> Tuple[List[float], str]:
    """Procesa la ventana de 10 s de EEG: calcula las 15 features por canal
    (ver `eeg_features.py`) y las promedia entre los canales que dieron un
     resultado válido.

    Por canal, se distinguen tres motivos de falla, y se arma un mensaje de
    alarma con el detalle (concatenando si afecta a más de un canal):

      - "desconectado (sin datos)": todas las muestras del canal en la
        ventana son NaN.
      - "datos corruptos (NaN)": hay almenos un paquete puntual perdido o
        corrupto en la de señal real.
      - "artefacto (<tipo>)":  `compute_epoch_features_v3`
        rechaz la época (vía `check_artifact_v3`), con el tipo
        exacto de una de las 3 reglas del script original.

    Devuelve (vector de 15 features en el orden de `EEG_FEATURES_LABELS`,
    mensaje de alarma, o "" si ambos canales estuvieron OK).
    """
    por_canal: Dict[str, Optional[Dict[str, float]]] = {}
    mensajes: List[str] = []

    for canal in CANALES_EEG:
        nombre_canal = CANALES_EEG_CLINICO.get(canal, canal)
        _, valores = eeg.get(canal, ([], []))
        datos = np.array(valores, dtype=float)

        if np.all(np.isnan(datos)):
            por_canal[canal] = None
            mensajes.append(f"{nombre_canal} desconectado (sin datos)")
            continue

        if np.any(np.isnan(datos)):
            por_canal[canal] = None
            mensajes.append(f"{nombre_canal} con datos corruptos (NaN)")
            continue

        feats, artifact_idx = compute_epoch_features_v3(datos, FRECUENCIA_EEG_HZ)
        if feats is None:
            por_canal[canal] = None
            tipo = ARTIFACT_TYPES[artifact_idx] if artifact_idx is not None else "desconocido"
            mensajes.append(f"artefacto en {nombre_canal} ({tipo})")
        else:
            por_canal[canal] = feats

    vector: List[float] = []
    for label in EEG_FEATURES_LABELS:
        valores_validos = [
            feats[label] for feats in por_canal.values()
            if feats is not None and not (isinstance(feats[label], float) and np.isnan(feats[label]))
        ]
        vector.append(float(np.mean(valores_validos)) if valores_validos else float("nan"))

    alarma = f"EEG: {', '.join(mensajes)}" if mensajes else ""
    return vector, alarma


def seleccionar_monitor(monitor: Dict[str, Tuple[List[float], List[float]]]) -> Dict[str, float]:
    """Selección variables monitor: 4 features."""

    if len(monitor) == 0:
        return [np.nan] * 4

    features = []
    for var in FEATURES["data/monitor"]:
        # .get(): si el equipo nunca publico esta variable desde que
        # partio buffer.py, la clave ni siquiera existe en `monitor`
        # (no es solo una serie vacia) -- sin esto, un equipo caido
        # desde el arranque hacia explotar el loop con un KeyError.
        features.append(np.nanmean(monitor.get(var, ([], []))[1]))
    features = np.array(features)

    return features


def seleccionar_ventilador(ventilador: Dict[str, Tuple[List[float], List[float]]]) -> Dict[str, float]:
    """Selección variables ventilador: 1 feature."""

    if len(ventilador) == 0:
        return [np.nan]

    features = []
    for var in FEATURES["data/ventilador"]:
        features.append(np.nanmean(ventilador.get(var, ([], []))[1]))
    features = np.array(features)
    return features


def _alarma_grupo(nombre_equipo: str, variables: Tuple[str, ...], valores: Any) -> str:
    """Compara los valores ya seleccionados de un grupo (monitor o
    ventilador) contra sus nombres de variable y arma el mensaje de
    alarma, si corresponde, listando siempre las variables en NaN (sea
    una sola o todas): no se asume la causa (equipo desconectado,
    sensor puntual, parametro no habilitado en este equipo), esa
    conclusion la da la conectividad real de `estatus/equipos`.

      - el grupo nunca publico nada desde que partio el buffer (no hay
        ninguna variable para listar): "sin datos".
      - alguna(s) variable(s) en NaN: se listan por nombre.
      - ninguna en NaN: "" (sin alarma).
    """
    datos = np.asarray(valores, dtype=float)
    if datos.size == 0:
        return f"{nombre_equipo}: sin datos"
    faltantes = [NOMBRES_CLINICOS.get(var, var) for var, v in zip(variables, datos) if np.isnan(v)]
    if faltantes:
        return f"{nombre_equipo}: {', '.join(faltantes)} no entrega datos"
    return ""


# Codigo numerico de "sexo" que espera el modelo: 0 = hombre, 1 = mujer
# (confirmado con el equipo clinico). La pantalla en cambio guarda en
# `data/demografica` el texto que eligio el operador (ver
# `pantallas/datos_paciente.py`, SEXOS = ("Femenino", "Masculino")) --
# se traduce aca antes de entrar al vector de 23.
MAPA_SEXO = {
    "Masculino": 0,
    "Femenino": 1,
}


def _codigo_sexo(valor: Any) -> Any:
    """Traduce el texto de la pantalla ("Masculino"/"Femenino") al codigo
    del modelo (0/1). Si ya viene como codigo (0, 1, "0", "1" -- p. ej.
    publicado a mano para pruebas), lo deja pasar tal cual; cualquier otro
    valor no reconocido se devuelve sin tocar, y despues `vector_features()`
    lo va a marcar como dato faltante (no se inventa un codigo)."""
    if isinstance(valor, str) and valor in MAPA_SEXO:
        return MAPA_SEXO[valor]
    return valor


def variables_demograficas(demografica: Optional[Dict[str, Any]]) -> List[Any]:
    """Variables demograficas: 3 features. `sexo` ya viene traducido al
    codigo 0/1 que espera el modelo (ver `MAPA_SEXO`)."""

    if demografica is None:
        return [np.nan] * 3

    return [
        demografica.get('edad', np.nan),
        _codigo_sexo(demografica.get('sexo', np.nan)),
        demografica.get('imc', np.nan),
    ]


def _valor_valido(valor: Any) -> bool:
    """Numero JSON finito, en el sentido del contrato real (ni None, ni
    NaN/inf, ni algo que ni siquiera se pueda interpretar como numero)."""
    if valor is None:
        return False
    try:
        return bool(np.isfinite(float(valor)))
    except (TypeError, ValueError):
        return False


def vector_features(*grupos: Dict[str, float]) -> Dict[str, float]:
    """Arma el dict de las 23 entradas del modelo (`CAMPOS_MODELO`):
    siempre las 23 claves, con NaN en la que falte o sea invalida. La
    decision de llamar o no al modelo es de `BufferModelo`, sobre la
    ventana agregada (ver docstring del modulo) -- esta funcion no
    filtra nada.

    Los nombres de `FEATURES["data/monitor"|"data/ventilador"|"data/demografica"]`
    y `EEG_FEATURES_LABELS` coinciden exactamente con los de
    `CAMPOS_MODELO`, asi que solo hay que juntarlos por nombre.

    Valores en el formato que exige el contrato de integracion del
    modelo real: numeros JSON finitos como `float` nativo de Python (no
    `numpy.float64`, que no es serializable a JSON tal cual). `sexo`
    queda como float aca (0.0/1.0/NaN) -- se castea a entero recien al
    final, despues de que `BufferModelo` resuelva su valor (ver
    `_ultimo_valido`)."""
    eeg, monitor, ventilador, demografica = grupos

    crudo: Dict[str, Any] = {}
    crudo.update(zip(FEATURES["data/monitor"], monitor))
    crudo.update(zip(FEATURES["data/ventilador"], ventilador))
    crudo.update(zip(FEATURES["data/demografica"], demografica))
    crudo.update(zip(EEG_FEATURES_LABELS, eeg))

    return {
        campo: float(crudo[campo]) if _valor_valido(crudo.get(campo)) else float("nan")
        for campo in CAMPOS_MODELO
    }


# Las 23 entradas del modelo, nombre exacto y orden del contrato de
# integracion: las primeras 8 son clinicas/demograficas, las 15
# restantes vienen de `procesar_eeg()`.
CAMPOS_MODELO = (
    "fc", "pas", "pad", "sato2", "fr", "edad", "sexo", "imc",
    "total_power_db", "delta_power_db_abs", "theta_power_db_abs",
    "alpha_power_db_abs", "beta_power_db_abs", "delta_power_rel",
    "theta_power_rel", "alpha_power_rel", "beta_power_rel",
    "SEF_95", "SEF_90", "SEF_50", "LZc", "PermEntropy", "BurstSuppression_%",
)

# Datos basales del paciente: no son una señal fisiologica que fluctue
# en la ventana del segundo buffer, son el mismo dato mientras no cambie
# el paciente dado de alta. `BufferModelo` las resuelve con el ultimo
# valor valido de la ventana, no con el protocolo de NaN estadistico de
# las otras 20.
FEATURES_DEMOGRAFICAS = ("edad", "sexo", "imc")

# Clases del contrato de integracion del modelo: 0 = sedacion profunda
# (SAS 1-2), 1 = intermedia (SAS 3-4), 2 = agitada (SAS 5-7).
# OJO al mapear esto a colores del semaforo: 0 NO es "verde", es la mas
# profunda -- revisar la pantalla cuando se conecte el modelo real.
CLASES_MODELO = (0, 1, 2)
PERIODO_CICLO_S = 3.0      # cuanto dura cada estado del dummy
PERIODO_WARNING_S = 10.0   # cada cuanto el dummy simula una falla del modelo

_t0_modelo = t_boot()        # referencia fija: no depende de --periodo-modelo
_ultimo_periodo_error = [-1]  # ultimo periodo de PERIODO_WARNING_S ya simulado como falla


def ejecutar_modelo_dummy(features: Dict[str, float]) -> Dict[str, Any]:
    """Simula la salida COMPLETA que daria el adaptador del modelo real
    (ver contrato de integracion): en exito, `predicted_class` con
    `error_code`/`detail` en None; en falla, `predicted_class` en None
    con `error_code`/`detail` -- nunca ambos a la vez, igual que el
    contrato real. Cicla deterministicamente (no mira `features`
    todavia -- ya la recibe, con la forma exacta que tendria en el
    contrato real, para que quede claro desde ya qué es lo primero
    que hay que leer al conectar el modelo real) para poder probar la
    pantalla sin el modelo real.

    Esta sigue siendo la salida que usa `modelo()` por defecto. Para
    probar el mecanismo de carga/inferencia real (pero con un modelo de
    juguete), ver `ejecutar_modelo_inferencia()` mas abajo -- y para
    conectar el modelo real, ver la Seccion 4 del Manual de integracion."""
    t = t_boot() - _t0_modelo
    periodo_actual = int(t // PERIODO_WARNING_S)
    if periodo_actual != _ultimo_periodo_error[0]:
        _ultimo_periodo_error[0] = periodo_actual
        return {
            "predicted_class": None,
            "error_code": "QC_REVIEW",
            "detail": f"Advertencia de prueba del adaptador dummy (t={t:.0f} s).",
        }
    prediccion = CLASES_MODELO[int(t // PERIODO_CICLO_S) % len(CLASES_MODELO)]
    return {"predicted_class": prediccion, "error_code": None, "detail": None}


# Carpeta `modelo/` en la raiz del repo (ver modelo/entrenar_modelo_prueba.py).
# Hoy apunta al modelo de prueba; al conectar el modelo real, lo mas
# simple es guardar el .joblib real con el mismo nombre en esa carpeta
# (o cambiar esta ruta). No depende de ningun flag de config.yaml
# porque es parte del codigo que de todas formas hay que editar.
RUTA_MODELO_INFERENCIA = Path(__file__).resolve().parent.parent.parent / "modelo" / "modelo_inferencia.joblib"

_modelo_inferencia_cache: List[Any] = []  # lazy-singleton: 0 o 1 elemento


def _cargar_modelo_inferencia():
    """Carga el .joblib una sola vez (patron lazy-singleton: la primera
    llamada lo carga y lo guarda en `_modelo_inferencia_cache`; las
    siguientes reusan esa instancia). Cargar el modelo adentro de esta
    funcion auxiliar, y no directamente adentro de
    `ejecutar_modelo_inferencia()`, es lo que evita volver a leer el
    archivo del disco en cada ciclo (se llama una vez por cada
    `--periodo-modelo`)."""
    if not _modelo_inferencia_cache:
        import joblib  # import local: no hace falta si nunca se llama a esta funcion
        _modelo_inferencia_cache.append(joblib.load(RUTA_MODELO_INFERENCIA))
    return _modelo_inferencia_cache[0]


def ejecutar_modelo_inferencia(features: Dict[str, float]) -> Dict[str, Any]:
    """Ejemplo de adaptador que SI carga y ejecuta un modelo de verdad
    (hoy, el modelo de prueba de `modelo/entrenar_modelo_prueba.py`; nunca entrenado
    con datos clinicos reales -- no usar como referencia de sedacion).

    Util como plantilla para conectar el modelo real: arma el vector
    posicional en el orden de `CAMPOS_MODELO` a partir del diccionario
    `features`, llama a `.predict_proba()` del estimador cargado, y
    traduce el resultado al mismo diccionario reducido que entrega
    `ejecutar_modelo_dummy()` (`predicted_class` en exito, `error_code`/
    `detail` en falla -- nunca ambos a la vez). El `try/except` es
    obligatorio: cualquier excepcion del modelo real (archivo no
    encontrado, version de scikit-learn incompatible, entrada invalida,
    etc.) se convierte aqui en el caso de falla, en vez de tumbar el
    ciclo completo del Pipeline.

    Hoy `modelo()` NO llama a esta funcion por defecto -- sigue
    llamando a `ejecutar_modelo_dummy()`. Para conectar el modelo real
    hay que cambiar esa llamada (ver el comentario en `modelo()`,
    abajo) ademas de reemplazar el .joblib y, si hace falta, esta
    funcion."""
    try:
        modelo_ml = _cargar_modelo_inferencia()
        vector = [[features[campo] for campo in CAMPOS_MODELO]]
        probabilidades = modelo_ml.predict_proba(vector)[0]
        prediccion = int(np.argmax(probabilidades))
        return {"predicted_class": prediccion, "error_code": None, "detail": None}
    except Exception as exc:  # noqa: BLE001 -- cualquier falla del modelo real debe caer aca, no tumbar el Pipeline
        return {
            "predicted_class": None,
            "error_code": "MODEL_UNAVAILABLE",
            "detail": f"Error al ejecutar ejecutar_modelo_inferencia(): {exc}",
        }


def modelo(features: Dict[str, float]) -> Tuple[Optional[int], List[str]]:
    """Adaptador del modelo. Llama a una de las dos funciones de arriba
    y de ahi extrae, por nombre exacto del contrato, `predicted_class`,
    `error_code` y `detail` -- arma la misma tupla reducida
    `(prediccion, warnings)` que ya usa el resto del pipeline (se
    descartan `probabilities`, `status`, etc., que no son necesarios
    para la pantalla)."""
    # ============================================================
    # INTEGRACION DEL MODELO REAL: cambiar la linea de abajo por
    #     salida_modelo = ejecutar_modelo_inferencia(features)
    # (y revisar esa funcion y RUTA_MODELO_INFERENCIA mas arriba).
    # Ver el Manual de integracion del modelo de inferencia, Seccion 4.
    # ============================================================
    salida_modelo = ejecutar_modelo_dummy(features)
    prediccion = salida_modelo.get("predicted_class")
    warnings: List[str] = []
    if salida_modelo.get("error_code"):
        detalle = salida_modelo.get("detail")
        warnings.append(f"{salida_modelo['error_code']}: {detalle}" if detalle else salida_modelo["error_code"])
    return prediccion, warnings


PROTOCOLOS_NAN = ("estricta", "nanmean", "umbral")


def _ultimo_valido(valores: List[float]) -> float:
    """El ultimo valor no-NaN de `valores` (en orden cronologico), o NaN
    si no hay ninguno. Para datos basales del paciente (ver
    `FEATURES_DEMOGRAFICAS`): no tiene sentido promediarlos, y un NaN en
    algun punto de la ventana no deberia tapar un valor valido mas
    reciente."""
    for v in reversed(valores):
        if not np.isnan(v):
            return float(v)
    return float("nan")


def _agregar_valores(valores: List[float], protocolo: str, umbral_validos: float) -> float:
    """Agrega los valores de UNA feature fisiologica/EEG sobre la
    ventana del segundo buffer, segun `protocolo` (ver `PROTOCOLOS_NAN`):

      - "estricta": si hay algun NaN en la ventana, no se tolera ningun
        dato faltante, NaN.
      - "nanmean": promedio ignorando los NaN (NaN solo si todos los
        valores de la ventana lo son).
      - "umbral": si la fraccion de valores validos es menor a
        `umbral_validos`, NaN; si no, promedio de los validos."""
    datos = np.asarray(valores, dtype=float)
    validos = datos[~np.isnan(datos)]
    if protocolo == "estricta":
        return float(np.mean(validos)) if validos.size == datos.size and validos.size else float("nan")
    if protocolo == "nanmean":
        return float(np.mean(validos)) if validos.size else float("nan")
    if protocolo == "umbral":
        if datos.size == 0 or validos.size / datos.size < umbral_validos:
            return float("nan")
        return float(np.mean(validos))
    raise ValueError(f"protocolo_nan invalido: {protocolo!r} (opciones: {', '.join(PROTOCOLOS_NAN)})")


class BufferModelo:
    """Segundo buffer: junta el vector de 23 features que entrega
    `vector_features()` cada ciclo del buffer de 10 s, sobre una ventana
    mas larga y configurable (`ventana_s`), para darle al modelo un dato
    menos ruidoso que el de un solo ciclo. `agregado()` resuelve cada
    feature por separado (ver `_agregar_valores`/`_ultimo_valido`) y
    SIEMPRE devuelve las 23 claves -- la feature que no cumple el
    protocolo de NaN queda en NaN, no se descarta el vector completo:
    esa decision (llamar o no al modelo) es de quien llama (ver
    `Pipeline.paso`), no de este buffer."""

    def __init__(self, ventana_s: float, protocolo_nan: str, umbral_validos: float):
        if protocolo_nan not in PROTOCOLOS_NAN:
            raise ValueError(f"protocolo_nan invalido: {protocolo_nan!r} (opciones: {', '.join(PROTOCOLOS_NAN)})")
        self.ventana_s = ventana_s
        self.protocolo_nan = protocolo_nan
        self.umbral_validos = umbral_validos
        self._muestras: Deque[Tuple[float, Dict[str, float]]] = deque()

    def agregar(self, t: float, vector: Dict[str, float]) -> None:
        self._muestras.append((t, vector))
        limite = t - self.ventana_s
        while self._muestras and self._muestras[0][0] < limite:
            self._muestras.popleft()

    def agregado(self) -> Dict[str, float]:
        if not self._muestras:
            return {campo: float("nan") for campo in CAMPOS_MODELO}
        resultado: Dict[str, float] = {}
        for campo in CAMPOS_MODELO:
            valores = [muestra.get(campo, float("nan")) for _, muestra in self._muestras]
            if campo in FEATURES_DEMOGRAFICAS:
                resultado[campo] = _ultimo_valido(valores)
            else:
                resultado[campo] = _agregar_valores(valores, self.protocolo_nan, self.umbral_validos)
        return resultado


def _vector_completo(vector: Dict[str, float]) -> bool:
    """True si las 23 features del vector agregado (salida de
    `BufferModelo`) quedaron validas -- recien ahi se puede llamar al
    modelo."""
    faltantes = [campo for campo in CAMPOS_MODELO if np.isnan(vector.get(campo, float("nan")))]
    if faltantes:
        logger.warning("Vector agregado incompleto (faltan %d/%d): %s",
                        len(faltantes), len(CAMPOS_MODELO), ", ".join(faltantes))
        return False
    return True


class Pipeline:
    """Suscriptor MQTT + buffer + loop de procesamiento que corre indefinidamente."""

    def __init__(self, retencion_s: float, ventana_s: float, periodo_s: float,
                 ventana_modelo_s: float, periodo_modelo_s: float, protocolo_nan: str, umbral_validos: float,
                 ruta_config: Path = RUTA_CONFIG, verboso: bool = True):
        if ventana_s > retencion_s:
            raise ValueError("La ventana no puede ser mayor que la retención.")
        cfg = cargar_config(ruta_config)
        dispositivos = (cfg.get("devices") or {}).values()
        self.ventana_s = ventana_s
        self.periodo_s = periodo_s
        self.periodo_modelo_s = periodo_modelo_s
        self.verboso = verboso
        self.buffer = BufferSenales(retencion_s, {d["topic"]: d.get("sampling_rate_hz") for d in dispositivos})
        self.buffer_modelo = BufferModelo(ventana_modelo_s, protocolo_nan, umbral_validos)
        self._t_proximo_modelo = t_boot()
        # Solo las predicciones: el estado de cada equipo lo publica el
        # gestor en estatus/<equipo>.
        self.eventos = PublicadorEventos("modelo", ruta_config)

        broker = datos_broker(cfg)
        self._broker = (broker["host"], broker["port"])
        self._cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="romantic-buffer")
        if broker["username"]:
            self._cliente.username_pw_set(broker["username"], broker["password"])
        self._cliente.on_connect = self._on_connect
        self._cliente.on_message = self._on_message
        self._cliente.reconnect_delay_set(min_delay=1, max_delay=30)

    def _on_connect(self, cliente, userdata, flags, reason_code, properties=None):
        if reason_code == 0:
            # En cada (re)conexión: la suscripción no sobrevive a un reinicio del broker.
            cliente.subscribe(TOPICO)
            logger.info("Conectado a %s:%d, suscrito a %s.", *self._broker, TOPICO)
        else:
            logger.warning("El broker rechazó la conexión: %s", reason_code)

    def _on_message(self, cliente, userdata, msg):
        try:
            self.buffer.agregar(msg.topic, json.loads(msg.payload))
        except Exception:
            logger.exception("Mensaje inválido en %s.", msg.topic)

    def paso(self) -> Optional[str]:
        """Un ciclo del buffer de 10 s: ventana -> features -> segundo
        buffer. Dos cadencias de publicacion distintas, porque cada una
        representa un hecho de un instante distinto:

          - Alarmas de equipo/sensor/EEG: estado actual del hardware de
            adquisicion, nada que ver con cuando corre el modelo. Se
            publican cada ciclo (`--periodo`), siempre, para que nunca
            reflejen un estado de hasta `--periodo-modelo` segundos
            atras.
          - Prediccion y advertencias del modelo: solo existen en el
            instante en que el segundo buffer llama (o no) al modelo,
            asi que se publican a su cadencia (`--periodo-modelo`)."""
        v = self.buffer.ventana(self.ventana_s)

        if len(v) == 0:
            logger.warning("No hay datos en la ventana de %.0f s.", self.ventana_s)
            return None

        eeg_features, eeg_alarma = procesar_eeg(v.get("data/eeg", {}))
        grupo_monitor = seleccionar_monitor(v.get("data/monitor", {}))
        grupo_ventilador = seleccionar_ventilador(v.get("data/ventilador", {}))
        grupos = {
            "data/eeg": eeg_features,
            "data/monitor": grupo_monitor,
            "data/ventilador": grupo_ventilador,
            # Los demograficos no entran al mecanismo de alarmas de
            # equipo/sensor: mientras no haya paciente dado de alta ya
            # lo indica la pantalla de "Configuracion incompleta" (ver
            # `set_configuracion_lista()` en `principal.py`), por otro
            # camino -- repetir el aviso aca solo ensuciaria el log de
            # eventos cada ciclo, para siempre, mientras no haya paciente.
            "data/demografica": variables_demograficas(self.buffer.ultimo("data/demografica")),
        }

        # Causas de alarma de equipo/EEG de este ciclo: "Equipo: causa",
        # una por equipo con problema, concatenadas en un solo mensaje
        # si hay mas de una a la vez (el banner en vivo de la pantalla
        # solo lee el ultimo evento, asi que para que se vean todas
        # juntas hay que mandarlas juntas). Se publican de inmediato,
        # cada ciclo -- no esperan a la cadencia del modelo.
        causas: List[str] = []
        alarma_monitor = _alarma_grupo("Monitor", FEATURES["data/monitor"], grupo_monitor)
        if alarma_monitor:
            causas.append(alarma_monitor)
        alarma_ventilador = _alarma_grupo("Ventilador", FEATURES["data/ventilador"], grupo_ventilador)
        if alarma_ventilador:
            causas.append(alarma_ventilador)
        if eeg_alarma:
            causas.append(eeg_alarma)

        vector = vector_features(*grupos.values())
        self.buffer_modelo.agregar(t_boot(), vector)

        if self.verboso:
            logger.info("Ventana %.0f s: %s", self.ventana_s,
                        {t: {var: len(s[0]) for var, s in series.items()} for t, series in v.items()})

        if causas:
            # dispositivo="" a proposito: el mensaje ya trae el prefijo
            # "Equipo: " armado a mano (una o varias causas unidas con
            # " | "), asi que no se le pide a la pantalla que le agregue
            # el suyo (`base_datos.py` solo antepone dispositivo si es
            # un string no vacio).
            self.eventos.registrar("WARNING", "", "alarma", " | ".join(causas))

        if t_boot() < self._t_proximo_modelo:
            return None
        self._t_proximo_modelo += self.periodo_modelo_s

        agregado = self.buffer_modelo.agregado()
        prediccion = None
        if _vector_completo(agregado):
            prediccion, advertencias_modelo = modelo(agregado)
            if prediccion is not None:
                self.eventos.registrar("INFO", "modelo", "prediccion", prediccion)
        else:
            # El propio `_vector_completo()` ya logueo el detalle de
            # que falto; aca solo se deja visible en pantalla que no
            # hubo prediccion nueva este ciclo y por que.
            advertencias_modelo = ["datos insuficientes en la ventana, no se pudo calcular"]

        if advertencias_modelo:
            # Fila aparte de la de equipo/EEG (si la hubo este mismo
            # ciclo): cada una queda con el instante exacto al que
            # corresponde, en vez de mezclarlas en un solo mensaje.
            self.eventos.registrar(
                "WARNING", "", "alarma",
                " | ".join(f"Modelo: {advertencia}" for advertencia in advertencias_modelo),
            )

        return prediccion

    def correr(self) -> None:
        self._cliente.connect_async(*self._broker, keepalive=60)
        self._cliente.loop_start()
        self.eventos.conectar()
        try:
            t_proximo = t_boot()
            while True:
                t_proximo += self.periodo_s
                self.paso()
                time.sleep(max(0.0, t_proximo - t_boot()))
        finally:
            self._cliente.loop_stop()
            self._cliente.disconnect()
            self.eventos.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Buffer de data/# + procesamiento + modelo, en loop.")
    # El default de --periodo sale de config.yaml (sección `buffer`), no
    # de una constante en el código: así la pantalla puede leer el mismo
    # valor (ver TOLERANCIA_ALARMA_S en pantalla/gui) sin depender de
    # que este proceso esté corriendo. OJO: si se usa --config con un
    # archivo distinto al defecto, este default igual sale del
    # config.yaml estándar -- para ese caso hay que pasar --periodo
    # explícitamente.
    cfg_buffer = cargar_config(RUTA_CONFIG).get("buffer") or {}
    p.add_argument("--retencion", type=float, default=20.0, help="Segundos guardados por variable (defecto: 10).")
    # El default de --ventana tambien sale de config.yaml (sección `buffer`),
    # igual que --periodo: asi queda a la vista, junto a `periodo_s`, para
    # quien quiera igualarlos y evitar el solape entre ciclos del EEG (ver
    # el Manual de integracion del modelo de inferencia, Seccion 3).
    p.add_argument("--ventana", type=float, default=float(cfg_buffer.get("ventana_s", 10.0)),
                   help=f"Segundos que ve cada ciclo, <= retención (defecto: config.yaml, hoy "
                        f"{cfg_buffer.get('ventana_s', 10.0)}).")
    p.add_argument("--periodo", type=float, default=float(cfg_buffer.get("periodo_s", 1.0)),
                   help=f"Segundos entre ciclos (defecto: config.yaml, hoy {cfg_buffer.get('periodo_s', 1.0)}).")
    p.add_argument("--config", type=Path, default=RUTA_CONFIG, help="Ruta de config.yaml.")
    p.add_argument("-q", "--silencioso", action="store_true",
                   help="No loguear el resumen de cada ciclo (conexión y errores se siguen mostrando).")

    # Los defaults de estos 4 salen de config.yaml (sección `modelo`), no
    # de una constante en el código: así la pantalla puede leer el mismo
    # valor (ver VENTANA_SIN_DATOS_S/TOLERANCIA_S en pantalla/gui) sin
    # depender de que este proceso esté corriendo. OJO: si se usa
    # --config con un archivo distinto al defecto, estos defaults igual
    # salen del config.yaml estándar -- para ese caso hay que pasar los
    # 4 flags explícitamente.
    cfg_modelo = cargar_config(RUTA_CONFIG).get("modelo") or {}
    p.add_argument("--ventana-modelo", type=float, default=float(cfg_modelo.get("ventana_s", 1.0)),
                   help="Segundos de la ventana del segundo buffer, que agrega el vector de 23 features "
                        f"(defecto: config.yaml, hoy {cfg_modelo.get('ventana_s', 1.0)}).")
    p.add_argument("--periodo-modelo", type=float, default=float(cfg_modelo.get("periodo_s", 1.0)),
                   help="Cada cuántos segundos se agrega la ventana y se llama al modelo "
                        f"(defecto: config.yaml, hoy {cfg_modelo.get('periodo_s', 1.0)}).")
    p.add_argument("--protocolo-nan", choices=PROTOCOLOS_NAN, default=cfg_modelo.get("protocolo_nan", "umbral"),
                   help="Protocolo de NaN del segundo buffer, por feature fisiológica/EEG (defecto: "
                        f"config.yaml, hoy {cfg_modelo.get('protocolo_nan', 'umbral')!r}).")
    p.add_argument("--umbral-validos", type=float, default=float(cfg_modelo.get("umbral_validos", 0.5)),
                   help="Solo con --protocolo-nan umbral: fracción mínima de datos válidos en la ventana "
                        f"(defecto: config.yaml, hoy {cfg_modelo.get('umbral_validos', 0.5)}).")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logger.info("Base de tiempo: %s. Arranque del equipo: %s.",
                NOMBRE_RELOJ, fecha_de_boot().isoformat(timespec="seconds"))

    try:
        pipeline = Pipeline(args.retencion, args.ventana, args.periodo,
                             args.ventana_modelo, args.periodo_modelo, args.protocolo_nan, args.umbral_validos,
                             args.config, verboso=not args.silencioso)
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    try:
        pipeline.correr()
    except KeyboardInterrupt:
        print("\nInterrumpido.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
