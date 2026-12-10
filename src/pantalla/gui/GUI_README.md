# GUI del semáforo ROMANTIC

Pantalla táctil (PySide6) para la DFRobot HDMI IPS 7" (800x480). Vive en
`src/pantalla/gui/`. Confirma los datos del paciente y la selección de
equipos, muestra el nivel de sedación como semáforo, y un histórico
crudo de eventos.

## Correr

```bash
pip install -r requirements.txt

python -m src.pantalla.gui.app              # ventana normal, para probar en el PC
python -m src.pantalla.gui.app --kiosko     # pantalla completa sin bordes (Raspberry)
```

Necesita el broker MQTT arriba (`docker compose up -d mqtt`
o el stack completo) y, para el semáforo y el histórico, que `db/registro.db`
ya exista (lo crea `registro/registro.py` al primer evento).

## Despliegue

Corre como el servicio `pantalla` de `docker-compose.yml` (raíz del
repo), junto con el resto del stack:

```bash
docker compose up -d --build
```

Es un cliente X11 más del escritorio que ya corre en la Raspberry
(arranca solo al encender, con sesión gráfica en `DISPLAY=:0`). El
servicio `pantalla` usa una imagen aparte (`docker/Dockerfile.pantalla`,
distinta de la de gestor/registro/buffer -- ver `docker/README.md`) y
monta:

* `/tmp/.X11-unix` (socket de X11, lectura/escritura: conectarse a un
  socket Unix requiere permiso de escritura sobre el archivo).
* El `.Xauthority` del usuario del host, de solo lectura. El `hostname`
  del contenedor en `docker-compose.yml` está puesto igual al de la
  Raspberry (`romantic`) a propósito: las entradas de `.Xauthority`
  para conexiones locales quedan asociadas al hostname de la máquina
  (`xauth list` las muestra como `<hostname>/unix:0`), así que tienen
  que calzar para que la autenticación funcione.
* `./db:/app/db` de solo lectura, igual que lee el servicio `registro`.

El broker se resuelve igual que en gestor/registro/buffer, por
`MQTT_HOST=mqtt` (variable de entorno, no `localhost`).

Con `restart: unless-stopped` (la misma política que los otros 4
servicios), un reinicio de la Raspberry por lo que sea -- corte de luz
incluido -- deja todo arriba de nuevo solo, pantalla incluida, sin
ningún paso manual aparte de `docker compose up -d --build` la primera
vez.

## Pantallas

* **Principal**: el semáforo. Lee `db/registro.db` por polling (ver
  `base_datos.py`), con la leyenda de los 4 estados, el tiempo desde la
  última inferencia válida y un banner de alarma cuando corresponde. Si
  no hay una predicción válida hace menos de 5 minutos, muestra el panel
  gris de "sin datos" con la última alarma registrada.
* **Datos paciente**: vista de estado (edad/sexo/IMC confirmados, de
  solo lectura, con botón "Cambiar datos") y vista de edición. Edad e
  IMC se editan con un selector de pasos discretos (`_SelectorNumerico`,
  botones +/- grandes) -- no hay entrada de texto, los pasos son de 1
  año y 0.1 kg/m2 respectivamente. "Dar de alta" limpia los datos y
  oculta los eventos del paciente anterior.
* **Equipos**: vista de estado (equipo y estado de conexión por rol:
  Monitor/Ventilador/EEG) y vista de selección (grilla con las opciones
  de `config_gui.CATALOGO`). Solo se muestran los equipos de Marcoleta:
  los de una sede listada en `config_gui.SEDES_OCULTAS` no aparecen, y
  las casillas de configuración preferencial por sede tampoco
  (`MOSTRAR_CONFIG_PREFERENCIAL` en `pantallas/equipos.py`). BIS Vista y
  BIS Advance son dos opciones separadas (mismo driver/protocolo,
  equipos distintos de selección).
