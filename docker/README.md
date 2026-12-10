# docker

Configuración de los contenedores. El compose vive en la **raíz del
repo**; acá quedan el Dockerfile y los archivos que se montan.

    docker-compose.yml               <- raíz: broker + gestor + registro + buffer + pantalla
    docker/Dockerfile                imagen común de gestor/registro/buffer
    docker/requirements-adquisicion.txt
    docker/Dockerfile.pantalla        imagen aparte de la GUI (PySide6 + X11)
    docker/requirements-pantalla.txt
    docker/mosquitto/mosquitto.conf

## Compose

`docker-compose.yml` levanta todo en contenedores (lo que corre en la
Raspberry). Para desarrollo en el host basta con el broker:
`docker compose up -d mqtt`.

## Stack completo

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f gestor
docker compose exec mqtt mosquitto_sub -t 'data/#' -v   # ver el tráfico
docker compose down
```

El broker publica el 1883 en el host, porque el gestor usa la red del
host (`network_mode: host`) y llega a él por `localhost`. Registro,
buffer y pantalla usan la red interna de compose (`MQTT_HOST=mqtt`).

## Una sola imagen para todos los servicios

`docker/Dockerfile` sirve al gestor, al registro y al buffer: el
contenido es idéntico (mismo `src/`, misma config, mismas dependencias)
y lo único que cambia es el comando, que define cada servicio en el
compose. Los tres equipos (ventilador, monitor, EEG) no son servicios
aparte: los adquiere el gestor, un hilo por equipo.

Las dependencias son `docker/requirements-adquisicion.txt`, NO el
`requirements.txt` de la raíz: ese trae además matplotlib, pandas y
PySide6, que estos servicios no usan. La imagen incluye la carpeta
`modelo/`, con el `.joblib` que carga el buffer.

`pantalla` (la GUI) NO comparte esta imagen: usa `docker/Dockerfile.pantalla`
aparte, con PySide6 y las librerías de sistema que pide Qt/X11 (`libGL`,
`libxcb*`...).

## La pantalla (GUI)

`pantalla` corre como un cliente X11 más del escritorio que ya tiene la
Raspberry corriendo (sesión gráfica en `DISPLAY=:0`, arrancada sola al
encender). El servicio monta:

* `/tmp/.X11-unix` (el socket de X11, en lectura/escritura: conectarse
  a un socket Unix requiere permiso de escritura sobre el archivo).
* El `.Xauthority` del usuario del host, de solo lectura. El `hostname`
  del contenedor está puesto igual al de la Raspberry (`romantic`): las
  entradas de `.Xauthority` para conexiones locales quedan asociadas al
  hostname de la máquina (`xauth list` las muestra como
  `<hostname>/unix:0`), así que tienen que calzar.
* `./db:/app/db`, de solo lectura, el mismo volumen que ya usa
  `registro`.

Si en alguna Raspberry del proyecto el usuario o el hostname no son
`romantic`, hay que ajustar la ruta del `.Xauthority` y el `hostname`
del servicio en `docker-compose.yml` a los valores reales de esa
máquina.

## Plataforma

El compose fija `platform: linux/arm64` en todos los servicios, que es
la Raspberry Pi 4 con SO de 64 bits. Así la imagen que se construye en
el Mac es la misma que corre en el Pi, en vez de depender de la
arquitectura de quien haga el build.

| Destino | Valor |
|---|---|
| Raspberry Pi OS 64 bits (lo que se usa) | `linux/arm64` |
| Raspberry Pi OS 32 bits | `linux/arm/v7` |
| PC x86 | `linux/amd64` |

En un Mac con Apple Silicon `arm64` es nativo, así que no hay emulación
ni build lento. Desde un Mac Intel o un PC sí va a emular con QEMU.

## El broker no está en localhost

Dentro de un contenedor `localhost` es el contenedor mismo, así que el
`host: 127.0.0.1` de `config.yaml` no sirve. El compose pasa
`MQTT_HOST=mqtt` (el nombre del servicio; `localhost` en el gestor, que
usa la red del host) y `src/mqtt_pub.py` le da prioridad al entorno
sobre el archivo. Las variables son `MQTT_HOST`,
`MQTT_PORT`, `MQTT_USER` y `MQTT_PASSWORD` -- las dos últimas evitan
dejar credenciales escritas en el YAML.

## Equipos reales

El servicio `gestor` de `docker-compose.yml` ya viene configurado para
los equipos reales:

* **Equipos serie (BIS, Servo-i)**: monta `/dev` con las
  `device_cgroup_rules` de los seriales USB y, como el contenedor no
  corre como root, agrega con `group_add` el grupo dueño de los puertos
  en el host. Si `stat -c %g /dev/ttyUSB0` muestra un grupo que no está
  en la lista, hay que agregarlo. Se monta todo `/dev` porque el
  gestor busca en qué puerto está cada equipo, y lo vuelve a buscar si
  un adaptador reaparece con otro nombre.
* **Monitor (LAN)**: por defecto se detecta solo (primero por los leases
  DHCP de la Raspberry y, si no aparece ahí, por el Connect Indication;
  ver `src/monitores/descubrimiento_intellivue.py`); si hace falta
  fijar la IP a mano, agregar `--ip-monitor <IP del monitor>` al
  comando. Sale por la red del host, no hay que tocar `network_mode`.
* Para probar sin hardware, agregar `--simular` al `command`.

## Levantar el broker

```bash
docker compose up -d mqtt
docker compose logs -f mqtt
docker compose stop mqtt
```

Los scripts que corren en el host lo alcanzan en `localhost:1883`, que
es lo que declara
`config.yaml`:

```yaml
mqtt:
  host: 127.0.0.1
  port: 1883
