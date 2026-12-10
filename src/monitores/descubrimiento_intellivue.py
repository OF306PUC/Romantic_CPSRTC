"""
Autodetección del monitor Philips IntelliVue en la LAN: escucha el
mensaje "Connect Indication" que el propio monitor manda solo, por su
cuenta, apenas consigue IP -- sin que el operador tenga que ingresarla
a mano cada vez que cambia el monitor conectado al cable.

Formato del mensaje verificado contra el manual oficial Philips "Data
Export Interface Programming Guide" (secciones "UDP Port Number",
"Device Discovery Messages / CONNECT INDICATION EVENT", el ejemplo de
bytes de "Data Export Protocol Examples" y "Attribute: Protocol
Support").

Por qué funciona sin saber la IP de antemano
---------------------------------------------
El monitor manda este mensaje por su cuenta (broadcast de subred, o
multicast según su config de red) al puerto UDP 24005, repitiéndolo
cada 4 s al principio y duplicando el periodo hasta un máximo de 64 s,
mientras no tenga una asociación activa con ninguna central. Dos datos
nos interesan:

  * la IP del monitor: no hay que parsearla del contenido, es
    directamente la IP de origen del datagrama UDP que llega;
  * el puerto del Data Export: SÍ viene en el contenido, dentro de la
    lista de atributos del mensaje (`ConnectIndInfo`), en el atributo
    "Protocol Support" -- una lista de protocolos soportados por el
    monitor, de la que buscamos la entrada marcada como el protocolo
    de Data Export sobre UDP.

Estructura del mensaje (verificada byte a byte contra el ejemplo del
manual, "CONNECT INDICATION EVENT"):

    Nomenclature            u_32                       4 bytes
    ROapdus                 ro_type(u_16) + length(u_16)   4 bytes
    ROIVapdu                invoke_id(u_16) + command_type(u_16)
                             + length(u_16)              6 bytes
    EventReportArgument:
        ManagedObjectId      m_obj_class(u_16) + context_id(u_16)
                             + handle(u_16)              6 bytes
        RelativeTime         event_time (u_32)           4 bytes
        OIDType              event_type (u_16)           2 bytes
        u_16                 length                      2 bytes
    ConnectIndInfo (AttributeList)         resto del mensaje

Es decir, los primeros 28 bytes del datagrama son el encabezado fijo;
de ahí en adelante viene la lista de atributos (`ConnectIndInfo`).

Dentro de esa lista, cada entrada sigue el patrón TLV que se repite en
todo el protocolo Data Export (igual que `AttributeIdList` o
`ModificationList`): `OIDType attribute_id (u_16)` + `u_16 length` +
`length` bytes de valor. No tenemos el código numérico exacto de
`NOM_ATTR_PCOL_SUPPORT` (esa tabla no se pudo conseguir del manual), así
que el atributo "Protocol Support" no se busca por su ID sino por su
contenido: es, a su vez, una lista con el mismo patrón count+length
(`ProtoSupport`), de entradas de 8 bytes (`ProtoSupportEntry`):

    appl_proto (u_16) + trans_proto (u_16) + port_number (u_16)
    + options (u_16)

y la entrada que nos sirve es la que tiene `appl_proto == AP_ID_DATA_OUT
(5)` y `trans_proto == TP_ID_UDP (1)` -- de ahí sacamos `port_number`.

Uso:

    from monitores.descubrimiento_intellivue import descubrir_monitor

    resultado = descubrir_monitor(timeout_s=75.0)
    if resultado is not None:
        ip, puerto = resultado
        ...
"""
from __future__ import annotations

import logging
import socket
import struct
import sys
from pathlib import Path
from typing import Optional, Tuple

# `reloj` vive en src/, un nivel más arriba.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reloj import t_boot  # noqa: E402

logger = logging.getLogger("romantic.descubrimiento_intellivue")

PUERTO_CONNECT_INDICATION = 24005   # puerto UDP donde el monitor manda el Connect Indication
TIMEOUT_DEFECTO_S = 75.0            # > 64 s: el periodo de reenvío máximo del monitor (RFC 951)

AP_ID_DATA_OUT = 5   # "Data Export" dentro de Protocol Support
TP_ID_UDP = 1        # transporte UDP dentro de Protocol Support

# Bytes del encabezado antes de ConnectIndInfo (la lista de atributos):
# Nomenclature(4) + ROapdus(4) + ROIVapdu(6) + EventReportArgument sin
# el AttributeList (ManagedObjectId 6 + RelativeTime 4 + OIDType 2 +
# u_16 length 2 = 14). Verificado contra el ejemplo de bytes del manual.
_LARGO_ENCABEZADO = 4 + 4 + 6 + 14   # = 28


