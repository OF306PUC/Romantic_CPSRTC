"""
Estilos (QSS) y constantes visuales de la GUI, para la pantalla DFRobot
IPS 7" de 800x480. 
"""
from __future__ import annotations

# -- Resolución objetivo -----------------------------------------------
ANCHO_PANTALLA = 800
ALTO_PANTALLA = 480

# -- Colores -------------------------------------------------------------
# Semáforo: naranjo/verde/celeste
COLOR_LIGERO = "#E3650C"      # Ligero / Despierto
COLOR_MODERADO = "#2E9E3F"    # Moderado / Adecuado
COLOR_PROFUNDO = "#0E9AA0"    # Profundo / Excesivo

COLOR_FONDO = "#D9D9D9"
COLOR_TEXTO_BASE = "#16213E"      # color de texto por defecto de TODA la app
COLOR_TEXTO_SOBRE_PANEL = "#FFFFFF"  # blanco: mayor contraste sobre los colores mas saturados del panel

COLOR_HEADER = "#1B3FA0"
COLOR_TEXTO_HEADER = "#FFFFFF"

COLOR_BOTON = "#A9C2E8"
COLOR_BOTON_BORDE = "#1B3FA0"
COLOR_BOTON_TEXTO = "#14274E"
COLOR_BOTON_PRESIONADO = "#8FB3DE"
COLOR_BOTON_ELEGIDO = "#1B3FA0"       # equipo seleccionado en la grilla

COLOR_BOTON_ACCION = "#C62828"        # Confirmar / Cambiar configuración
COLOR_BOTON_ACCION_TEXTO = "#FFFFFF"  # contraste ~5.6:1 sobre COLOR_BOTON_ACCION

COLOR_BOTON_DESHABILITADO = "#D6D6D6"
COLOR_TEXTO_DESHABILITADO = "#6E6E6E"   # contraste ~4.3:1 sobre COLOR_BOTON_DESHABILITADO

COLOR_TARJETA_FONDO = "#FFFFFF"
COLOR_TARJETA_BORDE = "#9A9A9A"

COLOR_OK = "#1E7A33"
COLOR_ERROR = "#B5302A"
COLOR_SIN_ASIGNAR = "#707070"

COLOR_ALARMA_FONDO = "#C7C7C7"
COLOR_ALARMA_BORDE = "#C9981E"
COLOR_ALARMA_TEXTO = "#3A3A00"

# Gris de las alarmas: el mismo para el bloque corto (<5 min seguidos)
# de la línea de tiempo, para la franja "Sin datos" que cruza las 3
# bandas (>= 5 min seguidos) y para esas mismas filas en la vista
# Tabla -- un solo gris para que se lean como un mismo estado, no como
# dos cosas distintas. Va sobre COLOR_FONDO ("#D9D9D9"), no sobre
# blanco: contraste ~4.9:1 contra el fondo y ~6.9:1 contra una tarjeta
# blanca.
COLOR_ALARMA_BLOQUE = "#5A5A5A"
COLOR_SIN_DATOS = COLOR_ALARMA_BLOQUE

# Las claves son el `predicted_class` del modelo (ver `CLASES_MODELO` en
# buffer.py): 0 = sedacion profunda, 1 = intermedia, 2 = agitada. NO es
# el mismo orden que el visual naranjo/verde/celeste de arriba.
NIVELES = {
    0: ("Profunda", COLOR_PROFUNDO),
    1: ("Intermedia", COLOR_MODERADO),
    2: ("Agitada", COLOR_LIGERO),
}

# -- Tipografía ------------------------------------------------------------
FUENTE = "Arial"
TAM_TITULO = 22          # "Nivel de sedación" en el header
TAM_TEXTO = 15           # texto general / formularios
TAM_TEXTO_GRANDE = 17    # leyenda, estado de conexión
TAM_BOTON_MENU = 14
TAM_NIVEL_SEDACION = 24  # "Nivel de sedación: Intermedia"
TAM_ALARMA = 15
TAM_TABLA = 14
TAM_BOTON_EQUIPO = 12     # botones de la grilla de equipos: nombres largos, letra algo mas chica
TAM_ESTADO_EQUIPO = 13   # "Desconectado"/"Buscando..." en la tarjeta de Equipos: a TAM_TEXTO_GRANDE se truncaba
TAM_DETALLE_EQUIPO = 12  # "Reconectando... si el problema persiste..." bajo esa misma tarjeta
TAM_CHECKBOX_PREFERENCIAL = 12  # "Configuración preferencial\nHospital ..." (3 líneas): a TAM_TEXTO_GRANDE se cortaba