```

## Probar que llegan los datos

Con el broker arriba, publicar desde el host:

```bash
python src/gestor/gestor.py --simular
mosquitto_pub -r -t comando/seleccion_equipos \
    -m '{"eeg": "bis_vista", "ventilador": "servo_i", "monitor": "intellivue"}'
```

O un equipo suelto, sin gestor: `python src/ventiladores/servo_i.py --mqtt`.

## Qué se persiste

El broker corre con `persistence true`: guarda los mensajes retenidos
(paciente, selección de equipos, su asignación y la marca de alta) en
`docker/mosquitto/data` cada 10 s (`autosave_interval`), para que
sobrevivan un reinicio. La telemetría (`data/#`) no se guarda. El log va
a stdout.

## Seguridad

El broker acepta conexiones anónimas (`allow_anonymous true`), acorde a
`mqtt.username: null` en `config.yaml`, y `docker-compose.yml` publica su
puerto en todas las interfaces de la Raspberry (`"1883:1883"`).
**Cualquiera en la misma red puede suscribirse a `data/#` y leer las
señales del paciente.**

Antes del uso clínico hay que cerrar ese acceso. Lo más simple es
publicar el puerto solo en loopback, con `"127.0.0.1:1883:1883"` en
`docker-compose.yml`: los servicios siguen funcionando, porque el gestor
usa la red del host y el resto, la red interna. La alternativa es agregar
autenticación:

```bash
docker compose exec mqtt mosquitto_passwd -c -b /mosquitto/config/passwd romantic <clave>
```

y en `mosquitto.conf`:

```
allow_anonymous false
password_file /mosquitto/config/passwd
```

(más el volumen para el archivo `passwd`, y `username`/`password` en
`config.yaml`).

## Tópicos

Los define `config.yaml`, uno por equipo:

| Equipo                       | Tópico            |
|------------------------------|-------------------|
| `bis_vista` / `bis_advance`  | `data/eeg`        |
| `servo_i`                    | `data/ventilador` |
| `intellivue`                 | `data/monitor`    |

El consumidor se suscribe a `data/#` (ver `docs/figuras/integracion_senales.png`).