* **Histórico**: tres vistas intercambiables sobre `eventos` (hasta
  2000 filas), con botones para pasar de una a otra:
  * **Tabla**: una fila por predicción válida del modelo (0/1/2) y por
    alarma, en su lugar cronológico. La columna de tiempo muestra hace
    cuánto ocurrió cada evento respecto de ahora (recalculada en cada
    refresco, 1 s), no un cronómetro fijo desde el inicio del turno; lo
    más nuevo entra al principio de la tabla.
  * **Línea de tiempo**: la misma información como bloques de color a
    todo el alto de su banda (Agitada/Intermedia/Profunda), con una franja
    "Sin datos" cuando se acumulan 5 minutos seguidos sin predicción
    válida (ver `curva_niveles.py`).
  * **Alarmas**: solo las filas con `nivel == "WARNING"`.

El menú lateral está siempre visible, con los botones Home (la pantalla
principal), Datos paciente, Equipos e Histórico. Un "!" en Datos paciente
o en Equipos avisa que falta algo o que un equipo está desconectado.

## Estado de conexión de equipos

`pantallas/equipos.py` cruza la selección confirmada con los dos
mensajes que publica `gestor.py`, `equipos/configuracion` y
`estatus/equipos` (cada 1 s):

* **No asignado**: no hay equipo elegido para ese rol.
* **Buscando...**: hay equipo elegido, pero el gestor todavía no publica
  nada para ese rol en `equipos/configuracion`.
* **Conectado**: la entrada del rol no tiene `error` y el equipo vale `1`
  en el último `estatus/equipos` (entregó datos en los últimos 3 s).
* **Desconectado**: cualquier otro caso. El gestor sigue intentando
  reconectarlo solo; repetir la misma selección no tiene efecto.

## Persistencia

La GUI no guarda nada aparte: se apoya en que el broker corre con
`persistence true` (`docker/mosquitto/mosquitto.conf`), así que los
tópicos retenidos (`data/demografica`, `comando/seleccion_equipos`,
`comando/alta_paciente`, `equipos/configuracion`) sobreviven un reinicio
y la GUI los recibe apenas se conecta.

## Notas sobre el histórico

* El "hace" de cada fila se calcula contra `t_boot()` local. Los eventos
  de un arranque anterior de la Raspberry se descartan, porque su
  `t_boot` ya no es comparable.
* Lee las últimas 2000 filas: unos 30 minutos con una predicción por
  segundo, o menos si hay alarmas.
* Al no ser un valor fijo, no sirve para anotar a mano ni para un
  reporte impreso -- para eso está la columna `fecha` (hora de pared) de
  `db/registro.db`, no usada hoy en la GUI.
* Reconstruye toda la tabla visible en cada refresco (1 s); si en
  hardware real se nota lento con muchas filas, bajar la frecuencia de
  refresco es más seguro que tocar la lógica de orden/scroll.

## Limitaciones

* La base no separa pacientes: el alta solo oculta en la pantalla los
  eventos anteriores (marca `id_minimo` en `comando/alta_paciente`).
* Cuando falta una entrada del modelo, la pantalla principal muestra
  "Modelo: datos insuficientes..." en vez de la alarma del equipo o
  sensor que lo causa, porque lee solo el último evento. La causa se ve
  en Histórico, vista Alarmas.

## Estructura

```
app.py                  punto de entrada (--kiosko)
ventana_principal.py     arma menú + pantallas, conecta MQTT, estado "completo"
estado_mqtt.py           cliente MQTT: paciente, configuración de equipos
base_datos.py            lectura de db/registro.db (solo lectura)
config_gui.py            catálogo de equipos seleccionables y config. por sede
estilos.py               QSS y constantes de color/tamaño (800x480)
pantallas/
  menu_lateral.py         navegación
  principal.py            semáforo
  equipos.py               selección y estado de conexión
  datos_paciente.py        estado + edición de edad/sexo/IMC
  historico.py             pantalla Histórico: Tabla, Línea de tiempo y Alarmas
  curva_niveles.py         vista "Línea de tiempo" del Histórico
  texto_largo.py           truncado + "tocar para ver completo" de mensajes largos
```
