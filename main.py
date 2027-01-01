import flet as ft
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import threading
import platform
import os
import re
import io
import json
import urllib.parse
import urllib.request
import webbrowser
import asyncio

try:
    import cv2
except ImportError:
    cv2 = None
try:
    import numpy as np
except ImportError:
    np = None
try:
    from PIL import Image
except ImportError:
    Image = None
try:
    import zxingcpp
except ImportError:
    zxingcpp = None
try:
    from code128 import decodificar_code128
except ImportError:
    decodificar_code128 = None

from contingencia import crear_panel_contingencia
from activacion import mostrar_espera
from seguridad import validar_correo
from calculator import (
    calcular_ingreso,
    calcular_liquido,
    calcular_retenciones_por_registros,
    tasa_retencion_para_fecha,
    formatear_porcentaje,
    TARIFA_KM_IDA_DEFECTO,
    TARIFA_KM_VUELTA_DEFECTO,
)
from database import DatabaseManager, BASE_RUTA_DEFECTO
from firebase_sync import FirebaseCloudSync
from pdf_report import generar_pdf_consulta
from seguridad import normalizar_rut, validar_rut, validar_id_boosmap

try:
    from parser_boleta import analizar_imagen_boleta
except ImportError:
    analizar_imagen_boleta = None

try:
    import flet_camera as fc
    import flet_permission_handler as fph
except ImportError:
    fc = None
    fph = None

try:
    import flet_geolocator as ftg
except ImportError:
    ftg = None

TIPOS_TARIFA_PERSONAL = ("Driver", "Shopper")

if platform.system() == "Windows":
    import winsound


# =====================================================================
#  SISTEMA DE DISEÑO CORPORATIVO (TOKENS CENTRALIZADOS)
# =====================================================================
TOKENS = {
    "bg": "#EEF3FF",
    "surface": "#FFFFFF",
    "surface_soft": "#F4F7FF",
    "border": "#DCE4F5",
    "border_strong": "#C7D6F5",
    "primary": "#0B1B4D",
    "primary_dark": "#071236",
    "accent": "#0066FF",
    "accent_soft": "#DCE8FF",
    "accent_border": "#B3CCFF",
    "cyan": "#7DD3FF",
    "text": "#0B1B4D",
    "muted": "#64748B",
    "danger": "#DC2626",
    "danger_soft": "#FEE2E2",
    "danger_border": "#FECACA",
    "violet": "#6D28D9",
    "violet_soft": "#EDE9FE",
    "violet_border": "#DDD6FE",
    "mode": {
        "Picking": "#0088A8",
        "Driver": "#7C3AED",
        "Shopper": "#D6157A",
    },
    "mode_grad": {
        "Picking": ["#06B6D4", "#0088A8"],
        "Driver": ["#8B5CF6", "#5B21B6"],
        "Shopper": ["#EC4899", "#BE185D"],
    },
}


def _decodificar_frame(frame):
    if zxingcpp is not None:
        res = zxingcpp.read_barcodes(frame)
        if res and res[0].text.strip():
            return res[0].text.strip()
        return None
    if decodificar_code128 is not None:
        return decodificar_code128(frame)
    return None