QSS_GLOBAL = f"""
QWidget {{
    background-color: {COLOR_FONDO};
    color: {COLOR_TEXTO_BASE};
    font-family: {FUENTE};
    font-size: {TAM_TEXTO}pt;
}}

QLabel {{
    background: transparent;
    color: {COLOR_TEXTO_BASE};
}}

QPushButton {{
    background-color: {COLOR_BOTON};
    border: 2px solid {COLOR_BOTON_BORDE};
    border-radius: 6px;
    padding: 12px 16px;
    min-height: 48px;
    font-size: {TAM_BOTON_MENU}pt;
    font-weight: bold;
    color: {COLOR_BOTON_TEXTO};
}}
QPushButton:disabled {{
    background-color: {COLOR_BOTON_DESHABILITADO};
    color: {COLOR_TEXTO_DESHABILITADO};
    border: 2px dashed #B0B0B0;
}}
QPushButton:pressed {{
    background-color: {COLOR_BOTON_PRESIONADO};
}}
QPushButton:checked:enabled {{
    background-color: {COLOR_BOTON_ELEGIDO};
    color: white;
    border-color: {COLOR_BOTON_ELEGIDO};
}}
QPushButton#botonAccion {{
    background-color: {COLOR_BOTON_ACCION};
    border: none;
    color: {COLOR_BOTON_ACCION_TEXTO};
    font-size: {TAM_TEXTO_GRANDE}pt;
}}
QPushButton#botonAccion:pressed {{
    background-color: #A61F1F;
}}
QPushButton#botonMenuActivo {{
    background-color: {COLOR_HEADER};
    color: white;
}}
QPushButton#botonEquipo {{
    font-size: {TAM_BOTON_EQUIPO}pt;
    padding: 8px 4px;
}}
QLabel#header {{
    background-color: {COLOR_HEADER};
    color: {COLOR_TEXTO_HEADER};
    font-size: {TAM_TITULO}pt;
    font-weight: bold;
    padding: 10px;
}}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    background-color: {COLOR_TARJETA_FONDO};
    color: {COLOR_TEXTO_BASE};
    border: 1px solid #999999;
    border-radius: 4px;
    padding: 6px;
    font-size: {TAM_TEXTO_GRANDE}pt;
}}
QComboBox QAbstractItemView {{
    background-color: {COLOR_TARJETA_FONDO};
    color: {COLOR_TEXTO_BASE};
    selection-background-color: {COLOR_HEADER};
    selection-color: white;
}}
QComboBox QAbstractItemView::item {{
    min-height: 44px;
    padding: 6px 10px;
}}

QCheckBox {{
    background: transparent;
    color: {COLOR_TEXTO_BASE};
    spacing: 12px;
    font-size: {TAM_TEXTO_GRANDE}pt;
}}
QCheckBox::indicator {{
    width: 32px;
    height: 32px;
    border: 2px solid {COLOR_BOTON_BORDE};
    border-radius: 6px;
    background-color: {COLOR_TARJETA_FONDO};
}}
QCheckBox::indicator:checked {{
    background-color: {COLOR_HEADER};
    border-color: {COLOR_HEADER};
    image: none;
}}
QCheckBox::indicator:pressed {{
    background-color: {COLOR_BOTON_PRESIONADO};
}}
QCheckBox#checkPreferencial {{
    font-size: {TAM_CHECKBOX_PREFERENCIAL}pt;
}}

/* Sexo en "Datos paciente": dos botones grandes y bien separados (ver
   `_SelectorSexo` en datos_paciente.py) -- mas facil de diferenciar y
   de tocar que un desplegable angosto. */
QPushButton#botonSexo {{
    min-width: 160px;
    min-height: 64px;
    max-height: 64px;
    padding: 4px 16px;
    font-size: {TAM_TEXTO_GRANDE}pt;
}}

/* Botones +/- grandes de los selectores numéricos de pasos discretos
   (edad/IMC en "Datos paciente") */
QPushButton#botonStepper {{
    font-size: 22pt;
    font-weight: bold;
    min-width: 64px;
    min-height: 64px;
    max-width: 64px;
    max-height: 64px;
    padding: 0px;
    border-radius: 8px;
}}
QLabel#etiquetaValorStepper {{
    background-color: {COLOR_TARJETA_FONDO};
    color: {COLOR_TEXTO_BASE};
    border: 1px solid #999999;
    border-radius: 4px;
    padding: 6px;
    font-size: {TAM_TEXTO_GRANDE}pt;
    font-weight: bold;
}}

QTableWidget {{
    background-color: {COLOR_TARJETA_FONDO};
    color: {COLOR_TEXTO_BASE};
    font-size: {TAM_TABLA}pt;
    gridline-color: #BBBBBB;
}}
QTableWidget::item {{
    color: {COLOR_TEXTO_BASE};
}}
QHeaderView::section {{
    background-color: {COLOR_HEADER};
    color: white;
    font-weight: bold;
    font-size: {TAM_TABLA}pt;
    padding: 4px;
}}

/* Scrollbar vertical ancho, pensado para dedos (histórico) */
QScrollBar:vertical {{
    background: {COLOR_FONDO};
    width: 36px;
    margin: 0px;
    border-left: 1px solid #B0B0B0;
}}
QScrollBar::handle:vertical {{
    background: {COLOR_BOTON};
    border: 1px solid {COLOR_BOTON_BORDE};
    border-radius: 6px;
    min-height: 40px;
}}
QScrollBar::handle:vertical:pressed {{
    background: {COLOR_BOTON_PRESIONADO};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
}}
"""
