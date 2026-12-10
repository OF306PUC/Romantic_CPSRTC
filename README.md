# Estimador de sedación ROMANTIC

Código, configuración y manuales del estimador de sedación del proyecto Fondef ROMANTIC (ID24I10057).

El estimador es una Raspberry Pi 4 con pantalla táctil que se instala junto a la cama. Cada segundo lee el ventilador, el monitor de signos vitales y el BIS del paciente, entrega 23 entradas a un modelo de inferencia y muestra el nivel de sedación en un semáforo: Profunda, Intermedia o Agitada.

<p align="center">
  <img src="docs/figuras/estimador.png" alt="Estimador de sedación: pantalla táctil y puertos de conexión" width="420">
</p>

Equipos compatibles: ventilador Maquet Servo-i, monitor Philips IntelliVue MX450, MX500 o MX700, y BIS Vista o BIS Advance.

> **Importante:** el estimador funciona hoy con un modelo simulado (*dummy*): el nivel que muestra el semáforo no refleja el estado del paciente. No use el estimador en pacientes hasta que el equipo ROMANTIC conecte y valide su modelo.

## Manuales

| Manual | Para quién | Contenido |
|---|---|---|
| **[Manual de usuario](docs/manuales/manual_usuario.pdf)** | Equipo clínico | Conexión de los equipos, uso de la pantalla, alarmas y solución de problemas |
| **[Manual técnico](docs/manuales/manual_tecnico.pdf)** | Quien instale o mantenga el sistema | Arquitectura, configuración, instalación, operación y mantenimiento |
| **[Manual de integración del modelo de inferencia](docs/manuales/manual_integracion_modelo.pdf)** | Equipo de modelamiento de ROMANTIC | Formato de entrada y salida, conexión del modelo y acceso a la Raspberry |

Para ir directo a un tema:

| Si necesita | Consulte |
|---|---|
| Conectar los cables de cada equipo clínico | Manual de usuario, sección 4 |
| Empezar con un paciente nuevo | Manual de usuario, sección 7 |
| Saber qué hacer ante una alarma | Manual de usuario, sección 12 |
| Instalar el sistema en una Raspberry | Manual técnico, sección 13 |
| Cambiar la configuración | Manual técnico, sección 5 |
| Revisar el sistema o diagnosticar una falla | Manual técnico, sección 14 |
| Conectar el modelo del equipo ROMANTIC | Manual de integración, sección 4 |
| Entrar a la Raspberry por SSH | Manual de integración, sección 5 |

## Contenido

| Carpeta o archivo | Contenido |
|---|---|
| **[`docs/manuales/`](docs/manuales)** | **Los tres manuales, en PDF** |
| [`docs/figuras/`](docs/figuras) | Diagramas del sistema y foto del estimador, en PNG |
| [`src/`](src) | Código fuente |
| [`modelo/`](modelo) | Modelo de prueba (`.joblib`) y el script que lo genera. Aquí va el modelo del equipo ROMANTIC |
| [`config.yaml`](config.yaml) | Equipos, variables, tópicos MQTT, ventanas y cadencias |
| [`docker-compose.yml`](docker-compose.yml) | Los cinco servicios que corren en la Raspberry |
| [`docker/`](docker) | Dockerfiles, dependencias de cada imagen y configuración del broker ([detalle](docker/README.md)) |
| [`demo/`](demo) | Escenarios sintéticos para probar la pantalla sin equipos |
| [`sample_data/`](sample_data) | Escenarios de EEG pregrabados que usa el simulador del BIS |
| [`db/`](db) | Base de eventos. Viene vacía; `registro.db` se crea al operar |
| [`herramientas/`](herramientas) | `consultar_registro.sh` muestra los eventos de la base (ejecútelo desde la raíz) |
| [`requirements.txt`](requirements.txt) | Dependencias de Python para correr los scripts en un computador |

El código de `src/` se divide así:

| Ruta | Función |
|---|---|
| `gestor/` | Busca los equipos clínicos, los lee y publica las muestras por MQTT |
| `ventiladores/` | Driver y simulador del Servo-i |
| `monitores/` | Driver y simulador del IntelliVue |
| `eeg/` | Driver y simulador del BIS Vista y del BIS Advance |
| `buffer/` | Calcula las 23 entradas, llama al modelo y genera las alarmas |
| `registro/` | Guarda las predicciones y alarmas en `db/registro.db` |
| `pantalla/gui/` | Pantalla táctil ([detalle](src/pantalla/gui/GUI_README.md)) |
| `mqtt_pub.py`, `eventos.py`, `reloj.py` | Publicación MQTT, eventos y base de tiempo común |

## Arquitectura

Conexión de los equipos en el Hospital Clínico UC Christus Marcoleta:

![Conexión de los equipos clínicos a la Raspberry](docs/figuras/arquitectura_marcoleta.png)

Flujo interno de los datos:

![Flujo interno de los datos](docs/figuras/integracion_senales.png)

## Cómo correrlo

### En la Raspberry

```bash
docker compose up -d --build     # construye y levanta los cinco servicios
docker compose ps                # estado de cada servicio
docker compose logs -f gestor    # búsqueda y reconexión de equipos
```

La preparación de la Raspberry está en el Manual técnico, sección 13.1.

### En un computador, sin equipos clínicos

Requiere Python 3.12 y Docker. En un PC x86, cambie antes `linux/arm64` por `linux/amd64` en `docker-compose.yml`.

```bash
pip install -r requirements.txt
docker compose up -d mqtt                  # solo el broker
python src/gestor/gestor.py --simular &
python src/registro/registro.py &
python src/buffer/buffer.py &
python -m src.pantalla.gui.app
```

En la pantalla, ingrese los datos del paciente y elija un monitor, un ventilador y un BIS.

### Un equipo por separado

```bash
# simuladores
python src/ventiladores/servo_i.py --simular --duracion 60
python src/monitores/intellivue.py --simular --duracion 60
python src/eeg/bis.py --simular --duracion 30 --escenario profundo

# equipos reales
python src/ventiladores/servo_i.py --real --puerto /dev/ttyUSB0
python src/monitores/intellivue.py --real --ip <IP del monitor>
python src/eeg/bis.py --real --puerto /dev/ttyUSB0 --monitor vista
```

Con `--mqtt` publican las muestras en el broker. `--help` lista las demás opciones.

### Escenarios de demostración

Con el broker arriba:

```bash
python -m demo.generar_escenario                      # lista los escenarios
python -m demo.generar_escenario historico_completo
python -m src.pantalla.gui.app --ruta-db demo/db/registro_demo.db
python -m demo.generar_escenario reset                # limpia antes de otra demostración
```

## Autores

Carlos Valle y Aura Natale, Centro de Investigación Tecnológica en Sistemas Ciber-físicos (CPS-RTC). Sus correos están en la portada de los manuales.
