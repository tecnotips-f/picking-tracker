import os
import platform
import re
from datetime import datetime
from pathlib import Path
from fpdf import FPDF

from calculator import calcular_retenciones_por_registros


def _fmt_moneda(valor):
    return f"$ {float(valor):,.0f}".replace(",", ".")


def _obtener_carpeta_salida():
    """Guarda en Mis Documentos en Windows y en /storage/emulated/0/Documents en Android."""
    if platform.system() == "Windows":
        docs = Path.home() / "Documents"
        docs.mkdir(parents=True, exist_ok=True)
        return docs

    rutas_candidatas = [
        Path("/storage/emulated/0/Documents"),
        Path("/sdcard/Documents"),
        Path.home() / "Documents",
    ]
    for ruta in rutas_candidatas:
        try:
            ruta.mkdir(parents=True, exist_ok=True)
            if ruta.is_dir() and os.access(ruta, os.W_OK):
                return ruta
        except Exception:
            pass

    flet_dir = os.environ.get("FLET_APP_STORAGE_DATA") or os.environ.get("FLET_APP_STORAGE_TEMP")
    if flet_dir:
        p = Path(flet_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    return Path.cwd()


def _resolver_ruta_logo(nombre="tecnotips_emblema.png"):
    """Busca el logo de Tecnotips en rutas locales y de Flet/Android."""
    candidatas = [
        Path(__file__).resolve().parent / nombre,
        Path(__file__).resolve().parent / "assets" / nombre,
        Path.cwd() / nombre,
        Path.cwd() / "assets" / nombre,
    ]
    flet_dir = os.environ.get("FLET_APP_STORAGE_DATA")
    if flet_dir:
        candidatas.append(Path(flet_dir) / nombre)
        candidatas.append(Path(flet_dir) / "assets" / nombre)
    for ruta in candidatas:
        if ruta.is_file():
            return str(ruta)
    return None


def _deducir_tarifas_fila(tipo, skus, arts, ingreso, km_recorridos, tarifas_vigentes, km_ida=0.0, km_vuelta=0.0):
    """Calcula la tarifa por pedido, detalle unitario y adicional por km (ida y vuelta reales si existen)."""
    tipo_cap = str(tipo).strip().capitalize()
    if tipo_cap not in tarifas_vigentes:
        tipo_cap = "Picking"

    t_cfg = tarifas_vigentes[tipo_cap]
    base_vigente = float(t_cfg.get("base", 0.0))
    unidad_vigente = float(t_cfg.get("unidad", 0.0))
    km_cfg = tarifas_vigentes.get("Kilometro", {"base": 117.0, "unidad": 117.0})
    t_ida = float(km_cfg.get("base", 117.0))
    t_vuelta = float(km_cfg.get("unidad", 117.0))

    skus_int = int(skus or 0)
    arts_int = int(arts or 0)
    ingreso_val = float(ingreso or 0.0)

    if tipo_cap == "Picking":
        cant_aplicable = skus_int
        etiqueta_cant = f"{skus_int} SKU x {_fmt_moneda(unidad_vigente)}"
        adicional_km = 0.0
        km_val = 0.0
    else:
        cant_aplicable = arts_int
        etiqueta_cant = f"{arts_int} Cant. x {_fmt_moneda(unidad_vigente)}"
        ki = max(0.0, float(km_ida or 0.0))
        kv = max(0.0, float(km_vuelta or 0.0))
        if ki > 0 or kv > 0:
            km_val = round(ki + kv, 2)
            adicional_km = ki * t_ida + kv * t_vuelta
            etiqueta_cant += f" + {ki:g}i/{kv:g}v km"
        else:
            km_val = max(0.0, float(km_recorridos or 0.0))
            adicional_km = km_val * (t_ida + t_vuelta)
            if km_val > 0:
                etiqueta_cant += f" + {km_val:g}km"

    calculado_vigente = base_vigente + (cant_aplicable * unidad_vigente) + adicional_km
    if abs(calculado_vigente - ingreso_val) <= 1.0:
        base_aplicada = base_vigente
    else:
        base_aplicada = max(0.0, ingreso_val - (cant_aplicable * unidad_vigente) - adicional_km)

    return base_aplicada, etiqueta_cant, km_val, ingreso_val


# (clave, título, ancho mm, alineación). Suma de anchos = 273 mm (A4 horizontal con márgenes de 12 mm)
COLUMNAS = [
    ("n", "N", 10, "C"),
    ("fecha", "Fecha", 22, "C"),
    ("hora", "Hora", 13, "C"),
    ("sg", "SG", 64, "L"),
    ("tipo", "Tipo", 20, "C"),
    ("skus", "SKUs", 14, "R"),
    ("cant", "Cant.", 14, "R"),
    ("km", "Km", 14, "R"),
    ("base", "Tarifa Base", 24, "R"),
    ("detalle", "Detalle Variable / Ruta", 44, "R"),
    ("total", "Total", 34, "R"),
]
ANCHO = {clave: ancho for clave, _t, ancho, _a in COLUMNAS}

ALTO_FILA_MIN = 7.0    # mm, fila de una sola línea
ALTO_LINEA_SG = 4.2    # mm por línea cuando el SG se parte en varias


def _partir_texto(pdf, texto, ancho_util):
    if pdf.get_string_width(texto) <= ancho_util:
        return [texto]
    lineas, actual = [], ""
    for tramo in re.split(r"(?<=-)", texto):
        if pdf.get_string_width(actual + tramo) <= ancho_util:
            actual += tramo
            continue
        if actual:
            lineas.append(actual)
            actual = ""
        while pdf.get_string_width(tramo) > ancho_util and len(tramo) > 1:
            n = len(tramo)
            while n > 1 and pdf.get_string_width(tramo[:n]) > ancho_util:
                n -= 1
            lineas.append(tramo[:n])
            tramo = tramo[n:]
        actual = tramo
    if actual:
        lineas.append(actual)
    return lineas or [texto]


class _ReportePDF(FPDF):
    def __init__(self, titulo_periodo, usuario, ruta_logo=None):
        super().__init__(orientation="L", unit="mm", format="A4")
        self.titulo_periodo = titulo_periodo
        self.usuario = usuario
        self.ruta_logo = ruta_logo

    def header(self):
        x_texto = 12
        y_inicio = self.get_y()
        if self.ruta_logo:
            try:
                self.image(self.ruta_logo, x=12, y=y_inicio + 1, w=36, h=13)
                x_texto = 52
            except Exception:
                x_texto = 12

        self.set_xy(x_texto, y_inicio)
        self.set_font("Helvetica", "B", 16)
        self.set_text_color(26, 35, 126)
        self.cell(0, 9, "Gestión de Pedidos", new_x="LMARGIN", new_y="NEXT", align="L")

        self.set_x(x_texto)
        self.set_font("Helvetica", "", 10)
        self.set_text_color(60, 60, 60)
        nombre_u = str(self.usuario.get("nombre", ""))
        rut_u = str(self.usuario.get("rut", ""))
        emitido = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.cell(
            0,
            6,
            f"Operador: {nombre_u} ({rut_u})   |   Período: {self.titulo_periodo}   |   Emitido: {emitido}",
            new_x="LMARGIN",
            new_y="NEXT",
            align="L",
        )
        # Asegura espacio suficiente bajo el logo (13 mm) y texto (15 mm)
        self.set_y(max(self.get_y(), y_inicio + 16))
        self.ln(2)

        self.set_fill_color(26, 35, 126)
        self.set_text_color(255, 255, 255)
        self.set_font("Helvetica", "B", 9)
        for _clave, titulo, ancho, al in COLUMNAS:
            self.cell(ancho, 8, titulo, border=1, align=al, fill=True)
        self.ln()

    def footer(self):
        self.set_y(-12)
        self.set_font("Helvetica", "I", 8)
        self.set_text_color(120, 120, 120)
        self.cell(0, 8, f"Control de Picking - Página {self.page_no()}/{{nb}}", align="C")


def generar_pdf_consulta(registros, usuario, titulo_periodo, tarifas_vigentes, tramos_retencion=None):
    """
    registros: filas de DatabaseManager.obtener_pedidos_por_rango:
    (id, fecha, sg, tipo, skus, articulos, ingreso, km, sincronizado, hora, km_ida, km_vuelta)
    """
    if not registros:
        return None

    ruta_logo = _resolver_ruta_logo()
    pdf = _ReportePDF(titulo_periodo=titulo_periodo, usuario=usuario, ruta_logo=ruta_logo)
    pdf.set_margins(12, 12, 12)
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.alias_nb_pages()
    pdf.add_page()

    total_pedidos = len(registros)
    suma_skus = 0
    suma_cantidades = 0
    suma_km = 0.0
    suma_total = 0.0

    pdf.set_font("Helvetica", "", 8.5)
    pdf.set_text_color(20, 20, 20)

    for idx, fila in enumerate(registros):
        fecha, sg, tipo, skus, arts, ingreso = fila[1], fila[2], fila[3], fila[4], fila[5], fila[6]
        km_reg = float(fila[7] or 0.0) if len(fila) > 7 else 0.0
        hora = str(fila[9] or "").strip() if len(fila) > 9 else ""
        km_ida = float(fila[10] or 0.0) if len(fila) > 10 else 0.0
        km_vuelta = float(fila[11] or 0.0) if len(fila) > 11 else 0.0
        consecutivo = total_pedidos - idx

        skus_int = int(skus or 0)
        arts_int = int(arts or 0)
        base_ap, detalle_var, km_val, total_fila = _deducir_tarifas_fila(
            tipo, skus_int, arts_int, ingreso, km_reg, tarifas_vigentes, km_ida=km_ida, km_vuelta=km_vuelta
        )

        suma_skus += skus_int
        suma_cantidades += arts_int
        suma_km += km_val
        suma_total += total_fila

        lineas_sg = _partir_texto(pdf, str(sg), ANCHO["sg"] - 2)
        alto_fila = max(ALTO_FILA_MIN, len(lineas_sg) * ALTO_LINEA_SG + 2.8)
        if pdf.will_page_break(alto_fila):
            pdf.add_page()
            pdf.set_font("Helvetica", "", 8.5)
        pdf.set_text_color(20, 20, 20)

        if idx % 2 == 1:
            pdf.set_fill_color(240, 242, 250)
            fill = True
        else:
            pdf.set_fill_color(255, 255, 255)
            fill = False

        valores = {
            "n": str(consecutivo),
            "fecha": str(fecha),
            "hora": hora or "-",
            "sg": str(sg),
            "tipo": str(tipo).capitalize(),
            "skus": str(skus_int),
            "cant": str(arts_int),
            "km": f"{km_val:g}" if km_val > 0 else "0",
            "base": _fmt_moneda(base_ap),
            "detalle": detalle_var,
            "total": _fmt_moneda(total_fila),
        }
        for clave, _titulo, ancho, al in COLUMNAS:
            if clave == "sg":
                x, y = pdf.get_x(), pdf.get_y()
                pdf.rect(x, y, ancho, alto_fila, style="DF" if fill else "D")
                y_texto = y + (alto_fila - len(lineas_sg) * ALTO_LINEA_SG) / 2
                for i, linea in enumerate(lineas_sg):
                    pdf.set_xy(x, y_texto + i * ALTO_LINEA_SG)
                    pdf.cell(ancho, ALTO_LINEA_SG, linea, align="L")
                pdf.set_xy(x + ancho, y)
            else:
                pdf.cell(ancho, alto_fila, valores[clave], border=1, align=al, fill=fill)
        pdf.ln(alto_fila)

    pdf.set_font("Helvetica", "B", 9)
    pdf.set_fill_color(224, 231, 255)
    pdf.set_text_color(26, 35, 126)

    ancho_etiqueta_pedidos = ANCHO["n"] + ANCHO["fecha"] + ANCHO["hora"] + ANCHO["sg"] + ANCHO["tipo"]
    pdf.cell(ancho_etiqueta_pedidos, 8, f"TOTAL PEDIDOS: {total_pedidos}", border=1, align="L", fill=True)
    pdf.cell(ANCHO["skus"], 8, str(suma_skus), border=1, align="R", fill=True)
    pdf.cell(ANCHO["cant"], 8, str(suma_cantidades), border=1, align="R", fill=True)
    pdf.cell(ANCHO["km"], 8, f"{suma_km:g}", border=1, align="R", fill=True)
    pdf.cell(ANCHO["base"] + ANCHO["detalle"], 8, "TOTAL GENERAL:", border=1, align="R", fill=True)
    pdf.cell(ANCHO["total"], 8, _fmt_moneda(suma_total), border=1, align="R", fill=True)
    pdf.ln()

    # Retención SII desglosada por fecha/porcentaje
    detalle_ret, _ret_total, liquido = calcular_retenciones_por_registros(registros, tramos_retencion)
    ancho_etiqueta_total = sum(ancho for _c, _t, ancho, _a in COLUMNAS) - ANCHO["total"]
    pdf.set_fill_color(255, 255, 255)
    pdf.set_text_color(60, 60, 60)
    for item in detalle_ret:
        etq = f"RETENCIÓN SII ({item['pct_txt']}%)"
        if len(detalle_ret) > 1:
            etq += f" sobre {_fmt_moneda(item['bruto'])}"
        pdf.cell(ancho_etiqueta_total, 7, etq + ":", border=1, align="R", fill=True)
        pdf.cell(ANCHO["total"], 7, "- " + _fmt_moneda(item["retencion"]), border=1, align="R", fill=True)
        pdf.ln()

    pdf.set_fill_color(200, 230, 201)
    pdf.set_text_color(27, 94, 32)
    pdf.cell(ancho_etiqueta_total, 8, "TOTAL LÍQUIDO:", border=1, align="R", fill=True)
    pdf.cell(ANCHO["total"], 8, _fmt_moneda(liquido), border=1, align="R", fill=True)
    pdf.ln()

    carpeta = _obtener_carpeta_salida()
    marca_tiempo = datetime.now().strftime("%Y%m%d_%H%M%S")
    nombre_archivo = f"Gestion_Pedidos_{usuario.get('rut', 'usuario')}_{marca_tiempo}.pdf"
    ruta_salida = carpeta / nombre_archivo
    pdf.output(str(ruta_salida))
    return str(ruta_salida)
