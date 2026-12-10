# Imagen común de los servicios del proyecto (gestor, registro, buffer).
#
# Es una sola imagen porque el contenido es idéntico: el mismo src/, la
# misma config y las mismas dependencias. Lo que cambia es el comando, y
# eso lo define cada servicio en docker-compose.yml.
#
# El contexto de build es la RAÍZ del repo, no esta carpeta:
#   docker build -f docker/Dockerfile -t romantic-adquisicion .
#
# Para construir en un Mac destinado a la Raspberry:
#   docker build --platform linux/arm64 -f docker/Dockerfile .

FROM python:3.12-slim

# Sin buffer: los logs salen en `docker compose logs` al momento, no
# cuando se llena el buffer de stdout (crítico a 1 Hz).
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Las dependencias primero, en su propia capa: cambiar código no obliga
# a reinstalar pip.
COPY docker/requirements-adquisicion.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY config.yaml ./config.yaml

# .joblib del modelo (hoy, el de prueba -- ver modelo/entrenar_modelo_prueba.py).
# ejecutar_modelo_inferencia() en src/buffer/buffer.py lo busca en
# /app/modelo/modelo_inferencia.joblib (RUTA_MODELO_INFERENCIA), relativo a
# este mismo WORKDIR. Al conectar el modelo real, el .joblib real
# también tiene que quedar dentro de esta carpeta para que la imagen lo
# incluya.
COPY modelo/ ./modelo/

# bis.py (EEG) lee un escenario de aca (ver .dockerignore -- sample_data)
# para generar la simulacion.
COPY sample_data/eeg_escenarios.csv ./sample_data/eeg_escenarios.csv
COPY sample_data/eeg_escenarios_meta.json ./sample_data/eeg_escenarios_meta.json

# Sin root. Para los equipos reales por RS-232 hay que además darle
# acceso a los puertos serie: ver lo comentado en el servicio `gestor`
# de docker-compose.yml.
RUN useradd --create-home --uid 1000 romantic \
    && chown -R romantic:romantic /app
USER romantic

# Por defecto el gestor con los simuladores; docker-compose.yml lo
# sobrescribe por servicio.
CMD ["python", "src/gestor/gestor.py", "--simular"]
