"""
Base de tiempo común para todos los equipos: el reloj de boot.

Las muestras NO se marcan con la hora de pared. La Raspberry no tiene
RTC: al partir arranca en una fecha cualquiera y da un salto de horas
cuando NTP sincroniza. Si eso pasa en medio de una adquisición, las
marcas de tiempo saltan con él y la alineación entre BIS (128 Hz),
ventilador (1 Hz) y monitor (1 Hz) queda inservible -- con tramos
duplicados o en retroceso.

El reloj de boot cuenta segundos desde que arrancó el equipo. Es
monótono: nunca salta, nunca retrocede, no lo toca NTP ni el cambio de
horario. Es la referencia correcta para alinear series y para medir
latencias entre equipos.

    from reloj import t_boot
    t_boot()   # -> 328535.123, segundos desde el arranque

Para mapear a hora de pared (informes, historia clínica) basta registrar
UNA vez el instante del arranque y sumar:

    hora_real = fecha_de_boot() + timedelta(seconds=t_boot())

Qué reloj se usa, por plataforma:

  * Linux (la Raspberry): CLOCK_BOOTTIME, que incluye el tiempo que el
    equipo estuvo suspendido. Coincide con /proc/uptime.
  * macOS (desarrollo): CLOCK_MONOTONIC, que en Darwin también cuenta el
    tiempo suspendido.
  * Cualquier otro: time.monotonic(), cuyo origen puede no ser el
    arranque. En ese caso los valores siguen siendo monótonos y
    comparables entre sí dentro del mismo equipo, que es lo que importa
    para alinear.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

if hasattr(time, "CLOCK_BOOTTIME"):          # Linux
    _RELOJ, NOMBRE_RELOJ = time.CLOCK_BOOTTIME, "CLOCK_BOOTTIME"
elif hasattr(time, "CLOCK_MONOTONIC"):       # macOS y resto de POSIX
    _RELOJ, NOMBRE_RELOJ = time.CLOCK_MONOTONIC, "CLOCK_MONOTONIC"
else:                                        # Windows
    _RELOJ, NOMBRE_RELOJ = None, "time.monotonic"


def t_boot() -> float:
    """Segundos transcurridos desde el arranque del equipo."""
    return time.monotonic() if _RELOJ is None else time.clock_gettime(_RELOJ)


def fecha_de_boot() -> datetime:
    """Hora de pared del arranque, para traducir `t_boot()` a fecha real.

    Ojo: se calcula como (ahora - t_boot), así que hereda el error del
    reloj de pared en ese instante. Conviene consultarla DESPUÉS de que
    NTP haya sincronizado, y registrarla una sola vez."""
    return datetime.now() - timedelta(seconds=t_boot())