def _obtener_ubicacion_actual_ip():
    try:
        req = urllib.request.Request("http://ip-api.com/json/", headers={"User-Agent": "ControlPicking/1.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("status") == "success":
                return float(data["lat"]), float(data["lon"]), data.get("city", "Ubicación actual")
    except Exception:
        pass
    return None


def _geocodificar_direccion(direccion):
    q = urllib.parse.quote(direccion.strip())
    url = f"https://nominatim.openstreetmap.org/search?q={q}&format=json&limit=1"
    req = urllib.request.Request(url, headers={"User-Agent": "ControlPickingApp/1.0"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        resultados = json.loads(resp.read().decode("utf-8"))
        if not resultados:
            return None
        return float(resultados[0]["lat"]), float(resultados[0]["lon"]), resultados[0].get("display_name", direccion)


def _calcular_mejor_ruta_osrm(lat_ori, lon_ori, lat_dst, lon_dst):
    url = (
        f"https://router.project-osrm.org/route/v1/driving/"
        f"{lon_ori},{lat_ori};{lon_dst},{lat_dst}?overview=false"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "ControlPickingApp/1.0"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        if data.get("code") == "Ok" and data.get("routes"):
            ruta = data["routes"][0]
            km = round(float(ruta["distance"]) / 1000.0, 2)
            mins = max(1, int(round(float(ruta["duration"]) / 60.0)))
            return km, mins
    return None


def _combinar_tarifas(estandar, personales):
    vigentes = {t: dict(v) for t, v in estandar.items()}
    for tipo in TIPOS_TARIFA_PERSONAL:
        if tipo in (personales or {}):
            vigentes[tipo] = dict(personales[tipo])
    return vigentes


def main(page: ft.Page):
    page.title = "Tecnotips · Picking Control"
    page.theme_mode = ft.ThemeMode.LIGHT
    page.padding = 0
    page.scroll = None
    page.bgcolor = TOKENS["bg"]

    db = DatabaseManager()
    cloud = FirebaseCloudSync()

    es_movil = (not page.web) and page.platform in (ft.PagePlatform.ANDROID, ft.PagePlatform.IOS)
    haptic = None
    permiso_camara = None
    geolocalizador = None
    if es_movil:
        haptic = ft.HapticFeedback()
        page.services.append(haptic)
        if ftg is not None:
            geolocalizador = ftg.Geolocator(
                configuration=ftg.GeolocatorConfiguration(accuracy=ftg.GeolocatorPositionAccuracy.HIGH)
            )
            page.services.append(geolocalizador)
        if fph is not None:
            permiso_camara = fph.PermissionHandler()
            page.services.append(permiso_camara)

    cuerpo_scroll = ft.Column(
        spacing=12,
        scroll=ft.ScrollMode.AUTO,
        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        expand=True,
    )
    contenedor_safe = ft.SafeArea(
        content=ft.Container(
            content=cuerpo_scroll,
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            alignment=ft.Alignment(0, -1),
            expand=True,
        ),
        expand=True,
    )
    page.add(contenedor_safe)

    def _ancho_disponible():
        w = page.width or (360 if es_movil else 960)
        return max(280, float(w))

    def _es_pantalla_angosta():
        return es_movil or _ancho_disponible() < 640

    def senal(ok=True):
        if platform.system() == "Windows":
            try:
                winsound.Beep(2500, 300) if ok else winsound.Beep(1000, 600)
            except Exception:
                pass
            return
        if haptic is not None:
            async def _pulso_movil():
                try:
                    if ok:
                        await haptic.heavy_impact()
                        await asyncio.sleep(0.09)
                        await haptic.medium_impact()
                    else:
                        await haptic.vibrate()
                        await asyncio.sleep(0.14)
                        await haptic.vibrate()
                except Exception:
                    try:
                        await haptic.vibrate()
                    except Exception:
                        pass
            try:
                page.run_task(_pulso_movil)
            except Exception:
                pass

    def mostrar_alerta(mensaje, es_error=False, ms=2500):
        snack = ft.SnackBar(
            content=ft.Text(mensaje, color="white", weight=ft.FontWeight.BOLD),
            bgcolor=TOKENS["danger"] if es_error else TOKENS["accent"],
            duration=ms,
        )
        try:
            page.show_dialog(snack)
        except AttributeError:
            page.snack_bar = snack
            page.snack_bar.open = True
            page.update()

    ajustes_responsivos = {"callback": None}

    def ajustar_ancho(e=None):
        ancho = _ancho_disponible()
        angosto = _es_pantalla_angosta()
        margen_h = 12 if angosto else 20
        margen_v = 10 if angosto else 16
        try:
            contenedor_safe.content.padding = ft.Padding.symmetric(horizontal=margen_h, vertical=margen_v)
        except AttributeError:
            contenedor_safe.content.padding = ft.padding.symmetric(horizontal=margen_h, vertical=margen_v)
        if callable(ajustes_responsivos["callback"]):
            try:
                ajustes_responsivos["callback"](ancho, angosto)
            except Exception:
                pass
        try:
            page.update()
        except Exception:
            pass

    page.on_resize = ajustar_ancho

    COLOR_BG = TOKENS["bg"]
    COLOR_CARD = TOKENS["surface"]
    COLOR_BORDER = TOKENS["border"]
    COLOR_PRIMARY = TOKENS["primary"]
    COLOR_PRIMARY_DARK = TOKENS["primary_dark"]
    COLOR_ACCENT = TOKENS["accent"]
    COLOR_TEXT = TOKENS["text"]
    COLOR_MUTED = TOKENS["muted"]

    def _card_elevada(contenido, padding=16, bgcolor=None, border_color=None, radius=20):
        return ft.Container(
            content=contenido,
            padding=padding,
            bgcolor=bgcolor or COLOR_CARD,
            border_radius=radius,
            border=ft.Border.all(1, border_color or COLOR_BORDER),
            shadow=ft.BoxShadow(
                spread_radius=0,
                blur_radius=18,
                color=ft.Colors.with_opacity(0.06, COLOR_PRIMARY),
                offset=ft.Offset(0, 6),
            ),
        )

    def _contenido_btn_boleta(cargando=False):
        if cargando:
            return ft.Column(
                [
                    ft.ProgressRing(width=24, height=24, stroke_width=2.5, color="white"),
                    ft.Text("Leyendo boleta...", size=13, weight=ft.FontWeight.BOLD, color="white", text_align=ft.TextAlign.CENTER),
                ],
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=6,
                tight=True,
            )
        return ft.Column(
            [
                ft.Icon(ft.Icons.RECEIPT_LONG_ROUNDED, size=28, color="white"),
                ft.Text("Leer boleta desde foto", size=13, weight=ft.FontWeight.BOLD, color="white", text_align=ft.TextAlign.CENTER),
            ],
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=6,
            tight=True,
        )

    def _contenido_btn_escaner(activo=False):
        return ft.Column(
            [
                ft.Icon(
                    ft.Icons.STOP_CIRCLE_ROUNDED if activo else ft.Icons.QR_CODE_SCANNER_ROUNDED,
                    size=28,
                    color="white",
                ),
                ft.Text(
                    "Detener cámara" if activo else "Escanear SG",
                    size=13,
                    weight=ft.FontWeight.BOLD,
                    color="white",
                    text_align=ft.TextAlign.CENTER,
                ),
            ],
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=6,
            tight=True,
        )

    # =====================================================================
    #  PANTALLA DE ACCESO
    # =====================================================================
    def mostrar_bienvenida(usuario):
        ahora = datetime.now()
        if page.web:
            try:
                ahora = datetime.now(ZoneInfo("America/Santiago"))
            except Exception:
                pass

        if 6 <= ahora.hour < 12:
            saludo, turno_txt, icono, colores = "Buenos días", "Turno: Mañana", ft.Icons.WB_SUNNY_ROUNDED, ["#0B1B4D", "#0066FF"]
        elif 12 <= ahora.hour < 20:
            saludo, turno_txt, icono, colores = "Buenas tardes", "Turno: Tarde", ft.Icons.WB_TWILIGHT_ROUNDED, ["#0066FF", "#0B1B4D"]
        else:
            saludo, turno_txt, icono, colores = "Buenas noches", "Turno: Noche", ft.Icons.NIGHTLIGHT_ROUND, ["#050C26", "#0B1B4D"]

        partes = str(usuario["nombre"] or "").split()
        nombre = partes[0].capitalize() if partes else ""
        fecha_chip = ahora.strftime("%d %b")

        def texto(valor, tam, peso=ft.FontWeight.NORMAL, color="white"):
            return ft.Text(valor, size=tam, weight=peso, color=color, text_align=ft.TextAlign.CENTER)

        page.show_dialog(ft.AlertDialog(
            modal=True,
            content_padding=0,
            bgcolor="transparent",
            content=ft.Container(
                width=310,
                padding=28,
                border_radius=28,
                border=ft.Border.all(1, ft.Colors.with_opacity(0.22, "#FFFFFF")),
                gradient=ft.LinearGradient(begin=ft.Alignment(-1, -1), end=ft.Alignment(1, 1), colors=colores),
                shadow=ft.BoxShadow(
                    spread_radius=0,
                    blur_radius=28,
                    color=ft.Colors.with_opacity(0.32, COLOR_PRIMARY_DARK),
                    offset=ft.Offset(0, 12),
                ),
                content=ft.Column(
                    [
                        ft.Container(
                            width=84,
                            height=84,
                            border_radius=42,
                            bgcolor=ft.Colors.with_opacity(0.14, "#FFFFFF"),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Icon(icono, size=48, color="#FFD166" if ahora.hour < 20 else TOKENS["cyan"]),
                        ),
                        texto(f"¡Hola, {nombre}!" if nombre else saludo, 28, ft.FontWeight.BOLD),
                        texto("Que tengas un excelente turno.", 14, color="#E2E8F0"),
                        ft.Container(
                            padding=ft.Padding.symmetric(horizontal=12, vertical=6),
                            border_radius=999,
                            bgcolor=ft.Colors.with_opacity(0.16, "#FFFFFF"),
                            content=ft.Text(f"{turno_txt} · {fecha_chip}", size=12, weight=ft.FontWeight.W_600, color="white"),
                        ),
                        ft.Container(height=4),
                        ft.Button(
                            content="Comenzar turno →",
                            bgcolor="white",
                            color=COLOR_PRIMARY,
                            height=48,
                            width=220,
                            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=999)),
                            on_click=lambda e: page.pop_dialog(),
                        ),
                    ],
                    tight=True,
                    spacing=10,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ),
        ))

    def mostrar_login(aviso=None):
        cuerpo_scroll.controls.clear()
        page.overlay.clear()
        page.navigation_bar = None
        if hasattr(page, "services"):
            page.services[:] = [s for s in page.services if not isinstance(s, ft.FilePicker)]
        ajustes_responsivos["callback"] = None

        ancho_ini = _ancho_disponible()
        ancho_tarjeta = min(400, max(280, ancho_ini - 24))
        ancho_campo = max(230, ancho_tarjeta - 48)

        txt_rut = ft.TextField(
            label="RUT (sin puntos ni guion)",
            label_style=ft.TextStyle(color=COLOR_PRIMARY, weight=ft.FontWeight.BOLD),
            hint_text="Ej: 123456785 o 12345678K",
            color=COLOR_PRIMARY,
            border_radius=12,
            width=ancho_campo,
            autofocus=not es_movil,
            border_color="#CBD5E1",
            focused_border_color=COLOR_ACCENT,
        )
        txt_clave = ft.TextField(
            label="Clave (ID Boosmap)",
            label_style=ft.TextStyle(color=COLOR_PRIMARY, weight=ft.FontWeight.BOLD),
            password=True,
            can_reveal_password=True,
            color=COLOR_PRIMARY,
            border_radius=12,
            width=ancho_campo,
            border_color="#CBD5E1",
            focused_border_color=COLOR_ACCENT,
        )

        reg_rut = ft.TextField(label="RUT (sin puntos ni guion)", color=COLOR_PRIMARY, border_radius=12, width=ancho_campo, border_color="#CBD5E1")
        reg_nombre = ft.TextField(label="Nombre completo", color=COLOR_PRIMARY, border_radius=12, width=ancho_campo, border_color="#CBD5E1")
        reg_correo = ft.TextField(label="Correo", color=COLOR_PRIMARY, border_radius=12, keyboard_type=ft.KeyboardType.EMAIL, width=ancho_campo, border_color="#CBD5E1")
        reg_id = ft.TextField(label="ID Boosmap (6 dígitos)", color=COLOR_PRIMARY, border_radius=12, password=True, can_reveal_password=True, keyboard_type=ft.KeyboardType.NUMBER, width=ancho_campo, border_color="#CBD5E1")
        reg_id2 = ft.TextField(label="Repite tu ID Boosmap", color=COLOR_PRIMARY, border_radius=12, password=True, can_reveal_password=True, keyboard_type=ft.KeyboardType.NUMBER, width=ancho_campo, border_color="#CBD5E1")

        def entrar(e=None):
            rut_ingresado = normalizar_rut(txt_rut.value or "")
            clave_ingresada = (txt_clave.value or "").strip()
            resultado, dato = db.autenticar(rut_ingresado, clave_ingresada)

            if resultado in ("credenciales", "inactivo") and cloud.configurado:
                estado_nube = cloud.autenticar_solo_login(rut_ingresado, clave_ingresada)
                if estado_nube == "ok":
                    perfil = cloud.obtener_perfil_usuario(rut_ingresado)
                    if perfil:
                        usuario_local = db.sincronizar_usuario_nube(
                            rut_ingresado, perfil["nombre"], perfil["correo"],
                            clave_plana=clave_ingresada, rol=perfil["rol"], activo=perfil["activo"],
                        )
                        if perfil["activo"] and usuario_local:
                            db.guardar_sesion_local(rut_ingresado, clave_ingresada)
                            iniciar_app(usuario_local, clave_ingresada)
                            mostrar_bienvenida(usuario_local)
                            return
                        else:
                            if perfil.get("creado") and not perfil.get("revisado"):
                                mostrar_espera(page, rut_ingresado, clave_ingresada, ingresar_activado)
                            else:
                                mostrar_alerta("Tu cuenta está pendiente de activación por el administrador.", True, 4500)
                            return

            if resultado == "ok":
                db.guardar_sesion_local(rut_ingresado, clave_ingresada)
                iniciar_app(dato, clave_ingresada)
                mostrar_bienvenida(dato)
            elif resultado == "bloqueado":
                mostrar_alerta(f"Demasiados intentos. Intenta de nuevo en {dato} min.", True, 4000)
            elif resultado == "inactivo":
                mostrar_alerta("Tu cuenta está pendiente de activación o fue desactivada. Contacta al administrador.", True, 4500)
            else:
                mostrar_alerta("RUT o clave incorrectos.", True, 3000)

        txt_clave.on_submit = entrar

        def ingresar_activado(rut, clave):
            txt_rut.value, txt_clave.value = rut, clave
            entrar()

        def registrar(e=None):
            rut = normalizar_rut(reg_rut.value or "")
            nombre = (reg_nombre.value or "").strip()
            correo = (reg_correo.value or "").strip()
            id_b = (reg_id.value or "").strip()
            if not validar_rut(rut):
                mostrar_alerta("RUT inválido. Escríbelo sin puntos ni guion (ej: 123456785 o 12345678K).", True, 4000)
                return
            if len(nombre) < 3:
                mostrar_alerta("Ingresa tu nombre completo.", True)
                return
            if not validar_correo(correo):
                mostrar_alerta("Ingresa un correo válido.", True, 3000)
                return
            if not validar_id_boosmap(id_b):
                mostrar_alerta("El ID Boosmap debe tener exactamente 6 dígitos.", True, 3000)
                return
            if id_b != (reg_id2.value or "").strip():
                mostrar_alerta("Los ID Boosmap no coinciden.", True, 3000)
                return

            ok, mensaje = db.registrar_usuario(rut, nombre, correo, id_b)
            subido_nube = False
            if cloud.configurado:
                if cloud.autenticar_o_registrar(rut, id_b):
                    subido_nube = cloud.registrar_solicitud(rut, nombre, correo)
                    cloud.id_token = None

            if subido_nube:
                mostrar_espera(page, rut, id_b, ingresar_activado)
                for campo in (reg_rut, reg_nombre, reg_correo, reg_id, reg_id2):
                    campo.value = ""
                txt_rut.value = rut
                ir_a(registro=False)
            elif ok:
                mostrar_alerta("Guardado solo en este teléfono (sin conexión a la nube).", True, 5000)
            else:
                mostrar_alerta(mensaje, True, 5000)

        def ir_a(registro):
            form_login.visible = not registro
            form_registro.visible = registro
            page.update()

        btn_entrar = ft.Button(content="INICIAR SESIÓN", bgcolor=COLOR_PRIMARY, color="white", height=48, width=ancho_campo, style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=12)), on_click=entrar)
        btn_ir_reg = ft.Button(content="Solicitar cuenta nueva", bgcolor=TOKENS["accent_soft"], color=COLOR_PRIMARY, height=42, width=ancho_campo, style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=12)), on_click=lambda e: ir_a(registro=True))
        btn_enviar_reg = ft.Button(content="ENVIAR SOLICITUD", bgcolor=COLOR_ACCENT, color="white", height=48, width=ancho_campo, style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=12)), on_click=registrar)
        btn_volver_login = ft.Button(content="Ya tengo cuenta", bgcolor=TOKENS["accent_soft"], color=COLOR_PRIMARY, height=42, width=ancho_campo, style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=12)), on_click=lambda e: ir_a(registro=False))
        txt_aviso_reg = ft.Text("El administrador debe activar tu cuenta antes de que puedas ingresar.", size=12, color=COLOR_MUTED, width=ancho_campo)

        form_login = ft.Column([txt_rut, txt_clave, ft.Container(height=4), btn_entrar, btn_ir_reg], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=12)
        form_registro = ft.Column([ft.Text("Solicitar cuenta", size=18, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY), reg_rut, reg_nombre, reg_correo, reg_id, reg_id2, txt_aviso_reg, ft.Container(height=4), btn_enviar_reg, btn_volver_login], visible=False, horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=10)

        banner_login = ft.Container(
            width=ancho_tarjeta,
            padding=ft.Padding.symmetric(horizontal=20, vertical=24),
            border_radius=ft.BorderRadius.only(top_left=20, top_right=20),
            gradient=ft.LinearGradient(begin=ft.Alignment(-1, -1), end=ft.Alignment(1, 1), colors=[COLOR_PRIMARY, COLOR_PRIMARY, COLOR_ACCENT]),
            content=ft.Column([
                ft.Container(bgcolor="#ffffff", border_radius=16, padding=10, content=ft.Image(src="tecnotips_emblema.png", fit=ft.BoxFit.CONTAIN, error_content=ft.Text("TECNOTIPS", size=24, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY))),
                ft.Text("Picking Control · Acceso seguro", size=12, color="#cbd5e1", weight=ft.FontWeight.W_500),
            ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=6, tight=True),
        )

        tarjeta_login = ft.Container(
            content=ft.Column([banner_login, ft.Container(padding=22, content=ft.Column([form_login, form_registro], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=10, tight=True))], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=0, tight=True),
            padding=0, border_radius=20, bgcolor=COLOR_CARD, border=ft.Border.all(1, COLOR_BORDER),
            shadow=ft.BoxShadow(spread_radius=0, blur_radius=28, color=ft.Colors.with_opacity(0.12, COLOR_PRIMARY), offset=ft.Offset(0, 10)),
            width=ancho_tarjeta,
        )

        def _recalcular_login(w, angosto):
            w_tarj = min(400, max(270, w - 24))
            w_cmp = max(220, w_tarj - 44)
            tarjeta_login.width = w_tarj
            banner_login.width = w_tarj
            for ctrl in (txt_rut, txt_clave, reg_rut, reg_nombre, reg_correo, reg_id, reg_id2, btn_entrar, btn_ir_reg, btn_enviar_reg, btn_volver_login, txt_aviso_reg):
                ctrl.width = w_cmp

        ajustes_responsivos["callback"] = _recalcular_login
        page.bgcolor = COLOR_BG
        cuerpo_scroll.controls.append(ft.Container(content=tarjeta_login, alignment=ft.Alignment(0, 0), padding=ft.Padding.symmetric(vertical=12)))
        ajustar_ancho()
        if aviso:
            mostrar_alerta(aviso, True, 4500)

    # =====================================================================
    #  APLICACIÓN PRINCIPAL
    # =====================================================================
    def iniciar_app(usuario, clave_sesion=""):
        cuerpo_scroll.controls.clear()
        page.overlay.clear()
        page.bgcolor = COLOR_BG
        uid = usuario["id"]
        rut_usuario = usuario["rut"]
        es_admin = usuario["rol"] == "admin"

        fecha_actual = datetime.now().strftime("%Y-%m-%d")
        primer_dia_mes = datetime.now().replace(day=1).strftime("%Y-%m-%d")

        estado = {
            "rango": None,
            "mostrar": True,
            "sincronizando": False,
            "vista": "inicio",
            "registros": [],
            "periodo_texto": "",
            "ruta_km_ida": 0.0,
            "ruta_km_vuelta": 0.0,
            "ruta_actual_km": 0.0,
            "hora_boleta": "",
            "ruta_url_maps": "",
            "ruta_sg_sel": "",
            "modalidad": "Picking",
            "base_candidata": None,
        }
        tarifas = {"vigentes": db.obtener_tarifas(uid), "estandar": db.obtener_tarifas()}

        lbl_nombre_usuario = ft.Text(
            f"{usuario['nombre']}" + (" (Admin)" if es_admin else ""),
            size=16, weight=ft.FontWeight.BOLD, color=COLOR_TEXT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS,
        )

        icono_nube = ft.Icon(ft.Icons.CLOUD_DONE_ROUNDED, color=COLOR_ACCENT, size=16)
        txt_sync_estado = ft.Text("Sincronizado", color=COLOR_ACCENT, size=12, weight=ft.FontWeight.W_600)
        txt_pend_badge = ft.Text("", color="white", size=12, weight=ft.FontWeight.BOLD, visible=False)
        btn_sync = ft.Container(
            content=ft.Row([icono_nube, txt_sync_estado, txt_pend_badge], spacing=5, tight=True),
            bgcolor=TOKENS["accent_soft"], border=ft.Border.all(1, TOKENS["accent_border"]),
            padding=ft.Padding.symmetric(horizontal=11, vertical=6), border_radius=999, ink=True,
            tooltip="Estado de sincronización (toca para sincronizar)",
            on_click=lambda e: lanzar_sincronizacion(descargar=True, avisar=True),
        )

        def actualizar_badge_nube(conectado=None):
            pendientes = len(db.obtener_pendientes_sync(uid))
            if not cloud.configurado or conectado is False:
                btn_sync.bgcolor = TOKENS["danger_soft"]
                btn_sync.border = ft.Border.all(1, TOKENS["danger_border"])
                icono_nube.name = ft.Icons.CLOUD_OFF_ROUNDED
                icono_nube.color = "#B91C1C"
                txt_sync_estado.value = "Sin conexión"
                txt_sync_estado.color = "#B91C1C"
                txt_pend_badge.visible = pendientes > 0
                txt_pend_badge.value = str(pendientes) if pendientes > 0 else ""
            elif pendientes > 0:
                btn_sync.bgcolor = TOKENS["violet_soft"]
                btn_sync.border = ft.Border.all(1, TOKENS["violet_border"])
                icono_nube.name = ft.Icons.CLOUD_UPLOAD_ROUNDED
                icono_nube.color = TOKENS["violet"]
                txt_sync_estado.value = f"{pendientes} pend."
                txt_sync_estado.color = TOKENS["violet"]
                txt_pend_badge.visible = False
            else:
                btn_sync.bgcolor = TOKENS["accent_soft"]
                btn_sync.border = ft.Border.all(1, TOKENS["accent_border"])
                icono_nube.name = ft.Icons.CLOUD_DONE_ROUNDED
                icono_nube.color = COLOR_ACCENT
                txt_sync_estado.value = "Sincronizado"
                txt_sync_estado.color = COLOR_ACCENT
                txt_pend_badge.visible = False
            try:
                page.update()
            except Exception:
                pass

        def _aplicar_perfil_remoto_si_existe(perfil_rem):
            if not perfil_rem:
                return
            nombre_rem = (perfil_rem.get("nombre") or usuario["nombre"]).strip()
            correo_rem = (perfil_rem.get("correo") or usuario.get("correo") or "").strip()
            rol_rem = perfil_rem.get("rol") or usuario["rol"]
            activo_rem = bool(perfil_rem.get("activo", usuario["activo"]))
            cambio_local = (
                nombre_rem != usuario["nombre"]
                or correo_rem != (usuario.get("correo") or "")
                or rol_rem != usuario["rol"]
                or activo_rem != bool(usuario["activo"])
            )
            usuario.update({"nombre": nombre_rem, "correo": correo_rem, "rol": rol_rem, "activo": activo_rem})
            if cambio_local:
                db.sincronizar_usuario_nube(rut_usuario, nombre_rem, correo_rem, clave_plana=clave_sesion or None, rol=rol_rem, activo=activo_rem)
                lbl_nombre_usuario.value = f"{usuario['nombre']}" + (" (Admin)" if rol_rem == "admin" else "")
                try:
                    page.update()
                except Exception:
                    pass

        def refrescar_tarifas_vigentes():
            tarifas["vigentes"] = _combinar_tarifas(tarifas["estandar"], db.obtener_tarifas_usuario(uid))
            actualizar_vista_previa_monto()

        def _sincronizar_tarifas_personales():
            if es_admin:
                return
            try:
                if db.tarifas_usuario_pendiente(uid):
                    propias = db.obtener_tarifas_usuario(uid)
                    ok = cloud.subir_tarifas_usuario(rut_usuario, propias) if propias else cloud.eliminar_tarifas_usuario(rut_usuario)
                    if ok:
                        db.marcar_tarifas_usuario_sincronizadas(uid)
                else:
                    remotas = cloud.descargar_tarifas_usuario(rut_usuario)
                    if remotas is not None:
                        db.reemplazar_tarifas_usuario(uid, remotas)
            except Exception as ex:
                print(f"[TARIFAS PERSONALES SYNC ERROR] {ex}")

        def _sincronizar_base_ruta():
            try:
                base_loc = db.obtener_base_ruta(uid)
                if base_loc.get("pendiente"):
                    if cloud.subir_base_ruta(rut_usuario, base_loc):
                        db.marcar_base_ruta_sincronizada(uid)
                else:
                    rem = cloud.descargar_base_ruta(rut_usuario)
                    if rem:
                        db.guardar_base_ruta(uid, rem["direccion"], rem["lat"], rem["lon"], pendiente=0)
            except Exception as ex:
                print(f"[BASE RUTA SYNC ERROR] {ex}")

        def _tarea_sincronizar(descargar=False, avisar=False, eliminar_sg=None):
            if estado["sincronizando"]:
                return
            estado["sincronizando"] = True
            try:
                if not cloud.configurado:
                    actualizar_badge_nube(False)
                    if avisar:
                        mostrar_alerta("Falta configurar FIREBASE_API_KEY en firebase_sync.py.", True, 3500)
                    return

                if not cloud.id_token and clave_sesion:
                    cloud.autenticar_o_registrar(rut_usuario, clave_sesion)
                if not cloud.id_token:
                    actualizar_badge_nube(False)
                    if avisar:
                        mostrar_alerta("Sin conexión a Firebase. Los datos siguen a salvo en el teléfono.", True, 3000)
                    return

                perfil_rem = cloud.obtener_perfil_usuario(rut_usuario)
                if perfil_rem:
                    _aplicar_perfil_remoto_si_existe(perfil_rem)
                    if not usuario["activo"]:
                        cerrar_sesion("Tu cuenta fue desactivada desde la nube.")
                        return

                cloud.guardar_perfil_usuario(rut_usuario, usuario["nombre"], usuario.get("correo"), usuario["rol"], usuario["activo"])

                tarifas_nube = cloud.descargar_tarifas()
                if tarifas_nube:
                    tarifas["estandar"] = tarifas_nube

                ret_nube = cloud.descargar_retenciones()
                if ret_nube:
                    db.reemplazar_retenciones_nube(ret_nube)

                _sincronizar_tarifas_personales()
                _sincronizar_base_ruta()
                refrescar_tarifas_vigentes()

                if es_admin:
                    remotos_u = cloud.listar_todos_usuarios()
                    for u_rem in remotos_u:
                        if u_rem["rut"] == rut_usuario:
                            _aplicar_perfil_remoto_si_existe(u_rem)
                        else:
                            db.sincronizar_usuario_nube(u_rem["rut"], u_rem["nombre"], u_rem["correo"], rol=u_rem["rol"], activo=u_rem["activo"])
                    renderizar_usuarios()

                if eliminar_sg:
                    cloud.eliminar_pedido_nube(rut_usuario, eliminar_sg)

                pendientes = db.obtener_pendientes_sync(uid)
                subidos = 0
                for p in pendientes:
                    if cloud.subir_pedido(rut_usuario, p):
                        db.marcar_sincronizado(p["id"])
                        subidos += 1

                importados = 0
                if descargar:
                    remotos = cloud.descargar_pedidos(rut_usuario)
                    if remotos:
                        importados = db.importar_desde_nube(uid, remotos)
                        if importados > 0:
                            actualizar_vista_diaria()

                actualizar_badge_nube(True)
                if avisar:
                    mostrar_alerta(f"Nube al día: {subidos} subido(s), {importados} recuperado(s).")
            finally:
                estado["sincronizando"] = False

        def lanzar_sincronizacion(descargar=False, avisar=False, eliminar_sg=None):
            threading.Thread(target=_tarea_sincronizar, args=(descargar, avisar, eliminar_sg), daemon=True).start()

        def calcular_monto(tipo, skus, arts, km_recorridos=0.0, km_ida=None, km_vuelta=None):
            km_cfg = tarifas["vigentes"].get("Kilometro", {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO})
            return calcular_ingreso(
                tipo, skus, arts, tarifas=tarifas["vigentes"],
                km_recorridos=km_recorridos,
                tarifa_km_ida=float(km_cfg.get("base", TARIFA_KM_IDA_DEFECTO)),
                tarifa_km_vuelta=float(km_cfg.get("unidad", TARIFA_KM_VUELTA_DEFECTO)),
                km_ida=km_ida, km_vuelta=km_vuelta,
            )

        def cerrar_sesion(aviso=None):
            camara_activa.clear()
            cam_estado["activa"] = False
            cam_estado["cam"] = None
            cam_estado["token"] += 1
            overlay_camara.visible = False
            overlay_mapa.visible = False
            cloud.id_token = None
            cloud.refresh_token = None
            db.borrar_sesion_local()
            mostrar_login(aviso)

        def sesion_activa():
            u = db.obtener_usuario(uid)
            if not u or not u["activo"]:
                cerrar_sesion("Tu cuenta fue desactivada. Contacta al administrador.")
                return False
            return True

        txt_fecha = ft.TextField(label="Fecha", value=fecha_actual, border_radius=12, border_color="#CBD5E1", focused_border_color=COLOR_ACCENT, prefix_icon=ft.Icons.CALENDAR_TODAY_ROUNDED, expand=True, dense=True, on_change=lambda e: volver_a_dia())
        txt_sg = ft.TextField(label="Número de SG (Código de Despacho)", hint_text="Escanee o ingrese el SG...", prefix_icon=ft.Icons.BARCODE_READER, border_radius=12, border_color="#CBD5E1", focused_border_color=COLOR_ACCENT, keyboard_type=ft.KeyboardType.NUMBER, expand=True, dense=True, on_submit=lambda e: procesar_texto_escaneado(txt_sg.value))

        tarjetas_modalidad = {}
        color_modo = TOKENS["mode"]
        grad_modo = TOKENS["mode_grad"]
        icono_modo = {"Picking": ft.Icons.INVENTORY_2_ROUNDED, "Driver": ft.Icons.LOCAL_SHIPPING_ROUNDED, "Shopper": ft.Icons.SHOPPING_CART_ROUNDED}

        def _aplicar_estilo_modalidad(cont, clave, activo):
            if activo:
                cont.bgcolor = None
                cont.gradient = ft.LinearGradient(begin=ft.Alignment(-1, -1), end=ft.Alignment(1, 1), colors=grad_modo[clave])
                cont.border = ft.Border.all(2, ft.Colors.with_opacity(0.65, "#FFFFFF"))
                cont.shadow = ft.BoxShadow(spread_radius=0, blur_radius=12, color=ft.Colors.with_opacity(0.32, color_modo[clave]), offset=ft.Offset(0, 4))
            else:
                cont.gradient = None
                cont.bgcolor = ft.Colors.with_opacity(0.08, color_modo[clave])
                cont.border = ft.Border.all(1.5, ft.Colors.with_opacity(0.45, color_modo[clave]))
                cont.shadow = None
            icono_ctrl, texto_ctrl = cont.content.controls
            icono_ctrl.color = texto_ctrl.color = "white" if activo else color_modo[clave]

        def seleccionar_modalidad(valor):
            estado["modalidad"] = valor
            for clave, cont in tarjetas_modalidad.items():
                _aplicar_estilo_modalidad(cont, clave, clave == valor)
            actualizar_vista_previa_monto()

        def _crear_tarjeta_modalidad(valor, icono, etiqueta):
            cont = ft.Container(
                expand=True, height=78, padding=ft.Padding.symmetric(horizontal=6, vertical=10),
                border_radius=14, alignment=ft.Alignment(0, 0), ink=True,
                on_click=lambda e, v=valor: seleccionar_modalidad(v),
                content=ft.Column([ft.Icon(icono, size=24), ft.Text(etiqueta, size=12, weight=ft.FontWeight.BOLD, text_align=ft.TextAlign.CENTER)], horizontal_alignment=ft.CrossAxisAlignment.CENTER, alignment=ft.MainAxisAlignment.CENTER, spacing=4, tight=True),
            )
            _aplicar_estilo_modalidad(cont, valor, valor == estado["modalidad"])
            tarjetas_modalidad[valor] = cont
            return cont

        selector_modalidad = ft.Row([
            _crear_tarjeta_modalidad("Picking", ft.Icons.INVENTORY_2_ROUNDED, "Picking"),
            _crear_tarjeta_modalidad("Driver", ft.Icons.LOCAL_SHIPPING_ROUNDED, "Driver"),
            _crear_tarjeta_modalidad("Shopper", ft.Icons.SHOPPING_CART_ROUNDED, "Shopper"),
        ], spacing=10)

        txt_skus = ft.TextField(hint_text="0", border_radius=12, border_color=TOKENS["border_strong"], focused_border_color=COLOR_ACCENT, keyboard_type=ft.KeyboardType.NUMBER, text_align=ft.TextAlign.CENTER, text_size=20, dense=True, expand=True, on_change=lambda e: actualizar_vista_previa_monto())
        txt_articulos = ft.TextField(hint_text="0", border_radius=12, border_color=TOKENS["border_strong"], focused_border_color=COLOR_ACCENT, keyboard_type=ft.KeyboardType.NUMBER, text_align=ft.TextAlign.CENTER, text_size=20, dense=True, expand=True, on_change=lambda e: actualizar_vista_previa_monto())

        def _contador(etiqueta, campo):
            def mover(paso):
                try:
                    actual = int(campo.value or 0)
                except ValueError:
                    actual = 0
                campo.value = str(max(0, actual + paso))
                actualizar_vista_previa_monto()

            def boton(icono, paso):
                return ft.IconButton(icon=icono, icon_size=20, width=44, height=44, bgcolor=TOKENS["surface_soft"], icon_color=COLOR_PRIMARY, style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=999), side=ft.BorderSide(1, TOKENS["border_strong"])), on_click=lambda e: mover(paso))

            return ft.Column([ft.Text(etiqueta, size=12, weight=ft.FontWeight.BOLD, color=COLOR_MUTED), ft.Row([boton(ft.Icons.REMOVE_ROUNDED, -1), campo, boton(ft.Icons.ADD_ROUNDED, 1)], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)], spacing=6, expand=True)

        txt_desde = ft.TextField(label="Desde (AAAA-MM-DD)", value=primer_dia_mes, border_radius=12, expand=True)
        txt_hasta = ft.TextField(label="Hasta (AAAA-MM-DD)", value=fecha_actual, border_radius=12, expand=True)

        lbl_estimado_txt = ft.Text("Guardar pedido · $ 0", size=16, weight=ft.FontWeight.BOLD, color="white")
        lbl_titulo_total = ft.Text("Ingreso total del día", size=12, weight=ft.FontWeight.W_600, color="#B3CCFF")
        lbl_total_dia = ft.Text("$ 0", size=28, weight=ft.FontWeight.BOLD, color="#FFFFFF")
        lbl_conteo_dia = ft.Text("0 pedidos registrados", size=12, color="#CBD5E1")
        lbl_titulo_liquido = ft.Text("Líquido SII (-16%)", size=11, weight=ft.FontWeight.W_600, color="#DCE8FF", text_align=ft.TextAlign.RIGHT)
        lbl_liquido_dia = ft.Text("$ 0", size=20, weight=ft.FontWeight.BOLD, color=TOKENS["cyan"], text_align=ft.TextAlign.RIGHT)
        lbl_titulo_lista = ft.Text("Pedidos del Día Seleccionado", size=16, weight=ft.FontWeight.BOLD, color=COLOR_TEXT, visible=False)
        lista_pedidos_container = ft.Column(spacing=10)

        def _limpiar_campos_pedido():
            txt_sg.value = ""
            txt_skus.value = ""
            txt_articulos.value = ""
            actualizar_vista_previa_monto()

        def procesar_texto_escaneado(texto_crudo):
            datos = (texto_crudo or "").strip()
            partes = [p.strip() for p in re.split(r"[|;\t]", datos)]
            sg_encontrado = partes[0]
            skus_detectados = int(partes[1]) if len(partes) == 3 and partes[1].isdigit() else 0
            arts_detectados = int(partes[2]) if len(partes) == 3 and partes[2].isdigit() else 0

            if not sg_encontrado:
                senal(False)
                _limpiar_campos_pedido()
                mostrar_alerta("No se pudo leer un código válido.", es_error=True, ms=3000)
                return

            if db.verificar_sg_existente(sg_encontrado, uid):
                mostrar_alerta(f"⚠️ El SG '{sg_encontrado}' ya existe en la base de datos.", es_error=True, ms=3500)
                senal(False)
                _limpiar_campos_pedido()
                return

            senal(True)
            txt_sg.value = sg_encontrado
            txt_skus.value = str(skus_detectados)
            txt_articulos.value = str(arts_detectados)
            actualizar_vista_previa_monto()
            mostrar_alerta(f"¡Leído! SG {sg_encontrado} | SKUs {txt_skus.value} | Cant. {txt_articulos.value}")

        # =================================================================
        #  ESCÁNER ÓPTICO (PC y Android)
        # =================================================================
        TIEMPO_MAX_ESCANEO = 15
        camara_activa = threading.Event()
        hilo_cam = {"t": None}

        def _estado_boton(activo):
            btn_escanear.content = _contenido_btn_escaner(activo)
            btn_escanear.bgcolor = TOKENS["danger"] if activo else COLOR_ACCENT
            page.update()

        def escanear_con_webcam_pc():
            cap = None
            codigo_encontrado = None
            error_camara = None
            try:
                cap = cv2.VideoCapture(0, cv2.CAP_DSHOW) if platform.system() == "Windows" else cv2.VideoCapture(0)
                if not cap.isOpened():
                    error_camara = "No se pudo abrir la cámara."
                    return
                ventana_nombre = "Escaner - Enfoque el codigo (ESC para salir)"
                inicio = datetime.now()
                while camara_activa.is_set():
                    if (datetime.now() - inicio).total_seconds() >= TIEMPO_MAX_ESCANEO:
                        error_camara = "No se detectó ningún código de barras o QR."
                        break
                    ret, frame = cap.read()
                    if not ret or frame is None:
                        error_camara = "Error al capturar imagen de la cámara."
                        break
                    codigo_encontrado = _decodificar_frame(frame)
                    if codigo_encontrado:
                        break
                    cv2.imshow(ventana_nombre, frame)
                    if cv2.waitKey(1) & 0xFF == 27:
                        break
                    if cv2.getWindowProperty(ventana_nombre, cv2.WND_PROP_VISIBLE) < 1:
                        break
            except Exception as ex:
                error_camara = f"Error en el escáner: {ex}"
            finally:
                try:
                    if cap is not None:
                        cap.release()
                except Exception:
                    pass
                try:
                    cv2.destroyAllWindows()
                    cv2.waitKey(1)
                except Exception:
                    pass
                camara_activa.clear()
                _estado_boton(False)

            if codigo_encontrado:
                procesar_texto_escaneado(codigo_encontrado)
            elif error_camara:
                senal(False)
                mostrar_alerta(error_camara, es_error=True, ms=3000)

        cam_estado = {"cam": None, "activa": False, "procesando": False, "token": 0, "ultimo_codigo": None, "ultimo_ts": None, "linterna": False}
        visor_camara_stack = ft.Stack(expand=True)
        overlay_camara = ft.Container(visible=False, expand=True, bgcolor="black", left=0, top=0, right=0, bottom=0, content=visor_camara_stack)
        _detector_qr = cv2.QRCodeDetector() if cv2 is not None else None

        def _decodificar_stream_o_bytes(evento):
            if np is None or evento is None:
                return None
            raw = bytes(evento) if isinstance(evento, (bytes, bytearray, memoryview)) else None
            if raw is None:
                for attr in ("bytes", "data", "image", "frame"):
                    val = getattr(evento, attr, None)
                    if isinstance(val, (bytes, bytearray, memoryview)) and len(val) > 0:
                        raw = bytes(val)
                        break
            if raw:
                if cv2 is not None:
                    frame = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if frame is not None:
                        return frame
                if Image is not None:
                    try:
                        return np.asarray(Image.open(io.BytesIO(raw)).convert("RGB"))
                    except Exception:
                        pass
            return None

        def _leer_codigo_desde_frame(frame):
            if frame is None or np is None:
                return None
            try:
                h, w = frame.shape[:2]
                recorte = frame[int(h * 0.06):int(h * 0.94), int(w * 0.04):int(w * 0.96)]
                if zxingcpp is not None or _detector_qr is not None:
                    for base in (recorte, frame):
                        for rot in (0, -1):
                            img_c = np.ascontiguousarray(base if rot == 0 else np.rot90(base, rot))
                            texto = _decodificar_frame(img_c)
                            if texto:
                                return texto
                            if _detector_qr is not None:
                                t_qr, _, _ = _detector_qr.detectAndDecode(img_c)
                                if t_qr and t_qr.strip():
                                    return t_qr.strip()
                if decodificar_code128 is not None:
                    gris = recorte[:, :, :3].mean(axis=2).astype(np.float32) if recorte.ndim == 3 else recorte.astype(np.float32)
                    return decodificar_code128(gris)
            except Exception as ex:
                print(f"Error leyendo frame: {ex}")
            return None

        async def cerrar_camara_movil(mensaje_error=None):
            cam_estado["activa"] = False
            cam_estado["token"] += 1
            cam_estado["ultimo_codigo"] = None
            cam_estado["ultimo_ts"] = None
            cam = cam_estado["cam"]
            cam_estado["cam"] = None
            if cam is not None:
                try:
                    if cam_estado["linterna"]:
                        await cam.set_flash_mode(fc.FlashMode.OFF)
                except Exception:
                    pass
                try:
                    await cam.stop_image_stream()
                except Exception:
                    pass
            cam_estado["linterna"] = False
            visor_camara_stack.controls.clear()
            overlay_camara.visible = False
            if overlay_camara in page.overlay:
                page.overlay.remove(overlay_camara)
            _estado_boton(False)
            if mensaje_error:
                senal(False)
                mostrar_alerta(mensaje_error, es_error=True, ms=3500)

        async def _temporizador_escaneo(token_actual, segundos=TIEMPO_MAX_ESCANEO):
            await asyncio.sleep(segundos)
            if cam_estado["activa"] and cam_estado["token"] == token_actual:
                await cerrar_camara_movil("No se detectó ningún código de barras o QR.")

        async def _al_recibir_cuadro(e):
            if not cam_estado["activa"] or cam_estado["procesando"]:
                return
            frame = _decodificar_stream_o_bytes(e)
            if frame is None:
                return
            cam_estado["procesando"] = True
            try:
                texto = await asyncio.to_thread(_leer_codigo_desde_frame, frame)
            finally:
                cam_estado["procesando"] = False
            if not texto or not cam_estado["activa"]:
                return
            ahora = datetime.now()
            previo, previo_ts = cam_estado.get("ultimo_codigo"), cam_estado.get("ultimo_ts")
            cam_estado["ultimo_codigo"], cam_estado["ultimo_ts"] = texto, ahora
            if previo == texto and previo_ts is not None and (ahora - previo_ts).total_seconds() <= 0.9:
                await cerrar_camara_movil()
                procesar_texto_escaneado(texto)

        async def abrir_camara_movil():
            if fc is None or permiso_camara is None:
                senal(False)
                mostrar_alerta("El escaneo con cámara no está disponible en este dispositivo.", es_error=True, ms=3000)
                return
            try:
                permiso = await permiso_camara.request(fph.Permission.CAMERA)
            except Exception:
                permiso = None
            if permiso != fph.PermissionStatus.GRANTED:
                senal(False)
                mostrar_alerta("Sin permiso de cámara. Actívalo en Ajustes.", es_error=True, ms=3500)
                return
            cam = fc.Camera(expand=True, preview_enabled=True, on_stream_image=_al_recibir_cuadro)
            ancho_rec = min(320, max(240, _ancho_disponible() - 40))
            visor_camara_stack.controls = [
                ft.Container(content=cam, expand=True),
                ft.Container(expand=True, alignment=ft.Alignment(0, 0), content=ft.Container(width=ancho_rec, height=210, border=ft.Border.all(3, TOKENS["cyan"]), border_radius=14)),
                ft.Container(bottom=28, left=18, right=18, content=ft.Button(content="✖ CANCELAR ESCANEO", bgcolor=TOKENS["danger"], color="white", height=48, on_click=lambda e: page.run_task(cerrar_camara_movil))),
            ]
            if overlay_camara not in page.overlay:
                page.overlay.append(overlay_camara)
            overlay_camara.visible = True
            _estado_boton(True)
            try:
                camaras = await cam.get_available_cameras()
                if not camaras:
                    raise RuntimeError("Sin cámaras")
                trasera = next((c for c in camaras if c.lens_direction == fc.CameraLensDirection.BACK), camaras[0])
                await cam.initialize(description=trasera, resolution_preset=fc.ResolutionPreset.HIGH, enable_audio=False, image_format_group=fc.ImageFormatGroup.YUV420)
                cam_estado["token"] += 1
                cam_estado["cam"] = cam
                cam_estado["activa"] = True
                await cam.start_image_stream()
                page.run_task(_temporizador_escaneo, cam_estado["token"], TIEMPO_MAX_ESCANEO)
            except Exception:
                await cerrar_camara_movil("No se pudo iniciar la cámara.")

        async def iniciar_escaneo(e):
            if es_movil:
                if overlay_camara.visible:
                    await cerrar_camara_movil()
                else:
                    await abrir_camara_movil()
                return
            if page.web or cv2 is None or (zxingcpp is None and decodificar_code128 is None):
                mostrar_alerta("Escaneo con cámara no disponible aquí. Ingresa el SG manualmente.", es_error=True)
                return
            if camara_activa.is_set():
                camara_activa.clear()
                return
            t = hilo_cam["t"]
            if t is not None and t.is_alive():
                return
            camara_activa.set()
            _estado_boton(True)
            hilo_cam["t"] = threading.Thread(target=escanear_con_webcam_pc, daemon=True)
            hilo_cam["t"].start()

        btn_escanear = ft.Button(
            content=_contenido_btn_escaner(activo=False), bgcolor=COLOR_ACCENT, color="white",
            height=84, expand=True, style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=16), padding=ft.Padding.symmetric(horizontal=10, vertical=10)),
            on_click=iniciar_escaneo,
        )

        # =================================================================
        #  LECTURA DE BOLETA POR IMAGEN
        # =================================================================
        def _comprimir_boleta(origen):
            if Image is None:
                return None
            try:
                img = Image.open(io.BytesIO(origen) if isinstance(origen, bytes) else origen).convert("L")
                img.thumbnail((900, 1700))
                salida = io.BytesIO()
                try:
                    img.save(salida, "WEBP", quality=60, method=4)
                except (KeyError, OSError):
                    salida = io.BytesIO()
                    img.save(salida, "JPEG", quality=70)
                return salida.getvalue()
            except Exception:
                return None

        async def _procesar_archivo_boleta_async(ruta_archivo=None, bytes_archivo=None):
            if analizar_imagen_boleta is None:
                mostrar_alerta("Módulo parser_boleta.py no encontrado.", es_error=True, ms=3500)
                return
            origen = bytes_archivo if bytes_archivo is not None else ruta_archivo
            if not origen:
                return
            estado["boleta"] = None
            btn_subir_boleta.disabled = True
            btn_subir_boleta.content = _contenido_btn_boleta(cargando=True)
            page.update()
            try:
                ok, res = await asyncio.to_thread(analizar_imagen_boleta, origen)
            finally:
                btn_subir_boleta.disabled = False
                btn_subir_boleta.content = _contenido_btn_boleta(cargando=False)
                page.update()
            if not ok:
                senal(False)
                mostrar_alerta(str(res), es_error=True, ms=4200)
                return
            sg_leido = (res.get("sg") or "").strip()
            skus_leidos = int(res.get("skus") or 0)
            arts_leidos = int(res.get("articulos") or 0)
            estado["hora_boleta"] = (res.get("hora") or "").strip()
            copia = await asyncio.to_thread(_comprimir_boleta, origen)
            estado["boleta"] = {"sg": sg_leido, "datos": copia} if copia else None
            if sg_leido and db.verificar_sg_existente(sg_leido, uid):
                mostrar_alerta(f"⚠️ El SG '{sg_leido}' ya existe.", es_error=True, ms=3500)
                senal(False)
                return
            senal(True)
            if sg_leido:
                txt_sg.value = sg_leido
            if skus_leidos > 0:
                txt_skus.value = str(skus_leidos)
            if arts_leidos > 0:
                txt_articulos.value = str(arts_leidos)
            actualizar_vista_previa_monto()
            mostrar_alerta(f"Boleta leída -> SG: {sg_leido or '-'} | SKUs: {skus_leidos} | Art.: {arts_leidos}", False, 4000)

        async def abrir_selector_boleta(e=None):
            try:
                picker = ft.FilePicker()
                res = picker.pick_files(dialog_title="Seleccionar boleta", allow_multiple=False, file_type=ft.FilePickerFileType.CUSTOM, allowed_extensions=["png", "jpg", "jpeg", "webp"], with_data=True)
                archivos = await res if asyncio.iscoroutine(res) else res
                if archivos:
                    archivo = archivos[0]
                    await _procesar_archivo_boleta_async(getattr(archivo, "path", None), getattr(archivo, "bytes", None))
                    return
            except Exception:
                pass
            mostrar_alerta("El selector de archivos no está disponible aquí. Ingresa el SG manualmente.", True, 3500)

        btn_subir_boleta = ft.Button(
            content=_contenido_btn_boleta(cargando=False), bgcolor=COLOR_PRIMARY, color="white",
            height=84, expand=True, style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=16), padding=ft.Padding.symmetric(horizontal=10, vertical=10)),
            on_click=abrir_selector_boleta,
        )

        # =================================================================
        #  OVERLAY RUTA OSRM (IDA Y VUELTA REALES DESDE LUGAR DE TRABAJO)
        # =================================================================
        lbl_mapa_titulo = ft.Text("Ruta de Despacho", size=16, weight=ft.FontWeight.BOLD, color="white", expand=True)
        lbl_mapa_km = ft.Text("Distancia: 0.0 km", size=18, weight=ft.FontWeight.BOLD, color=TOKENS["cyan"])
        lbl_mapa_detalle = ft.Text("", size=12, color="white")
        lbl_mapa_adicional = ft.Text("", size=14, weight=ft.FontWeight.BOLD, color=TOKENS["cyan"])
        contenedor_visor_mapa = ft.Container(bgcolor="#F1F5F9", border_radius=12, padding=12)

        async def _abrir_url_async(url):
            try:
                if hasattr(ft, "UrlLauncher"):
                    await ft.UrlLauncher().launch_url(url)
                    return
            except Exception:
                pass
            try:
                webbrowser.open(url)
            except Exception:
                pass

        def abrir_enlace_externo(url):
            if not url:
                return
            try:
                page.run_task(_abrir_url_async, url)
            except Exception:
                webbrowser.open(url)

        def cerrar_overlay_mapa(e=None):
            overlay_mapa.visible = False
            if overlay_mapa in page.overlay:
                page.overlay.remove(overlay_mapa)
            page.update()

        def aplicar_ruta_al_sg(e=None):
            if not sesion_activa():
                return
            sg_obj = estado.get("ruta_sg_sel", "").strip()
            ki = float(estado.get("ruta_km_ida", 0.0))
            kv = float(estado.get("ruta_km_vuelta", 0.0))
            if not sg_obj:
                mostrar_alerta("Selecciona o escribe un SG válido.", True)
                return
            ok, msg = db.asignar_km_a_sg(uid, sg_obj, ki, kv, tarifas["vigentes"])
            if ok:
                overlay_mapa.visible = False
                if overlay_mapa in page.overlay:
                    page.overlay.remove(overlay_mapa)
                actualizar_vista_diaria()
                actualizar_badge_nube()
                cargar_sgs_despacho()
                lanzar_sincronizacion()
                if estado["vista"] == "buscar_sg":
                    ejecutar_busqueda_sg()
                mostrar_alerta(msg, False, 4000)
            else:
                mostrar_alerta(msg, True, 3500)

        overlay_mapa = ft.Container(
            visible=False, expand=True, bgcolor=COLOR_PRIMARY, left=0, top=0, right=0, bottom=0,
            content=ft.SafeArea(
                expand=True,
                content=ft.Container(
                    padding=10, expand=True,
                    content=ft.Column([
                        ft.Container(
                            bgcolor=COLOR_PRIMARY, padding=12, border_radius=12,
                            content=ft.Column([
                                ft.Row([lbl_mapa_titulo, ft.Button(content="✖ CERRAR", bgcolor=TOKENS["danger"], color="white", height=36, on_click=cerrar_overlay_mapa)], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                                lbl_mapa_km,
                                lbl_mapa_detalle,
                                lbl_mapa_adicional,
                                ft.Row([
                                    ft.Button(content="✅ GUARDAR KM EN BD", bgcolor=COLOR_ACCENT, color="white", height=42, on_click=aplicar_ruta_al_sg),
                                    ft.Button(content="🗺️ ABRIR GOOGLE MAPS", bgcolor=COLOR_ACCENT, color="white", height=42, on_click=lambda e: abrir_enlace_externo(estado["ruta_url_maps"])),
                                ], spacing=8, wrap=True),
                            ], spacing=6),
                        ),
                        contenedor_visor_mapa,
                    ], scroll=ft.ScrollMode.ADAPTIVE, expand=True, spacing=8),
                ),
            ),
        )

        # =================================================================
        #  FUNCIONES DE PEDIDOS, TABLA, RESUMEN Y PDF
        # =================================================================
        def obtener_valores_numericos():
            try:
                skus = int(txt_skus.value) if txt_skus.value else 0
                arts = int(txt_articulos.value) if txt_articulos.value else 0
                return max(0, skus), max(0, arts)
            except ValueError:
                return 0, 0

        def actualizar_vista_previa_monto():
            skus, arts = obtener_valores_numericos()
            monto = calcular_monto(estado["modalidad"], skus, arts)
            lbl_estimado_txt.value = f"Guardar pedido · $ {monto:,.0f}".replace(",", ".")
            try:
                page.update()
            except Exception:
                pass

        def fmt_moneda(valor):
            return f"$ {valor:,.0f}".replace(",", ".")

        def eliminar_registro(pedido_id, sg_valor):
            if not sesion_activa():
                return
            db.eliminar_pedido(pedido_id, uid)
            actualizar_vista_diaria()
            if estado["vista"] == "buscar_sg":
                ejecutar_busqueda_sg()
            lanzar_sincronizacion(eliminar_sg=sg_valor)

        def confirmar_eliminar(pedido_id, sg_valor):
            def borrar(e):
                page.pop_dialog()
                eliminar_registro(pedido_id, sg_valor)
            page.show_dialog(ft.AlertDialog(
                title=ft.Text("Eliminar pedido"), content=ft.Text(f"Se borrará el SG {sg_valor}."),
                actions=[ft.TextButton("Cancelar", on_click=lambda e: page.pop_dialog()), ft.TextButton("Eliminar", on_click=borrar)],
            ))

        def abrir_dialogo_editar(p_id, fecha_actual_reg, sg_actual, tipo_actual, skus_actual, arts_actual, km_actual=0.0, km_ida_actual=0.0, km_vuelta_actual=0.0):
            if not sesion_activa():
                return
            ancho_dlg = min(320, max(230, _ancho_disponible() - 72))
            txt_edit_fecha = ft.TextField(label="Fecha (AAAA-MM-DD)", value=str(fecha_actual_reg), width=ancho_dlg)
            txt_edit_sg = ft.TextField(label="Número de SG", value=str(sg_actual), width=ancho_dlg)
            tipo_norm = str(tipo_actual).strip().capitalize()
            if tipo_norm not in ("Picking", "Driver", "Shopper"):
                tipo_norm = "Picking"
            dd_edit_tipo = ft.Dropdown(label="Modalidad", value=tipo_norm, options=[ft.dropdown.Option("Picking"), ft.dropdown.Option("Driver"), ft.dropdown.Option("Shopper")], width=ancho_dlg)
            txt_edit_skus = ft.TextField(label="Cant. SKUs", value=str(skus_actual), keyboard_type=ft.KeyboardType.NUMBER, width=ancho_dlg)
            txt_edit_arts = ft.TextField(label="Cant. Artículos", value=str(arts_actual), keyboard_type=ft.KeyboardType.NUMBER, width=ancho_dlg)
            ki_ini = float(km_ida_actual or 0.0) if (km_ida_actual or km_vuelta_actual) else float(km_actual or 0.0)
            kv_ini = float(km_vuelta_actual or 0.0) if (km_ida_actual or km_vuelta_actual) else float(km_actual or 0.0)
            txt_edit_ki = ft.TextField(label="Km Ida", value=f"{ki_ini:g}", keyboard_type=ft.KeyboardType.NUMBER, width=ancho_dlg)
            txt_edit_kv = ft.TextField(label="Km Vuelta", value=f"{kv_ini:g}", keyboard_type=ft.KeyboardType.NUMBER, width=ancho_dlg)

            def cerrar_dlg(e=None):
                try:
                    page.pop_dialog()
                except AttributeError:
                    dlg.open = False
                    page.update()

            def guardar_cambios(e):
                try:
                    nf = (txt_edit_fecha.value or "").strip()
                    nsg = (txt_edit_sg.value or "").strip()
                    nt = dd_edit_tipo.value or tipo_norm
                    nsk = int((txt_edit_skus.value or "0").strip())
                    nar = int((txt_edit_arts.value or "0").strip())
                    nki = float((txt_edit_ki.value or "0").strip().replace(",", "."))
                    nkv = float((txt_edit_kv.value or "0").strip().replace(",", "."))
                    if not nf or not nsg:
                        mostrar_alerta("Fecha y SG son obligatorios.", True)
                        return
                    datetime.strptime(nf, "%Y-%m-%d")
                    if nsk < 0 or nar < 0 or nki < 0 or nkv < 0:
                        mostrar_alerta("No se permiten valores negativos.", True)
                        return
                    if nt == "Picking":
                        nki, nkv = 0.0, 0.0
                    sg_ant = str(sg_actual).strip()
                    if nsg != sg_ant and db.verificar_sg_existente(nsg, uid):
                        mostrar_alerta(f"El SG '{nsg}' ya existe.", True)
                        return
                    nuevo_ing = calcular_monto(nt, nsk, nar, km_ida=nki, km_vuelta=nkv)
                    db.actualizar_pedido(p_id, uid, nf, nsg, nt, nsk, nar, nuevo_ing, km_recorridos=round(nki + nkv, 2), km_ida=nki, km_vuelta=nkv)
                    cerrar_dlg()
                    actualizar_vista_diaria()
                    actualizar_badge_nube()
                    lanzar_sincronizacion(eliminar_sg=sg_ant if nsg != sg_ant else None)
                    mostrar_alerta("Pedido actualizado.")
                except ValueError:
                    mostrar_alerta("Revisa fechas y números.", True)

            dlg = ft.AlertDialog(
                modal=True, title=ft.Text("Editar Pedido", weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                content=ft.Container(width=ancho_dlg, content=ft.Column([txt_edit_fecha, txt_edit_sg, dd_edit_tipo, txt_edit_skus, txt_edit_arts, txt_edit_ki, txt_edit_kv], tight=True, spacing=8, scroll=ft.ScrollMode.ADAPTIVE)),
                actions=[ft.TextButton("Cancelar", on_click=cerrar_dlg), ft.Button(content="Guardar", bgcolor=COLOR_PRIMARY, color="white", on_click=guardar_cambios)],
            )
            page.show_dialog(dlg)

        MIN_DIGITOS_SG = 5
        txt_buscar_sg = ft.TextField(label="Control interno o SG", border_radius=12, keyboard_type=ft.KeyboardType.NUMBER, prefix_icon=ft.Icons.TAG_ROUNDED, suffix=ft.IconButton(icon=ft.Icons.SEARCH_ROUNDED, on_click=lambda e: ejecutar_busqueda_sg()), on_change=lambda e: ejecutar_busqueda_sg(), on_submit=lambda e: ejecutar_busqueda_sg())
        resultado_sg_container = ft.Column(spacing=10)

        def _control_interno(sg):
            return str(sg).partition("-")[2].strip()

        def _buscar_registros_sg_local(termino):
            candidatos = db.buscar_pedidos_por_sg(uid, termino)
            por_control = [r for r in candidatos if _control_interno(r[2]) == termino or (len(termino) >= MIN_DIGITOS_SG and _control_interno(r[2]).endswith(termino))]
            if por_control or len(termino) < MIN_DIGITOS_SG:
                return por_control
            return [r for r in candidatos if str(r[2]).strip().endswith(termino) or str(r[2]).partition("-")[0].strip().endswith(termino)]

        def _ver_boleta(datos):
            page.show_dialog(ft.AlertDialog(content_padding=8, content=ft.Container(width=360, height=600, content=ft.InteractiveViewer(max_scale=5, content=ft.Image(src=datos, fit=ft.BoxFit.CONTAIN))), actions=[ft.TextButton("Cerrar", on_click=lambda e: page.pop_dialog())]))

        def _datos_ficha_sg(fila):
            p_id, fecha, sg, tipo, skus, arts, ingreso = fila[:7]
            km_reg = float(fila[7]) if len(fila) > 7 else 0.0
            sinc_flag = fila[8] if len(fila) > 8 else 1
            ki = float(fila[10]) if len(fila) > 10 else 0.0
            kv = float(fila[11]) if len(fila) > 11 else 0.0
            tipo_cap = str(tipo or "Picking").strip().capitalize()
            km_cfg = tarifas["vigentes"].get("Kilometro", {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO})
            t_ida = float(km_cfg.get("base", TARIFA_KM_IDA_DEFECTO))
            t_vuelta = float(km_cfg.get("unidad", TARIFA_KM_VUELTA_DEFECTO))
            if ki > 0 or kv > 0:
                adicional_km = ki * t_ida + kv * t_vuelta
                despacho_txt = f"{ki:g} km ida + {kv:g} km vuelta (+ {fmt_moneda(adicional_km)})"
            elif km_reg > 0:
                adicional_km = km_reg * (t_ida + t_vuelta)
                despacho_txt = f"{km_reg:g} km (+ {fmt_moneda(adicional_km)})"
            else:
                adicional_km = 0.0
                despacho_txt = "No aplica (Picking)" if tipo_cap == "Picking" else "0 km registrados"

            return _card_elevada(
                ft.Column([
                    ft.Row([ft.Text(f"SG: {sg}", size=18, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY, expand=True), ft.Container(padding=ft.Padding.symmetric(horizontal=10, vertical=4), border_radius=12, bgcolor=TOKENS["accent_soft"], content=ft.Text(fmt_moneda(ingreso), size=16, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT))]),
                    ft.Text(f"📅 Fecha: {fecha}  |  🏷️ {tipo_cap}", size=14, color=COLOR_PRIMARY),
                    ft.Text(f"📦 SKUs: {skus}  |  🔢 Art.: {arts}", size=14, color=COLOR_PRIMARY),
                    ft.Text(f"🚚 Ruta: {despacho_txt}", size=14, color=COLOR_PRIMARY),
                    ft.Text(f"☁️ {'Sincronizado' if sinc_flag else 'Pendiente'}", size=12, color=COLOR_MUTED),
                    ft.Row([
                        ft.Button(content="✏️ Editar", bgcolor=COLOR_PRIMARY, color="white", height=36, on_click=lambda e, pid=p_id, f=fecha, s=sg, t=tipo_cap, sk=skus, ar=arts, km=km_reg, a=ki, b=kv: abrir_dialogo_editar(pid, f, s, t, sk, ar, km, a, b)),
                        ft.Button(content="🗑️ Eliminar", bgcolor=TOKENS["danger"], color="white", height=36, on_click=lambda e, pid=p_id, s=sg: confirmar_eliminar(pid, s)),
                    ], spacing=8),
                ], spacing=6, tight=True),
                padding=14, radius=14, border_color=TOKENS["border_strong"],
            )

        def _construir_ficha_sg(fila):
            ficha = _datos_ficha_sg(fila)
            datos = db.obtener_boleta(fila[0], uid)
            if not datos:
                return ficha
            return ft.Column([ficha, ft.Button(content="Ver boleta", icon=ft.Icons.RECEIPT_LONG_ROUNDED, on_click=lambda e: _ver_boleta(datos))], horizontal_alignment=ft.CrossAxisAlignment.STRETCH)

        def ejecutar_busqueda_sg(e=None, intentar_nube=False):
            if not sesion_activa():
                return
            termino = (txt_buscar_sg.value or "").strip()
            digitos = termino.replace("-", "")
            if not digitos.isdigit() or (len(digitos) < MIN_DIGITOS_SG and not _buscar_registros_sg_local(termino)):
                resultado_sg_container.controls = [ft.Text(f"Escribe tu control interno o al menos {MIN_DIGITOS_SG} dígitos del SG.", size=14, color=COLOR_MUTED)]
                page.update()
                return
            encontrados = _buscar_registros_sg_local(termino)
            if encontrados:
                resultado_sg_container.controls = [_construir_ficha_sg(encontrados[0])]
            else:
                resultado_sg_container.controls = [ft.Text(f"No se encontró {termino} en este teléfono.", size=14, color=COLOR_MUTED)]
            page.update()

        def limpiar_busqueda_sg(e=None):
            txt_buscar_sg.value = ""
            resultado_sg_container.controls = [ft.Text("Escribe tu control interno o el SG.", size=14, color=COLOR_MUTED)]
            page.update()

        def abrir_boleta_pedido(pedido_id):
            datos = db.obtener_boleta(pedido_id, uid)
            if datos:
                _ver_boleta(datos)
            else:
                mostrar_alerta("No hay registro de boleta.", False, 2500)

        def renderizar_tabla(registros):
            lista_pedidos_container.controls.clear()
            total_dinero = 0.0
            filas = []
            for fila in registros:
                p_id, fecha, sg, tipo, skus, arts, ingreso = fila[:7]
                km_reg = float(fila[7]) if len(fila) > 7 and fila[7] is not None else 0.0
                hora_reg = str(fila[9] or "")[:5] if len(fila) > 9 else ""
                ki = float(fila[10] or 0.0) if len(fila) > 10 else 0.0
                kv = float(fila[11] or 0.0) if len(fila) > 11 else 0.0
                total_dinero += float(ingreso or 0.0)
                tipo_cap = str(tipo).capitalize()
                km_txt = f" · {ki:g}i/{kv:g}v km" if (ki > 0 or kv > 0) else (f" · {km_reg:g} km" if km_reg > 0 else "")
                detalle = f"{tipo_cap} · {skus} SKU · {arts} art.{km_txt}"
                filas.append(_card_elevada(
                    ft.Row([
                        ft.Container(width=46, height=46, border_radius=14, alignment=ft.Alignment(0, 0), bgcolor=color_modo.get(tipo_cap, COLOR_ACCENT), content=ft.Icon(icono_modo.get(tipo_cap, ft.Icons.INVENTORY_2_ROUNDED), color="white", size=24)),
                        ft.Column([
                            ft.Text(f"SG {sg}", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT),
                            ft.Text(detalle, size=12, color=COLOR_MUTED),
                            ft.Text(f"{fecha}  {hora_reg}", size=11, color=COLOR_MUTED),
                        ], spacing=2, expand=True),
                        ft.Column([
                            ft.Text(fmt_moneda(ingreso), size=16, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                            ft.Row([
                                ft.IconButton(icon=ft.Icons.RECEIPT_LONG_ROUNDED, icon_size=18, icon_color=COLOR_ACCENT, on_click=lambda e, pid=p_id: abrir_boleta_pedido(pid)),
                                ft.IconButton(icon=ft.Icons.EDIT_OUTLINED, icon_size=18, icon_color=COLOR_MUTED, on_click=lambda e, pid=p_id, f=fecha, s=sg, t=tipo, sk=skus, ar=arts, km=km_reg, a=ki, b=kv: abrir_dialogo_editar(pid, f, s, t, sk, ar, km, a, b)),
                                ft.IconButton(icon=ft.Icons.DELETE_OUTLINE_ROUNDED, icon_size=18, icon_color=TOKENS["danger"], on_click=lambda e, pid=p_id, s=sg: confirmar_eliminar(pid, s)),
                            ], spacing=0, tight=True),
                        ], spacing=0, horizontal_alignment=ft.CrossAxisAlignment.END),
                    ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    padding=12, radius=16,
                ))

            if estado["vista"] == "consultas" and not estado["mostrar"]:
                lista_pedidos_container.controls.append(ft.Text("Selecciona un filtro o rango y pulsa «CONSULTAR RANGO» o «VER DÍA».", size=14, color=COLOR_MUTED))
            elif filas:
                lista_pedidos_container.controls.extend(filas)
            else:
                lista_pedidos_container.controls.append(ft.Text("No hay pedidos registrados en este período.", color=COLOR_MUTED))

            tramos = db.obtener_retenciones()
            if (estado["vista"] == "inicio" or estado["mostrar"]) and registros:
                detalle_ret, _rt, liq = calcular_retenciones_por_registros(registros, tramos)
                lbl_total_dia.value = fmt_moneda(total_dinero)
                lbl_liquido_dia.value = fmt_moneda(liq)
                if len(detalle_ret) == 1:
                    lbl_titulo_liquido.value = f"Líquido SII (-{detalle_ret[0]['pct_txt']}%)"
                else:
                    lbl_titulo_liquido.value = f"Líquido SII (mixto {len(detalle_ret)} tasas)"
                lbl_conteo_dia.value = f"{len(registros)} pedido(s) registrado(s)"
            else:
                t_ref = tasa_retencion_para_fecha(txt_fecha.value.strip(), tramos)
                lbl_titulo_liquido.value = f"Líquido SII (-{formatear_porcentaje(t_ref)}%)"
                lbl_total_dia.value = fmt_moneda(0)
                lbl_liquido_dia.value = fmt_moneda(0)
                lbl_conteo_dia.value = "0 pedido(s) registrado(s)"
            page.update()

        def actualizar_vista_diaria():
            if not sesion_activa():
                return
            if estado["vista"] in ("buscar_sg", "gestion"):
                lbl_titulo_lista.visible = False
                lista_pedidos_container.controls.clear()
                page.update()
                return
            if estado["vista"] == "consultas" and estado["rango"]:
                desde, hasta = estado["rango"]
                registros = db.obtener_pedidos_por_rango(desde, hasta, uid)
                lbl_titulo_total.value = "Ingreso total del rango"
                lbl_titulo_lista.value = f"Pedidos del {desde} al {hasta}"
                lbl_titulo_lista.visible = estado["mostrar"]
                estado["periodo_texto"] = f"Del {desde} al {hasta}"
            else:
                fecha_sel = txt_fecha.value.strip()
                registros = db.obtener_pedidos_por_rango(fecha_sel, fecha_sel, uid)
                lbl_titulo_total.value = "Ingreso total del día"
                lbl_titulo_lista.value = f"Pedidos del {fecha_sel}"
                lbl_titulo_lista.visible = estado["mostrar"] if estado["vista"] == "consultas" else True
                estado["periodo_texto"] = f"Día {fecha_sel}"
            estado["registros"] = registros if estado["mostrar"] else []
            renderizar_tabla(registros)

        def volver_a_dia(e=None):
            estado["rango"] = None
            estado["mostrar"] = True
            actualizar_vista_diaria()

        def ver_pedidos_del_dia(e=None):
            estado["rango"] = None
            estado["mostrar"] = True
            actualizar_vista_diaria()

        def borrar_consulta(e=None):
            estado["rango"] = None
            estado["mostrar"] = False
            txt_desde.value = primer_dia_mes
            txt_hasta.value = fecha_actual
            actualizar_vista_diaria()

        def consultar_rango(e=None):
            try:
                d = datetime.strptime(txt_desde.value.strip(), "%Y-%m-%d")
                h = datetime.strptime(txt_hasta.value.strip(), "%Y-%m-%d")
            except ValueError:
                mostrar_alerta("Fechas inválidas. Usa AAAA-MM-DD.", es_error=True)
                return
            if d > h:
                mostrar_alerta("La fecha 'Desde' no puede ser mayor que 'Hasta'.", es_error=True)
                return
            estado["rango"] = (d.strftime("%Y-%m-%d"), h.strftime("%Y-%m-%d"))
            estado["mostrar"] = True
            actualizar_vista_diaria()

        def rango_rapido(tipo):
            hoy = datetime.now()
            if tipo == "semana":
                desde, hasta = hoy - timedelta(days=hoy.weekday()), hoy
            elif tipo == "mes":
                desde, hasta = hoy.replace(day=1), hoy
            else:
                hasta = hoy.replace(day=1) - timedelta(days=1)
                desde = hasta.replace(day=1)
            txt_desde.value = desde.strftime("%Y-%m-%d")
            txt_hasta.value = hasta.strftime("%Y-%m-%d")
            consultar_rango()

        def abrir_calendario(campo):
            def al_elegir(e):
                if e.control.value:
                    campo.value = e.control.value.strftime("%Y-%m-%d")
                    page.update()
            dp = ft.DatePicker(on_change=al_elegir)
            page.show_dialog(dp)

        def boton_calendario(campo):
            return ft.Container(content=ft.Icon(ft.Icons.CALENDAR_MONTH_ROUNDED, size=20, color=COLOR_PRIMARY), padding=10, border_radius=12, bgcolor=TOKENS["accent_soft"], border=ft.Border.all(1, TOKENS["accent_border"]), ink=True, on_click=lambda e: abrir_calendario(campo))

        def boton_rango(texto, color, accion):
            return ft.Button(content=texto, bgcolor=color, color="white", height=40, style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=10)), on_click=accion)

        # =================================================================
        #  GESTIÓN (Despacho + Usuarios + Tarifas / Retención SII / Base)
        # =================================================================
        panel_gestion = ft.Container(visible=False, bgcolor=COLOR_CARD, padding=16, border_radius=20, border=ft.Border.all(1, COLOR_BORDER))
        subpanel_despacho = ft.Column(visible=True, spacing=10)
        subpanel_usuarios = ft.Column(visible=False, spacing=10)
        subpanel_tarifas = ft.Column(visible=False, spacing=10)

        ancho_desp_base = min(460, max(250, _ancho_disponible() - 48))
        dd_sg_despacho = ft.Dropdown(label="Seleccionar SG (Driver / Shopper)", width=ancho_desp_base, on_select=lambda e: setattr(txt_sg_despacho_manual, "value", dd_sg_despacho.value or "") or page.update())
        txt_sg_despacho_manual = ft.TextField(label="SG asociado", hint_text="Número de SG Driver/Shopper", border_radius=12, width=ancho_desp_base)
        txt_direccion_despacho = ft.TextField(label="Dirección de entrega del pedido", hint_text="Ej: Av. Libertador Bernardo O'Higgins 3400, Estación Central", border_radius=12, width=ancho_desp_base)
        btn_trazar_ruta = ft.Button(content="🗺️ TRAZAR RUTA IDA Y VUELTA (OSRM)", bgcolor=COLOR_ACCENT, color="white", height=46, width=ancho_desp_base, style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=12)), on_click=lambda e: iniciar_despacho_maps(e))

        def cargar_sgs_despacho():
            pedidos_ds = db.obtener_pedidos_despacho_recientes(uid)
            opciones = []
            for p in pedidos_ds:
                sg_p, tipo_p, km_p = str(p[2]), str(p[3]).capitalize(), float(p[7] or 0.0)
                etq = f"{sg_p} ({tipo_p} - {p[1]})" + (f" [{km_p:g} km]" if km_p > 0 else "")
                opciones.append(ft.dropdown.Option(key=sg_p, text=etq))
            dd_sg_despacho.options = opciones
            if opciones and not txt_sg_despacho_manual.value:
                dd_sg_despacho.value = opciones[0].key
                txt_sg_despacho_manual.value = opciones[0].key

        async def _obtener_gps_actual():
            if es_movil:
                if geolocalizador is None:
                    mostrar_alerta("Módulo GPS no disponible.", True, 3500)
                    return None
                try:
                    if not await geolocalizador.is_location_service_enabled():
                        mostrar_alerta("Activa el GPS del teléfono.", True, 3500)
                        return None
                    permiso = await geolocalizador.request_permission()
                    if permiso not in (ftg.GeolocatorPermissionStatus.WHILE_IN_USE, ftg.GeolocatorPermissionStatus.ALWAYS):
                        mostrar_alerta("Sin permiso de ubicación.", True, 3500)
                        return None
                    pos = await asyncio.wait_for(geolocalizador.get_current_position(), timeout=25)
                    return float(pos.latitude), float(pos.longitude), "Ubicación actual (GPS)"
                except Exception as ex:
                    mostrar_alerta(f"Error GPS: {ex}", True, 3500)
                    return None
            origen_ip = await asyncio.to_thread(_obtener_ubicacion_actual_ip)
            if not origen_ip:
                mostrar_alerta("No se pudo obtener ubicación por IP.", True, 3000)
                return None
            return origen_ip

        async def _ejecutar_calculo_ruta(sg_sel, destino_txt):
            try:
                base = db.obtener_base_ruta(uid)
                lat_ori, lon_ori, nombre_ori = float(base["lat"]), float(base["lon"]), base["direccion"]
                geo = await asyncio.to_thread(_geocodificar_direccion, destino_txt)
                if not geo:
                    mostrar_alerta("No se encontró la dirección de entrega. Agrega comuna o ciudad.", True, 3500)
                    return
                lat_dst, lon_dst, nombre_dst = geo

                ruta_ida = await asyncio.to_thread(_calcular_mejor_ruta_osrm, lat_ori, lon_ori, lat_dst, lon_dst)
                ruta_vuelta = await asyncio.to_thread(_calcular_mejor_ruta_osrm, lat_dst, lon_dst, lat_ori, lon_ori)
                if not ruta_ida or not ruta_vuelta:
                    mostrar_alerta("No se pudo trazar la ruta vial completa (ida y vuelta).", True, 3500)
                    return

                km_ida, mins_ida = ruta_ida
                km_vuelta, mins_vuelta = ruta_vuelta
                km_total = round(km_ida + km_vuelta, 2)

                km_cfg = tarifas["vigentes"].get("Kilometro", {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO})
                tarifa_ida = float(km_cfg.get("base", TARIFA_KM_IDA_DEFECTO))
                tarifa_vuelta = float(km_cfg.get("unidad", TARIFA_KM_VUELTA_DEFECTO))
                adicional_clp = (km_ida * tarifa_ida) + (km_vuelta * tarifa_vuelta)

                url_maps = (
                    f"https://www.google.com/maps/dir/?api=1"
                    f"&origin={lat_ori},{lon_ori}&destination={lat_ori},{lon_ori}"
                    f"&waypoints={lat_dst},{lon_dst}&travelmode=driving"
                )

                estado["ruta_km_ida"] = km_ida
                estado["ruta_km_vuelta"] = km_vuelta
                estado["ruta_actual_km"] = km_total
                estado["ruta_url_maps"] = url_maps
                estado["ruta_sg_sel"] = sg_sel

                lbl_mapa_titulo.value = f"Ruta Ida/Vuelta — SG {sg_sel}"
                lbl_mapa_km.value = f"📏 Ida: {km_ida:g} km (~{mins_ida} min)  |  Vuelta: {km_vuelta:g} km (~{mins_vuelta} min)"
                lbl_mapa_detalle.value = f"Base: {nombre_ori[:60]}  ↔  Entrega: {nombre_dst[:60]}"
                lbl_mapa_adicional.value = f"Total ruta ({km_total:g} km): + $ {adicional_clp:,.0f}".replace(",", ".")

                contenedor_visor_mapa.content = ft.Column([
                    ft.Text(f"Partida / Retorno: {nombre_ori}", size=12, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                    ft.Text(f"Entrega: {nombre_dst}", size=12, color="#334155"),
                    ft.Text(f"Tramo Ida: {km_ida:g} km × ${tarifa_ida:g} = $ {km_ida * tarifa_ida:,.0f}".replace(",", "."), size=13, color=COLOR_PRIMARY),
                    ft.Text(f"Tramo Vuelta: {km_vuelta:g} km × ${tarifa_vuelta:g} = $ {km_vuelta * tarifa_vuelta:,.0f}".replace(",", "."), size=13, color=COLOR_PRIMARY),
                ], spacing=6)

                if overlay_mapa not in page.overlay:
                    page.overlay.append(overlay_mapa)
                overlay_mapa.visible = True
                page.update()
            except Exception as ex:
                mostrar_alerta(f"Error al calcular ruta: {ex}", True, 3500)

        def iniciar_despacho_maps(e):
            if not sesion_activa():
                return
            sg_sel = (txt_sg_despacho_manual.value or dd_sg_despacho.value or "").strip()
            destino_txt = (txt_direccion_despacho.value or "").strip()
            if not sg_sel or not destino_txt:
                mostrar_alerta("Ingresa el SG y la dirección de entrega.", True)
                return
            mostrar_alerta("Calculando ruta de ida y vuelta...", False, 2000)
            page.run_task(_ejecutar_calculo_ruta, sg_sel, destino_txt)

        def renderizar_despacho():
            cargar_sgs_despacho()
            base_act = db.obtener_base_ruta(uid)
            w_desp = min(500, max(240, _ancho_disponible() - 48))
            for c in (dd_sg_despacho, txt_sg_despacho_manual, txt_direccion_despacho, btn_trazar_ruta):
                c.width = w_desp
            subpanel_despacho.controls = [
                ft.Text("Despacho y Cálculo de Ruta (Ida + Vuelta)", size=16, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                ft.Text(f"Punto de partida/retorno actual: {base_act['direccion']}", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                ft.Text("Puedes cambiar tu lugar de trabajo en la pestaña Tarifas. Picking no aplica recargo por km.", size=12, color=COLOR_MUTED),
                dd_sg_despacho, txt_sg_despacho_manual, txt_direccion_despacho, btn_trazar_ruta,
            ]

        tab_despacho_btn = ft.Button(content="🚚 Despacho", bgcolor=COLOR_PRIMARY, color="white", height=36, on_click=lambda e: seleccionar_subpanel_gestion("despacho"))
        tab_usuarios_btn = ft.Button(content="👥 Usuarios", bgcolor="#475569", color="white", height=36, visible=es_admin, on_click=lambda e: seleccionar_subpanel_gestion("usuarios"))
        tab_tarifas_btn = ft.Button(content="💲 Tarifas" if es_admin else "💲 Mis tarifas", bgcolor=COLOR_ACCENT, color="white", height=36, on_click=lambda e: seleccionar_subpanel_gestion("tarifas"))

        def _nube_admin():
            if not cloud.id_token and clave_sesion:
                cloud.autenticar_o_registrar(rut_usuario, clave_sesion)

        subpanel_contingencia, reiniciar_contingencia = crear_panel_contingencia(page, db, cloud, uid, _nube_admin)
        tab_contingencia_btn = ft.Button(content="Contingencia", icon=ft.Icons.SUPPORT_AGENT_ROUNDED, bgcolor="#0B1B4D", color="white", height=36, visible=es_admin, on_click=lambda e: seleccionar_subpanel_gestion("contingencia"))

        def _bloque_lugar_trabajo():
            base_actual = db.obtener_base_ruta(uid)
            tf_dir = ft.TextField(label="Dirección de tu lugar de trabajo", value=base_actual["direccion"], border_radius=12, expand=True)
            lbl_estado_base = ft.Text(f"Guardado: {base_actual['direccion']} ({base_actual['lat']:.5f}, {base_actual['lon']:.5f})", size=11, color=COLOR_MUTED)
            btn_confirmar = ft.Button(content="CONFIRMAR Y GUARDAR BASE", bgcolor=COLOR_PRIMARY, color="white", height=40, visible=False)
            btn_ver_mapa = ft.TextButton("Ver en mapa", icon=ft.Icons.MAP_ROUNDED, visible=False)

            def _mostrar_candidata(dir_txt, lat, lon):
                estado["base_candidata"] = {"direccion": dir_txt, "lat": lat, "lon": lon}
                lbl_estado_base.value = f"Por confirmar: {dir_txt[:70]} ({lat:.5f}, {lon:.5f})"
                url = f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
                btn_ver_mapa.on_click = lambda e: abrir_enlace_externo(url)
                btn_ver_mapa.visible = True
                btn_confirmar.visible = True
                page.update()

            async def _buscar_dir(e):
                q = (tf_dir.value or "").strip()
                if not q:
                    mostrar_alerta("Escribe una dirección primero.", True)
                    return
                geo = await asyncio.to_thread(_geocodificar_direccion, q)
                if not geo:
                    mostrar_alerta("No se encontró esa dirección.", True)
                    return
                _mostrar_candidata(q, geo[0], geo[1])

            async def _usar_gps(e):
                gps = await _obtener_gps_actual()
                if not gps:
                    return
                _mostrar_candidata(f"Ubicación GPS ({gps[0]:.4f}, {gps[1]:.4f})", gps[0], gps[1])

            def _guardar_confirmada(e):
                cand = estado.get("base_candidata")
                if not cand:
                    return
                ok, msg = db.guardar_base_ruta(uid, cand["direccion"], cand["lat"], cand["lon"], pendiente=1)
                if ok:
                    estado["base_candidata"] = None
                    btn_confirmar.visible = False
                    lbl_estado_base.value = f"Guardado: {cand['direccion']} ({cand['lat']:.5f}, {cand['lon']:.5f})"
                    lanzar_sincronizacion()
                mostrar_alerta(msg, es_error=not ok)
                page.update()

            btn_confirmar.on_click = _guardar_confirmada

            return ft.Container(
                padding=12, border_radius=12, bgcolor=TOKENS["surface_soft"], border=ft.Border.all(1, COLOR_BORDER),
                content=ft.Column([
                    ft.Text("Lugar de trabajo (punto de partida y retorno)", size=14, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                    tf_dir,
                    ft.Row([
                        ft.Button(content="Buscar dirección", height=36, bgcolor=COLOR_ACCENT, color="white", on_click=lambda e: page.run_task(_buscar_dir, e)),
                        ft.Button(content="Usar mi ubicación actual", height=36, bgcolor="#475569", color="white", on_click=lambda e: page.run_task(_usar_gps, e)),
                    ], wrap=True, spacing=8),
                    lbl_estado_base,
                    ft.Row([btn_ver_mapa, btn_confirmar], wrap=True, spacing=8),
                ], spacing=8),
            )

        def seleccionar_subpanel_gestion(tab):
            subpanel_contingencia.visible = (tab == "contingencia") and es_admin
            if subpanel_contingencia.visible:
                reiniciar_contingencia()
            subpanel_despacho.visible = tab == "despacho"
            subpanel_usuarios.visible = (tab == "usuarios") and es_admin
            subpanel_tarifas.visible = tab == "tarifas"
            if tab == "despacho":
                renderizar_despacho()
            elif tab == "usuarios" and es_admin:
                renderizar_usuarios()
            elif tab == "tarifas":
                renderizar_tarifas() if es_admin else renderizar_tarifas_usuario()
            page.update()

        def renderizar_tarifas_usuario():
            std = tarifas["estandar"]
            vig = tarifas["vigentes"]
            detalle = {"Driver": "por artículo", "Shopper": "por unidad"}
            campos, filas, referencias = {}, [], []
            for tipo in TIPOS_TARIFA_PERSONAL:
                t = vig[tipo]
                e = std.get(tipo, t)
                tf_base = ft.TextField(label=f"{tipo}: base ($)", value=f"{t['base']:g}", keyboard_type=ft.KeyboardType.NUMBER, expand=True)
                tf_unidad = ft.TextField(label=f"{tipo}: {detalle[tipo]} ($)", value=f"{t['unidad']:g}", keyboard_type=ft.KeyboardType.NUMBER, expand=True)
                campos[tipo] = (tf_base, tf_unidad)
                filas.append(ft.Row([tf_base, tf_unidad], spacing=8))
                referencias.append(ft.Text(f"Estándar {tipo}: base {fmt_moneda(e['base'])} · {detalle[tipo]} {fmt_moneda(e['unidad'])}", size=12, color=COLOR_MUTED))

            def guardar_mis_tarifas(e):
                if not sesion_activa():
                    return
                try:
                    nuevas = {tipo: {"base": float((b.value or "").strip().replace(",", ".")), "unidad": float((u.value or "").strip().replace(",", "."))} for tipo, (b, u) in campos.items()}
                except ValueError:
                    mostrar_alerta("Revisa que todos los montos sean números.", es_error=True)
                    return
                ok, mensaje = db.guardar_tarifas_usuario(uid, nuevas)
                if ok:
                    refrescar_tarifas_vigentes()
                    lanzar_sincronizacion()
                mostrar_alerta(mensaje, es_error=not ok)

            def restablecer_mis_tarifas(e):
                if not sesion_activa():
                    return
                ok, mensaje = db.restablecer_tarifas_usuario(uid)
                if ok:
                    refrescar_tarifas_vigentes()
                    lanzar_sincronizacion()
                    renderizar_tarifas_usuario()
                    page.update()
                mostrar_alerta(mensaje, es_error=not ok)

            tramos = db.obtener_retenciones()
            resumen_ret = " | ".join(f"{formatear_porcentaje(r['tasa'])}% desde {r['desde']}" for r in tramos)

            subpanel_tarifas.controls = [
                ft.Text("Mis tarifas", size=16, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                *filas, *referencias,
                ft.Button(content="GUARDAR MIS TARIFAS", bgcolor=COLOR_ACCENT, color="white", height=44, on_click=guardar_mis_tarifas),
                ft.Button(content="RESTABLECER A ESTÁNDAR", bgcolor=COLOR_MUTED, color="white", height=40, on_click=restablecer_mis_tarifas),
                ft.Divider(height=8),
                ft.Text(f"Retención SII vigente (definida por Admin): {resumen_ret}", size=12, color=COLOR_MUTED),
                _bloque_lugar_trabajo(),
            ]

        def cambiar_estado_usuario(usuario_id, activar):
            u_obj = db.obtener_usuario(usuario_id)
            if db.cambiar_estado(uid, usuario_id, activar):
                if u_obj and cloud.id_token:
                    cloud.guardar_perfil_usuario(u_obj["rut"], u_obj["nombre"], u_obj["correo"], u_obj["rol"], activar, revisado=True)
                mostrar_alerta("Usuario activado." if activar else "Usuario suspendido.")
            renderizar_usuarios()

        def rechazar_usuario(usuario_id):
            u_obj = db.obtener_usuario(usuario_id)
            if db.rechazar_usuario(uid, usuario_id):
                if u_obj and cloud.id_token:
                    cloud.guardar_perfil_usuario(u_obj["rut"], u_obj["nombre"], u_obj["correo"], "usuario", False, revisado=True, rechazado=True)
                mostrar_alerta("Solicitud rechazada.")
            renderizar_usuarios()

        def renderizar_usuarios():
            usuarios = db.listar_usuarios(uid)
            pendientes = sum(1 for u in usuarios if not u["activo"])
            tab_usuarios_btn.content = f"👥 Usuarios ({pendientes})" if pendientes else "👥 Usuarios"
            filas = []
            for u in usuarios:
                if u["rol"] == "admin":
                    estado_txt, acciones = "👑 Admin", []
                else:
                    estado_txt = "✅ Activo" if u["activo"] else "⏳ Pendiente"
                    acciones = [ft.Button(content="Suspender" if u["activo"] else "Aprobar", bgcolor=TOKENS["danger"] if u["activo"] else COLOR_ACCENT, color="white", height=32, on_click=lambda e, i=u["id"], a=u["activo"]: cambiar_estado_usuario(i, not a))]
                    if not u["activo"]:
                        acciones.append(ft.Button(content="Rechazar", bgcolor=COLOR_MUTED, color="white", height=32, on_click=lambda e, i=u["id"]: rechazar_usuario(i)))
                filas.append(ft.DataRow(cells=[ft.DataCell(ft.Text(u["rut"], size=12)), ft.DataCell(ft.Text(u["nombre"], size=12)), ft.DataCell(ft.Text(u["correo"] or "-", size=12)), ft.DataCell(ft.Text(estado_txt, size=12)), ft.DataCell(ft.Row(acciones, spacing=6))]))
            tabla = ft.DataTable(columns=[ft.DataColumn(ft.Text("RUT", size=12, weight=ft.FontWeight.BOLD)), ft.DataColumn(ft.Text("Nombre", size=12, weight=ft.FontWeight.BOLD)), ft.DataColumn(ft.Text("Correo", size=12, weight=ft.FontWeight.BOLD)), ft.DataColumn(ft.Text("Estado", size=12, weight=ft.FontWeight.BOLD)), ft.DataColumn(ft.Text("Acción", size=12, weight=ft.FontWeight.BOLD))], rows=filas, column_spacing=14, horizontal_margin=8)
            subpanel_usuarios.controls = [ft.Text("Aprobar, rechazar o suspender usuarios", size=16, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY), ft.Container(content=ft.Row([tabla], scroll=ft.ScrollMode.AUTO), border=ft.Border.all(1, COLOR_BORDER), border_radius=10)]
            try:
                page.update()
            except Exception:
                pass

        def renderizar_tarifas():
            actuales = db.obtener_tarifas()
            detalle = {"Picking": "por SKU", "Driver": "por artículo", "Shopper": "por unidad"}
            campos, filas = {}, []
            for tipo in ("Picking", "Driver", "Shopper"):
                t = actuales[tipo]
                tf_base = ft.TextField(label=f"{tipo}: base ($)", value=f"{t['base']:g}", keyboard_type=ft.KeyboardType.NUMBER, expand=True)
                tf_unidad = ft.TextField(label=f"{tipo}: {detalle[tipo]} ($)", value=f"{t['unidad']:g}", keyboard_type=ft.KeyboardType.NUMBER, expand=True)
                campos[tipo] = (tf_base, tf_unidad)
                filas.append(ft.Row([tf_base, tf_unidad], spacing=8))
            km_t = actuales.get("Kilometro", {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO})
            tf_km_ida = ft.TextField(label="Km Ida ($)", value=f"{km_t['base']:g}", keyboard_type=ft.KeyboardType.NUMBER, expand=True)
            tf_km_vuelta = ft.TextField(label="Km Vuelta ($)", value=f"{km_t['unidad']:g}", keyboard_type=ft.KeyboardType.NUMBER, expand=True)
            campos["Kilometro"] = (tf_km_ida, tf_km_vuelta)
            filas.append(ft.Row([tf_km_ida, tf_km_vuelta], spacing=8))

            def guardar_tarifas(e):
                if not es_admin or not sesion_activa():
                    return
                try:
                    nuevas = {tipo: {"base": float((b.value or "").strip().replace(",", ".")), "unidad": float((u.value or "").strip().replace(",", "."))} for tipo, (b, u) in campos.items()}
                except ValueError:
                    mostrar_alerta("Revisa que todos los montos sean números.", es_error=True)
                    return
                ok, mensaje = db.guardar_tarifas(uid, nuevas)
                if ok:
                    tarifas["estandar"] = db.obtener_tarifas()
                    if cloud.id_token:
                        cloud.subir_tarifas(tarifas["estandar"])
                    refrescar_tarifas_vigentes()
                mostrar_alerta(mensaje, es_error=not ok)

            # Bloque Retención SII ajustable por fecha (solo Admin)
            tramos = db.obtener_retenciones()
            ultimo_t = tramos[-1]
            tf_ret_desde = ft.TextField(label="Vigente desde (AAAA-MM-DD)", value="2027-01-01", expand=True)
            tf_ret_pct = ft.TextField(label="Retención SII (%)", value=formatear_porcentaje(ultimo_t["tasa"]).replace(",", "."), keyboard_type=ft.KeyboardType.NUMBER, expand=True)

            def guardar_retencion_sii(e):
                if not es_admin or not sesion_activa():
                    return
                ok, msg = db.guardar_retencion(uid, tf_ret_desde.value, tf_ret_pct.value)
                if ok:
                    nuevos_tramos = db.obtener_retenciones()
                    if cloud.id_token:
                        cloud.subir_retenciones(nuevos_tramos)
                    actualizar_vista_diaria()
                    renderizar_tarifas()
                mostrar_alerta(msg, es_error=not ok)

            bloque_ret = ft.Container(
                padding=12, border_radius=12, bgcolor=TOKENS["surface_soft"], border=ft.Border.all(1, COLOR_BORDER),
                content=ft.Column([
                    ft.Text("Retención SII por fecha (solo administrador)", size=14, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                    ft.Text("Tramos activos: " + "  |  ".join(f"{formatear_porcentaje(r['tasa'])}% desde {r['desde']}" for r in tramos), size=12, color=COLOR_MUTED),
                    ft.Row([tf_ret_desde, tf_ret_pct], spacing=8),
                    ft.Button(content="GUARDAR RETENCIÓN SII", bgcolor=COLOR_PRIMARY, color="white", height=40, on_click=guardar_retencion_sii),
                ], spacing=8),
            )

            subpanel_tarifas.controls = [
                ft.Text("Ajuste de tarifas", size=16, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                *filas,
                ft.Button(content="GUARDAR TARIFAS", bgcolor=COLOR_ACCENT, color="white", height=44, on_click=guardar_tarifas),
                ft.Divider(height=6),
                bloque_ret,
                ft.Divider(height=6),
                _bloque_lugar_trabajo(),
            ]
            page.update()

        panel_gestion.content = ft.Column([
            ft.Row([ft.Row([tab_despacho_btn, tab_usuarios_btn, tab_tarifas_btn, tab_contingencia_btn], spacing=6, wrap=True, expand=True), ft.IconButton(icon=ft.Icons.CLOSE, tooltip="Cerrar Gestión", on_click=lambda e: ir_a_menu())], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            ft.Divider(height=6),
            subpanel_despacho, subpanel_usuarios, subpanel_tarifas, subpanel_contingencia,
        ], spacing=8)

        def guardar_pedido(e):
            if not sesion_activa():
                return
            fecha_val = txt_fecha.value.strip()
            if re.search(r"[|;\t]", txt_sg.value or ""):
                procesar_texto_escaneado(txt_sg.value)
            sg_val = txt_sg.value.strip()
            skus, arts = obtener_valores_numericos()
            modalidad_actual = estado["modalidad"]
            if not fecha_val or not sg_val:
                mostrar_alerta("Ingresa la Fecha y el número de SG.", es_error=True)
                return
            if db.verificar_sg_existente(sg_val, uid):
                mostrar_alerta(f"⚠️ El SG '{sg_val}' ya existe.", es_error=True)
                senal(False)
                return
            if modalidad_actual == "Picking" and skus <= 0:
                mostrar_alerta("Para Picking ingresa al menos 1 SKU.", es_error=True)
                return
            if modalidad_actual in ("Driver", "Shopper") and arts <= 0:
                mostrar_alerta(f"Para {modalidad_actual} ingresa al menos 1 artículo.", es_error=True)
                return

            ingreso = calcular_monto(modalidad_actual, skus, arts)
            nuevo_id = db.insertar_pedido(fecha_val, sg_val, modalidad_actual, skus, arts, ingreso, uid, sincronizado=0, km_recorridos=0.0, hora=estado.get("hora_boleta", ""))
            estado["hora_boleta"] = ""
            boleta = estado.pop("boleta", None)
            if boleta and (not boleta["sg"] or sg_val.split("-")[0].strip() == boleta["sg"]):
                try:
                    db.guardar_boleta(nuevo_id, uid, boleta["datos"])
                except Exception:
                    pass
            txt_sg.value = txt_skus.value = txt_articulos.value = ""
            actualizar_vista_previa_monto()
            estado["mostrar"] = True
            actualizar_vista_diaria()
            actualizar_badge_nube()
            lanzar_sincronizacion()
            mostrar_alerta("Pedido registrado correctamente.")

        def _ocultar_subvistas_principales():
            seccion_registro.visible = seccion_consultas.visible = seccion_consulta_sg.visible = tarjeta_resumen.visible = lbl_titulo_lista.visible = False
            lista_pedidos_container.controls.clear()

        def ir_a_buscar_sg():
            if not sesion_activa():
                return
            barra_nav.selected_index = 2
            panel_gestion.visible = False
            estado["vista"] = "buscar_sg"
            _ocultar_subvistas_principales()
            seccion_consulta_sg.visible = True
            limpiar_busqueda_sg()

        def ir_a_consultas():
            if not sesion_activa():
                return
            barra_nav.selected_index = 1
            panel_gestion.visible = False
            estado["vista"], estado["rango"], estado["mostrar"] = "consultas", None, True
            _ocultar_subvistas_principales()
            seccion_consultas.visible = tarjeta_resumen.visible = True
            actualizar_vista_diaria()

        def ir_a_menu():
            if not sesion_activa():
                return
            barra_nav.selected_index = 0
            panel_gestion.visible = False
            estado["vista"], estado["rango"], estado["mostrar"] = "inicio", None, True
            _ocultar_subvistas_principales()
            seccion_registro.visible = tarjeta_resumen.visible = True
            actualizar_vista_diaria()

        def ofrecer_pdf(ruta):
            nombre = os.path.basename(ruta)
            async def compartir(e):
                try:
                    servicio = ft.Share()
                    page.services.append(servicio)
                    await servicio.share_files([ft.ShareFile.from_path(ruta)])
                except Exception:
                    mostrar_alerta("Usa «Guardar en el teléfono».", True, 4000)

            async def guardar(e):
                try:
                    with open(ruta, "rb") as archivo:
                        contenido = archivo.read()
                    selector = ft.FilePicker()
                    page.services.append(selector)
                    await selector.save_file(file_name=nombre, src_bytes=contenido)
                    mostrar_alerta("PDF guardado.", False, 3000)
                except Exception:
                    mostrar_alerta("No se pudo guardar el PDF.", True, 4000)

            if not es_movil and not page.web:
                try:
                    os.startfile(ruta)
                    return
                except (AttributeError, OSError):
                    pass

            dialogo = ft.AlertDialog(
                title=ft.Text("PDF listo"), content=ft.Text(nombre),
                actions=[
                    ft.Button(content="Ver o compartir", icon=ft.Icons.PICTURE_AS_PDF_ROUNDED, on_click=compartir, visible=not page.web),
                    ft.Button(content="Guardar en el teléfono", icon=ft.Icons.DOWNLOAD_ROUNDED, on_click=guardar),
                    ft.TextButton("Más tarde", on_click=lambda e: page.pop_dialog()),
                ],
            )
            page.show_dialog(dialogo)

        def exportar_pdf_consulta(e=None):
            if not sesion_activa():
                return
            if not estado["mostrar"] or not estado["registros"]:
                mostrar_alerta("Primero realiza una consulta con pedidos para generar el PDF.", es_error=True, ms=3000)
                return
            try:
                ruta_pdf = generar_pdf_consulta(
                    estado["registros"], usuario, estado["periodo_texto"],
                    tarifas["vigentes"], tramos_retencion=db.obtener_retenciones(),
                )
                if ruta_pdf:
                    ofrecer_pdf(str(ruta_pdf))
            except Exception as ex:
                mostrar_alerta(f"No se pudo generar el PDF: {ex}", es_error=True, ms=4000)

        def ir_a_gestion():
            if not sesion_activa():
                return
            estado["vista"] = "gestion"
            _ocultar_subvistas_principales()
            panel_gestion.visible = True
            seleccionar_subpanel_gestion("despacho")

        barra_nav = ft.NavigationBar(
            selected_index=0, bgcolor=COLOR_CARD, indicator_color=TOKENS["accent_soft"],
            on_change=lambda e: (ir_a_menu, ir_a_consultas, ir_a_buscar_sg, ir_a_gestion)[int(e.control.selected_index)](),
            destinations=[
                ft.NavigationBarDestination(icon=ft.Icon(ft.Icons.QR_CODE_SCANNER_ROUNDED, color=COLOR_MUTED), selected_icon=ft.Icon(ft.Icons.QR_CODE_SCANNER_ROUNDED, color=COLOR_ACCENT), label="Registrar"),
                ft.NavigationBarDestination(icon=ft.Icon(ft.Icons.HISTORY_ROUNDED, color=COLOR_MUTED), selected_icon=ft.Icon(ft.Icons.HISTORY_ROUNDED, color=COLOR_ACCENT), label="Historial"),
                ft.NavigationBarDestination(icon=ft.Icon(ft.Icons.SEARCH_ROUNDED, color=COLOR_MUTED), selected_icon=ft.Icon(ft.Icons.SEARCH_ROUNDED, color=COLOR_ACCENT), label="Buscar SG"),
                ft.NavigationBarDestination(icon=ft.Icon(ft.Icons.LOCAL_SHIPPING_ROUNDED, color=COLOR_MUTED), selected_icon=ft.Icon(ft.Icons.LOCAL_SHIPPING_ROUNDED, color=COLOR_ACCENT), label="Gestión"),
            ],
        )
        page.navigation_bar = barra_nav

        encabezado = ft.Row([
            ft.CircleAvatar(content=ft.Icon(ft.Icons.PERSON_ROUNDED, color="white", size=22), bgcolor=COLOR_ACCENT, radius=20),
            ft.Column([lbl_nombre_usuario, ft.Text(f"RUT {rut_usuario}", size=12, color=COLOR_MUTED)], spacing=0, expand=True),
            btn_sync,
            ft.IconButton(icon=ft.Icons.LOGOUT_ROUNDED, icon_color=COLOR_MUTED, tooltip="Cerrar sesión", on_click=lambda e: cerrar_sesion()),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER)

        tarjeta_resumen = ft.Container(
            padding=16, border_radius=20,
            gradient=ft.LinearGradient(begin=ft.Alignment(-1, -1), end=ft.Alignment(1, 1), colors=[COLOR_PRIMARY, COLOR_PRIMARY_DARK, "#0E3A8A"]),
            content=ft.ResponsiveRow([
                ft.Container(col={"xs": 12, "sm": 7}, content=ft.Row([ft.Container(width=44, height=44, border_radius=14, bgcolor=ft.Colors.with_opacity(0.14, "#FFFFFF"), alignment=ft.Alignment(0, 0), content=ft.Icon(ft.Icons.ACCOUNT_BALANCE_WALLET_ROUNDED, size=24, color=TOKENS["cyan"])), ft.Column([lbl_titulo_total, lbl_total_dia, lbl_conteo_dia], spacing=2, tight=True)], spacing=10)),
                ft.Container(col={"xs": 12, "sm": 5}, padding=ft.Padding.symmetric(horizontal=12, vertical=10), border_radius=14, bgcolor=ft.Colors.with_opacity(0.18, COLOR_ACCENT), border=ft.Border.all(1, ft.Colors.with_opacity(0.32, TOKENS["cyan"])), content=ft.Column([lbl_titulo_liquido, ft.Row([ft.Container(padding=ft.Padding.symmetric(horizontal=5, vertical=2), border_radius=5, bgcolor=ft.Colors.with_opacity(0.22, "#FFFFFF"), content=ft.Text("SII", size=11, weight=ft.FontWeight.BOLD, color="#FFFFFF")), lbl_liquido_dia], spacing=6, tight=True)], spacing=3, tight=True, horizontal_alignment=ft.CrossAxisAlignment.END)),
            ], spacing=10, run_spacing=10),
        )

        btn_guardar_pedido = ft.Button(content=ft.Row([ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, size=22, color="white"), lbl_estimado_txt], alignment=ft.MainAxisAlignment.CENTER, spacing=8), bgcolor=COLOR_ACCENT, color="white", height=54, expand=True, style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=14)), on_click=guardar_pedido)

        seccion_registro = _card_elevada(ft.Column([
            ft.Row([btn_subir_boleta, btn_escanear], spacing=10),
            ft.Row([txt_sg], spacing=0),
            ft.Row([txt_fecha, boton_calendario(txt_fecha)], spacing=6),
            ft.Column([ft.Text("Modalidad", size=12, weight=ft.FontWeight.BOLD, color=COLOR_MUTED), selector_modalidad], spacing=6),
            ft.ResponsiveRow([ft.Container(content=_contador("SKUs", txt_skus), col={"xs": 12, "sm": 6}), ft.Container(content=_contador("Artículos", txt_articulos), col={"xs": 12, "sm": 6})], spacing=10, run_spacing=10),
            ft.Row([btn_guardar_pedido], spacing=0),
        ], spacing=12), padding=16, radius=20)
        seccion_registro.visible = True

        seccion_consulta_sg = _card_elevada(ft.Column([ft.Text("Consultar SG", size=18, weight=ft.FontWeight.BOLD, color=COLOR_TEXT), txt_buscar_sg, resultado_sg_container], spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH), padding=16, radius=20)
        seccion_consulta_sg.visible = False

        seccion_consultas = _card_elevada(ft.Column([
            ft.Row([ft.Text("Consultar histórico", size=18, weight=ft.FontWeight.BOLD, color=COLOR_TEXT, expand=True), ft.Button(content="⬅️ Menú", bgcolor=COLOR_PRIMARY, color="white", height=38, on_click=lambda e: ir_a_menu())], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            ft.Row([txt_desde, boton_calendario(txt_desde)], spacing=6),
            ft.Row([txt_hasta, boton_calendario(txt_hasta)], spacing=6),
            ft.Row([
                boton_rango("🔍 CONSULTAR RANGO", COLOR_PRIMARY, consultar_rango),
                boton_rango("Esta semana", "#475569", lambda e: rango_rapido("semana")),
                boton_rango("Este mes", "#475569", lambda e: rango_rapido("mes")),
                boton_rango("Mes anterior", "#475569", lambda e: rango_rapido("anterior")),
                boton_rango("📋 VER DÍA", COLOR_ACCENT, ver_pedidos_del_dia),
                boton_rango("📄 PDF", COLOR_ACCENT, exportar_pdf_consulta),
                boton_rango("🧹 LIMPIAR", TOKENS["danger"], borrar_consulta),
            ], wrap=True, spacing=8),
        ], spacing=12), padding=16, radius=20)
        seccion_consultas.visible = False

        shell_app = ft.Container(
            width=min(560, max(280, _ancho_disponible() - 24)),
            content=ft.Column([encabezado, panel_gestion, tarjeta_resumen, seccion_registro, seccion_consulta_sg, seccion_consultas, ft.Divider(height=6, color="transparent"), lbl_titulo_lista, lista_pedidos_container, ft.Container(height=28)], spacing=12),
        )

        def _recalcular_app(w, angosto):
            ancho_shell = max(260, w - 24) if angosto else min(560, max(280, w - 40))
            shell_app.width = ancho_shell
            w_desp = max(220, ancho_shell - 32)
            for c in (dd_sg_despacho, txt_sg_despacho_manual, txt_direccion_despacho, btn_trazar_ruta):
                c.width = w_desp
            lbl_total_dia.size = 22 if angosto else 28
            lbl_liquido_dia.size = 16 if angosto else 20

        ajustes_responsivos["callback"] = _recalcular_app
        cuerpo_scroll.controls.append(shell_app)
        actualizar_vista_diaria()
        actualizar_badge_nube()
        lanzar_sincronizacion(descargar=True)
        if es_admin:
            renderizar_usuarios()
        ajustar_ancho()

    sesion_guardada = db.obtener_sesion_local()
    if sesion_guardada and sesion_guardada.get("rut") and sesion_guardada.get("clave"):
        rut_s = normalizar_rut(sesion_guardada["rut"])
        clave_s = str(sesion_guardada["clave"]).strip()
        res_s, dato_s = db.autenticar(rut_s, clave_s)
        if res_s == "ok":
            iniciar_app(dato_s, clave_s)
        else:
            db.borrar_sesion_local()
            mostrar_login()
    else:
        mostrar_login()


if __name__ == "__main__":
    ft.run(main)