def _puerto_data_export(lista_atributos: bytes) -> Optional[int]:
    """Recorre `ConnectIndInfo` (TLV: `attribute_id` u_16 + `length` u_16
    + valor, repetido) buscando el atributo Protocol Support e
    identificando en él la entrada del Data Export sobre UDP. No depende
    de conocer el código numérico de `NOM_ATTR_PCOL_SUPPORT`: se
    reconoce por su contenido, no por su ID."""
    i = 0
    n = len(lista_atributos)
    while i + 4 <= n:
        _attr_id, largo = struct.unpack_from(">HH", lista_atributos, i)
        valor = lista_atributos[i + 4: i + 4 + largo]
        i += 4 + largo
        if len(valor) < 4:
            continue
        # ¿Es un ProtoSupport? { u_16 count; u_16 length; entradas de 8 bytes }
        _count, largo_entradas = struct.unpack_from(">HH", valor, 0)
        entradas = valor[4: 4 + largo_entradas]
        for j in range(0, len(entradas) - 7, 8):
            appl_proto, trans_proto, puerto, _opciones = struct.unpack_from(">HHHH", entradas, j)
            if appl_proto == AP_ID_DATA_OUT and trans_proto == TP_ID_UDP:
                return puerto
    return None


RUTA_LEASES = Path("/var/lib/NetworkManager/dnsmasq-eth0.leases")
OUI_PHILIPS = ("00:09:fb",)   # prefijos MAC de Philips Medical Systems


def ip_desde_leases(ruta: Path = RUTA_LEASES) -> Optional[str]:
    """IP del monitor según los leases del DHCP de eth0 (dnsmasq de
    NetworkManager, modo "shared"). El monitor pide IP a la Raspberry, así
    que su lease queda ahí aunque nunca mande el Connect Indication.

    Formato dnsmasq, una línea por lease:
        <expira_epoch> <mac> <ip> <hostname|*> <client-id|*>

    Elige el lease con MAC Philips (`OUI_PHILIPS`) que expira más tarde (el
    más reciente); si no hay ninguno Philips pero hay un único lease, usa
    ese (el cable de eth0 va directo al monitor). None si no hay nada."""
    try:
        lineas = ruta.read_text().splitlines()
    except OSError as e:
        logger.info("No se pudo leer %s: %s", ruta, e)
        return None
    leases = []
    for linea in lineas:
        campos = linea.split()
        if len(campos) >= 3 and campos[0].isdigit():
            leases.append((int(campos[0]), campos[1].lower(), campos[2]))
    philips = [l for l in leases if l[1].startswith(OUI_PHILIPS)]
    candidatos = philips or (leases if len(leases) == 1 else [])
    if not candidatos:
        logger.info("%s: ningún lease de un IntelliVue (%d leases).", ruta, len(leases))
        return None
    _expira, mac, ip = max(candidatos)
    logger.info("Monitor por lease DHCP: %s (MAC %s).", ip, mac)
    return ip


def descubrir_monitor(
    timeout_s: float = TIMEOUT_DEFECTO_S,
    puerto_escucha: int = PUERTO_CONNECT_INDICATION,
) -> Optional[Tuple[str, int]]:
    """Escucha el Connect Indication del IntelliVue y devuelve
    `(ip, puerto)` del Data Export del primer monitor que se anuncie, o
    `None` si no llegó nada reconocible en `timeout_s`. Bloqueante:
    pensado para llamarse desde el hilo de adquisición del rol
    "monitor", igual que una sonda serie más (ver `gestor.py`)."""
    logger.info("Escuchando el Connect Indication del IntelliVue en el puerto UDP %d (hasta %.0f s)...",
                puerto_escucha, timeout_s)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", puerto_escucha))
        limite = t_boot() + timeout_s
        while True:
            restante = limite - t_boot()
            if restante <= 0:
                break
            sock.settimeout(restante)
            try:
                payload, (ip_origen, _puerto_origen) = sock.recvfrom(65535)
            except socket.timeout:
                break
            if len(payload) <= _LARGO_ENCABEZADO:
                continue
            puerto = _puerto_data_export(payload[_LARGO_ENCABEZADO:])
            if puerto is not None:
                logger.info("Monitor encontrado en %s, Data Export en el puerto %d.", ip_origen, puerto)
                return ip_origen, puerto
            logger.info("Llegó un paquete al puerto %d desde %s, pero no se reconoció un Protocol Support "
                        "con el Data Export (se ignora).", puerto_escucha, ip_origen)
    logger.warning("No se detectó ningún IntelliVue en la red (nada reconocible en el puerto %d en %.0f s).",
                   puerto_escucha, timeout_s)
    return None
