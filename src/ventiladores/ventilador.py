"""
Lectura simple del Maquet Servo-i por RS-232, modo BASIC del CIE.

Referencia: "SERVO-i / SERVO-s Computer Interface Emulator, Reference
Manual" rev 09 (manual.pdf en la raíz del repo):

  * 4.4  Puerto: 9600 baud, 8 bits, paridad par, 1 stop (8E1).
  * 5.10 HO<EOT>          -> "900PCI"  (deja el CIE en modo BASIC)
  * 5.7  DB<n1>..<n32>    -> "*"       canales de respiración, 2 dígitos c/u
  * 5.11 RB<EOT>          -> 4 dígitos por canal, de la última respiración
                             completa. ER10 si el equipo está en Standby.
  * 4.6  9999 = valor faltante. Errores "ERnn".
  * 4.9.1 valor = (crudo - 2048) * 4.883 / factor_de_escala   [mV -> unidad]

El manual CIE exige: no usarlo como sistema de alarma remoto, verificar
los valores contra el ventilador, y desarrollar con pulmón de prueba.

Uso:
    python src/ventiladores/ventilador.py --puerto /dev/ttyUSB0
"""
import argparse
import time

import serial

EOT = b"\x04"
FALTANTE = "9999"

# nombre: (canal, factor de escala en mV/unidad, multiplicador final)
# Tabla 4.9.1 del manual. Los volúmenes vienen en L y se pasan a mL.
CANALES = {
    "fr":         (8,  50.0,   1.0),     # Resp. rate calc, b/min
    "vent_vti":   (1,  5000.0, 1000.0),  # Insp. tidal vol., L -> mL
    "vent_vte":   (3,  5000.0, 1000.0),  # Exp. tidal vol., L -> mL
    "vent_mve":   (10, 200.0,  1.0),     # Exp. minute vol., L/min
    "vent_ppeak": (9,  50.0,   1.0),     # Peak pressure, cmH2O
    "vent_pmean": (11, 50.0,   1.0),     # Mean airway pressure, cmH2O
    "vent_pplat": (7,  50.0,   1.0),     # Pause pressure, cmH2O
    "vent_peep":  (29, 100.0,  1.0),     # End exp. pressure, cmH2O
    "vent_fio2":  (4,  50.0,   1.0),     # O2-concentration, %
}
# El modo BASIC no tiene volumen minuto inspirado: se calcula VTi x FR.


def convertir(crudo: str, escala: float, mult: float):
    if crudo == FALTANTE:
        return None
    return round((int(crudo) - 2048) * 4.883 / escala * mult, 2)


class Ventilador:
    def __init__(self, puerto, baud=9600, timeout=1.0):
        self.ser = serial.Serial(puerto, baud, bytesize=8, parity="E",
                                 stopbits=1, timeout=timeout)
        self.nombres = list(CANALES)

    def comando(self, cmd: str) -> str:
        """Manda `cmd` + EOT y devuelve la respuesta sin el EOT."""
        self.ser.reset_input_buffer()
        self.ser.write(cmd.encode("ascii") + EOT)
        resp = self.ser.read_until(EOT)
        if not resp.endswith(EOT):
            raise TimeoutError(f"Sin respuesta a {cmd!r} (recibido {resp!r})")
        resp = resp[:-1].decode("ascii", "replace")
        if resp.startswith("ER"):
            raise RuntimeError(f"{cmd!r} -> {resp}")
        return resp

    def conectar(self):
        self.ser.write(EOT)                     # descarta basura a medias en el CIE
        self.ser.read_until(EOT)
        print("HO ->", self.comando("HO"))
        lista = "".join(f"{CANALES[n][0]:02d}" for n in self.nombres)
        print(f"DB{lista} ->", self.comando("DB" + lista))
        time.sleep(0.5)                         # 5.7: la tabla se activa en <= 500 ms

    def leer(self) -> dict:
        resp = self.comando("RB")
        if len(resp) != 4 * len(self.nombres):
            raise RuntimeError(f"RB con largo inesperado: {resp!r}")
        datos = {}
        for i, nombre in enumerate(self.nombres):
            _, escala, mult = CANALES[nombre]
            datos[nombre] = convertir(resp[4 * i:4 * i + 4], escala, mult)
        vti, fr = datos["vent_vti"], datos["fr"]
        datos["vent_mvi"] = round(vti * fr / 1000, 2) if vti is not None and fr is not None else None
        return datos

    def close(self):
        self.ser.close()


def main():
    p = argparse.ArgumentParser(description="Lee el Servo-i por RS-232 (CIE BASIC) a 1 Hz.")
    p.add_argument("--puerto", default="/dev/ttyUSB0")
    p.add_argument("--periodo", type=float, default=1.0)
    args = p.parse_args()

    v = Ventilador(args.puerto)
    columnas = ["fr", "vent_vti", "vent_vte", "vent_mvi", "vent_mve",
                "vent_ppeak", "vent_pmean", "vent_pplat", "vent_peep", "vent_fio2"]
    try:
        v.conectar()
        print("hora    " + "".join(f"{c:>11}" for c in columnas))
        while True:
            t0 = time.monotonic()
            try:
                d = v.leer()
                print(time.strftime("%H:%M:%S") + "".join(f"{str(d[c]):>11}" for c in columnas))
            except (TimeoutError, RuntimeError) as e:
                print("Error:", e)
            time.sleep(max(0.0, args.periodo - (time.monotonic() - t0)))
    except KeyboardInterrupt:
        pass
    finally:
        v.close()


if __name__ == "__main__":
    main()
