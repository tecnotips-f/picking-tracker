import flet as ft
from datetime import datetime, timedelta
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
    import cv2          # Solo en PC/laptop (webcam). El APK no lo incluye.
except ImportError:
    cv2 = None
try:
    import numpy as np
except ImportError:
    np = None
try:
    from PIL import Image     # Decodifica fotogramas JPEG de la cámara en el móvil
except ImportError:
    Image = None
try:
    import zxingcpp     # Opcional en PC/laptop
except ImportError:
    zxingcpp = None
try:
    from code128 import decodificar_code128     # Decodificador propio (sirve en el APK)
except ImportError:
    decodificar_code128 = None

from calculator import calcular_ingreso, calcular_liquido, TASA_RETENCION_SII, TARIFA_KM_IDA_DEFECTO, TARIFA_KM_VUELTA_DEFECTO
from database import DatabaseManager
from firebase_sync import FirebaseCloudSync
from pdf_report import generar_pdf_consulta
from seguridad import normalizar_rut, validar_rut, validar_id_boosmap

try:
    from parser_boleta import analizar_imagen_boleta
except ImportError:
    analizar_imagen_boleta = None

try:
    import flet_camera as fc                      # Cámara del móvil
    import flet_permission_handler as fph         # Permiso de cámara en Android
except ImportError:
    fc = None
    fph = None

try:
    import flet_geolocator as ftg                 # GPS real del teléfono (despacho)
except ImportError:
    ftg = None

TIPOS_TARIFA_PERSONAL = ("Driver", "Shopper")     # lo que cada usuario puede ajustar

if platform.system() == "Windows":
    import winsound


# =====================================================================
#  SISTEMA DE DISEÑO ("Tecnotips Slate & Indigo")
# =====================================================================
COLOR_BG = "#f1f5f9"            # Slate suave de fondo general
COLOR_SURFACE = "#ffffff"       # Superficie de tarjetas
COLOR_BORDER = "#e2e8f0"        # Borde sutil de tarjetas
COLOR_PRIMARY = "#1a237e"       # Indigo corporativo
COLOR_PRIMARY_SOFT = "#eef2ff"  # Fondo suave para estado activo
COLOR_ACCENT = "#1d4ed8"        # Azul acción
COLOR_TEAL = "#0f766e"          # Verde azulado escáner/consultas
COLOR_PURPLE = "#7e22ce"        # Púrpura gestión
COLOR_SUCCESS = "#16a34a"       # Verde líquido / sincronizado
COLOR_SUCCESS_SOFT = "#dcfce7"
COLOR_WARN = "#d97706"          # Ámbar pendientes
COLOR_DANGER = "#dc2626"        # Rojo alertas / error
COLOR_TEXT = "#0f172a"          # Texto principal
COLOR_MUTED = "#475569"         # Texto secundario
COLOR_SUBTLE = "#64748b"        # Etiquetas suaves


def _decodificar_frame(frame):
    """Lee un código de barras de un fotograma en PC/laptop. Devuelve el texto exacto o None."""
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
    """Tarifas estándar con las personales (Driver / Shopper) encima."""
    vigentes = {t: dict(v) for t, v in estandar.items()}
    for tipo in TIPOS_TARIFA_PERSONAL:
        if tipo in (personales or {}):
            vigentes[tipo] = dict(personales[tipo])
    return vigentes


def _card_surface(content, padding=16, expand=False, bgcolor=COLOR_SURFACE, border_color=COLOR_BORDER, radius=14):
    """Superficie estándar de tarjeta con borde sutil y sombra ligera."""
    return ft.Container(
        content=content,
        padding=padding,
        border_radius=radius,
        bgcolor=bgcolor,
        border=ft.Border.all(1, border_color),
        expand=expand,
        shadow=ft.BoxShadow(
            spread_radius=0,
            blur_radius=12,
            color=ft.Colors.with_opacity(0.06, "#0f172a"),
            offset=ft.Offset(0, 3),
        ),
    )


def _chip_modalidad(tipo):
    """Etiqueta tipo pill para identificar PICKING / DRIVER / SHOPPER."""
    t = str(tipo or "Picking").strip().upper()
    if t == "DRIVER":
        bg, fg = "#dbeafe", "#1e40af"
    elif t == "SHOPPER":
        bg, fg = "#f3e8ff", "#6b21a8"
    else:
        bg, fg = "#e0e7ff", "#1a237e"
    return ft.Container(
        content=ft.Text(t, size=10, weight=ft.FontWeight.BOLD, color=fg),
        bgcolor=bg,
        padding=ft.Padding.symmetric(horizontal=8, vertical=3),
        border_radius=10,
    )


def main(page: ft.Page):
    page.title = "Control de Picking"
    page.theme_mode = ft.ThemeMode.LIGHT
    page.padding = 0
    page.scroll = None
    page.bgcolor = COLOR_BG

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

    # Contenedor raíz responsivo con SafeArea (evita cortes con barra de estado arriba y barra de gestos abajo)
    cuerpo_scroll = ft.Column(
        spacing=12,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )
    contenedor_safe = ft.SafeArea(
        content=ft.Container(
            content=cuerpo_scroll,
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            expand=True,
        ),
        expand=True,
    )
    page.add(contenedor_safe)

    def _ancho_disponible():
        w = page.width or (360 if es_movil else 1120)
        return max(280, float(w))

    def _es_pantalla_angosta():
        return es_movil or _ancho_disponible() < 780

    def senal(ok=True):
        """Aviso al usuario: pitido en Windows y pulso háptico doble en el móvil."""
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
        """Muestra notificaciones visuales temporizadas."""
        snack = ft.SnackBar(
            content=ft.Text(mensaje, color="white", weight=ft.FontWeight.BOLD),
            bgcolor=COLOR_DANGER if es_error else COLOR_SUCCESS,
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
        margen_h = 10 if angosto else max(20.0, min(48.0, ancho * 0.04))
        margen_v = 8 if angosto else 16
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

    # =====================================================================
    #  PANTALLA DE ACCESO
    # =====================================================================
    def mostrar_login(aviso=None):
        cuerpo_scroll.controls.clear()
        page.overlay.clear()
        if hasattr(page, "services"):
            page.services[:] = [s for s in page.services if not isinstance(s, ft.FilePicker)]
        ajustes_responsivos["callback"] = None

        ancho_ini = _ancho_disponible()
        ancho_tarjeta = min(420, max(280, ancho_ini - 24))
        ancho_campo = max(230, ancho_tarjeta - 48)

        txt_rut = ft.TextField(
            label="RUT (sin puntos ni guion)",
            label_style=ft.TextStyle(color=COLOR_PRIMARY, weight=ft.FontWeight.W_600),
            hint_text="Ej: 123456785 o 12345678K",
            prefix_icon=ft.Icons.BADGE_OUTLINED,
            color=COLOR_TEXT,
            width=ancho_campo,
            autofocus=not es_movil,
            border_color="#cbd5e1",
            focused_border_color=COLOR_PRIMARY,
            border_radius=10,
        )
        txt_clave = ft.TextField(
            label="Clave (ID Boosmap)",
            label_style=ft.TextStyle(color=COLOR_PRIMARY, weight=ft.FontWeight.W_600),
            prefix_icon=ft.Icons.KEY_OUTLINED,
            password=True,
            can_reveal_password=True,
            color=COLOR_TEXT,
            width=ancho_campo,
            border_color="#cbd5e1",
            focused_border_color=COLOR_PRIMARY,
            border_radius=10,
        )

        reg_rut = ft.TextField(
            label="RUT (sin puntos ni guion)",
            label_style=ft.TextStyle(color=COLOR_PRIMARY, weight=ft.FontWeight.W_600),
            hint_text="Ej: 123456785 o 12345678K",
            prefix_icon=ft.Icons.BADGE_OUTLINED,
            color=COLOR_TEXT,
            width=ancho_campo,
            border_color="#cbd5e1",
            border_radius=10,
        )
        reg_nombre = ft.TextField(
            label="Nombre completo",
            label_style=ft.TextStyle(color=COLOR_PRIMARY, weight=ft.FontWeight.W_600),
            prefix_icon=ft.Icons.PERSON_OUTLINE,
            color=COLOR_TEXT,
            width=ancho_campo,
            border_color="#cbd5e1",
            border_radius=10,
        )
        reg_correo = ft.TextField(
            label="Correo (opcional)",
            label_style=ft.TextStyle(color=COLOR_PRIMARY, weight=ft.FontWeight.W_600),
            prefix_icon=ft.Icons.EMAIL_OUTLINED,
            color=COLOR_TEXT,
            keyboard_type=ft.KeyboardType.EMAIL,
            width=ancho_campo,
            border_color="#cbd5e1",
            border_radius=10,
        )
        reg_id = ft.TextField(
            label="ID Boosmap (6 dígitos)",
            label_style=ft.TextStyle(color=COLOR_PRIMARY, weight=ft.FontWeight.W_600),
            prefix_icon=ft.Icons.LOCK_OUTLINE,
            color=COLOR_TEXT,
            password=True,
            can_reveal_password=True,
            keyboard_type=ft.KeyboardType.NUMBER,
            width=ancho_campo,
            border_color="#cbd5e1",
            border_radius=10,
        )
        reg_id2 = ft.TextField(
            label="Repite tu ID Boosmap",
            label_style=ft.TextStyle(color=COLOR_PRIMARY, weight=ft.FontWeight.W_600),
            prefix_icon=ft.Icons.LOCK_OUTLINE,
            color=COLOR_TEXT,
            password=True,
            can_reveal_password=True,
            keyboard_type=ft.KeyboardType.NUMBER,
            width=ancho_campo,
            border_color="#cbd5e1",
            border_radius=10,
        )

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
                            rut_ingresado,
                            perfil["nombre"],
                            perfil["correo"],
                            clave_plana=clave_ingresada,
                            rol=perfil["rol"],
                            activo=perfil["activo"],
                        )
                        if perfil["activo"] and usuario_local:
                            db.guardar_sesion_local(rut_ingresado, clave_ingresada)
                            iniciar_app(usuario_local, clave_ingresada)
                            return
                        else:
                            mostrar_alerta("Tu cuenta está pendiente de activación por el administrador.", True, 4500)
                            return

            if resultado == "ok":
                db.guardar_sesion_local(rut_ingresado, clave_ingresada)
                iniciar_app(dato, clave_ingresada)
            elif resultado == "bloqueado":
                mostrar_alerta(f"Demasiados intentos. Intenta de nuevo en {dato} min.", True, 4000)
            elif resultado == "inactivo":
                mostrar_alerta("Tu cuenta está pendiente de activación o fue desactivada. Contacta al administrador.", True, 4500)
            else:
                mostrar_alerta("RUT o clave incorrectos.", True, 3000)

        txt_clave.on_submit = entrar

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
            if correo and ("@" not in correo or "." not in correo.split("@")[-1]):
                mostrar_alerta("El correo no parece válido (puedes dejarlo vacío).", True, 3000)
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
                    subido_nube = cloud.guardar_perfil_usuario(rut, nombre, correo, rol="usuario", activo=False)
                    cloud.id_token = None

            if subido_nube:
                mostrar_alerta("Solicitud enviada a la nube. El administrador ya puede verla y activarla.", False, 5000)
                for campo in (reg_rut, reg_nombre, reg_correo, reg_id, reg_id2):
                    campo.value = ""
                txt_rut.value = rut
                ir_a(registro=False)
            elif ok:
                mostrar_alerta("Guardado solo en este teléfono (sin conexión a la nube). Revisa tu internet e inténtalo de nuevo.", True, 5000)
            else:
                mostrar_alerta(mensaje, True, 5000)

        def ir_a(registro):
            form_login.visible = not registro
            form_registro.visible = registro
            page.update()

        btn_entrar = ft.FilledButton(
            content=ft.Text("INICIAR SESIÓN", weight=ft.FontWeight.BOLD),
            icon=ft.Icons.LOGIN_ROUNDED,
            style=ft.ButtonStyle(
                bgcolor=COLOR_PRIMARY,
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            height=48,
            width=ancho_campo,
            on_click=entrar,
        )
        btn_ir_reg = ft.OutlinedButton(
            content=ft.Text("Solicitar cuenta nueva"),
            icon=ft.Icons.PERSON_ADD_ALT_1_ROUNDED,
            style=ft.ButtonStyle(
                color=COLOR_PRIMARY,
                side=ft.BorderSide(1, "#cbd5e1"),
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            height=42,
            width=ancho_campo,
            on_click=lambda e: ir_a(registro=True),
        )
        btn_enviar_reg = ft.FilledButton(
            content=ft.Text("ENVIAR SOLICITUD", weight=ft.FontWeight.BOLD),
            icon=ft.Icons.SEND_ROUNDED,
            style=ft.ButtonStyle(
                bgcolor=COLOR_TEAL,
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            height=48,
            width=ancho_campo,
            on_click=registrar,
        )
        btn_volver_login = ft.OutlinedButton(
            content=ft.Text("Ya tengo cuenta"),
            icon=ft.Icons.ARROW_BACK_ROUNDED,
            style=ft.ButtonStyle(
                color=COLOR_PRIMARY,
                side=ft.BorderSide(1, "#cbd5e1"),
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            height=42,
            width=ancho_campo,
            on_click=lambda e: ir_a(registro=False),
        )
        txt_aviso_reg = ft.Text(
            "El administrador debe activar tu cuenta antes de que puedas ingresar.",
            size=12, color=COLOR_MUTED, width=ancho_campo, text_align=ft.TextAlign.CENTER,
        )

        form_login = ft.Column(
            [
                txt_rut,
                txt_clave,
                ft.Container(height=4),
                btn_entrar,
                btn_ir_reg,
            ],
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=12,
        )

        form_registro = ft.Column(
            [
                ft.Text("Solicitar cuenta", size=18, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                reg_rut, reg_nombre, reg_correo, reg_id, reg_id2,
                txt_aviso_reg,
                ft.Container(height=4),
                btn_enviar_reg,
                btn_volver_login,
            ],
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=10,
        )

        logo_login = ft.Container(
            width=60,
            height=60,
            border_radius=16,
            bgcolor=COLOR_PRIMARY,
            alignment=ft.Alignment(0, 0),
            content=ft.Icon(ft.Icons.INVENTORY_2_ROUNDED, size=32, color="white"),
        )

        tarjeta_login = _card_surface(
            ft.Column(
                [
                    logo_login,
                    ft.Text("Control de Picking", size=24, weight=ft.FontWeight.BOLD, color=COLOR_TEXT),
                    ft.Text("Ingresa con tu RUT y tu ID Boosmap.", size=13, color=COLOR_MUTED),
                    ft.Divider(height=10, color="transparent"),
                    form_login,
                    form_registro,
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=8,
                tight=True,
            ),
            padding=24,
            radius=18,
        )
        tarjeta_login.width = ancho_tarjeta

        def _recalcular_login(w, angosto):
            w_tarj = min(420, max(270, w - 24))
            w_cmp = max(220, w_tarj - 48)
            tarjeta_login.width = w_tarj
            tarjeta_login.padding = 18 if angosto else 26
            for ctrl in (txt_rut, txt_clave, reg_rut, reg_nombre, reg_correo, reg_id, reg_id2,
                         btn_entrar, btn_ir_reg, btn_enviar_reg, btn_volver_login, txt_aviso_reg):
                ctrl.width = w_cmp

        ajustes_responsivos["callback"] = _recalcular_login

        page.bgcolor = COLOR_BG
        cuerpo_scroll.controls.append(
            ft.Container(
                content=tarjeta_login,
                alignment=ft.Alignment(0, 0),
                padding=ft.Padding.symmetric(vertical=24),
            )
        )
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
            "ruta_actual_km": 0.0,
            "hora_boleta": "",
            "ruta_url_maps": "",
            "ruta_sg_sel": "",
        }
        tarifas = {"vigentes": db.obtener_tarifas(uid), "estandar": db.obtener_tarifas()}

        lbl_nombre_usuario = ft.Text(
            f"{usuario['nombre']}" + (" (Admin)" if es_admin else ""),
            size=12,
            weight=ft.FontWeight.W_500,
            color=COLOR_MUTED,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )

        # ---- Indicador minimalista de nube (Rojo / Naranja / Verde) ----
        icono_nube = ft.Icon(ft.Icons.CLOUD_DONE_ROUNDED, color=COLOR_SUCCESS, size=17)
        txt_nube_label = ft.Text("Nube", color=COLOR_SUCCESS, size=12, weight=ft.FontWeight.W_600)
        txt_pend_badge = ft.Text("", color="white", size=10, weight=ft.FontWeight.BOLD, visible=False)
        badge_num_nube = ft.Container(
            content=txt_pend_badge,
            bgcolor=COLOR_WARN,
            padding=ft.Padding.symmetric(horizontal=5, vertical=1),
            border_radius=8,
            visible=False,
        )
        btn_sync = ft.Container(
            content=ft.Row([icono_nube, txt_nube_label, badge_num_nube], spacing=5, tight=True,
                           vertical_alignment=ft.CrossAxisAlignment.CENTER),
            bgcolor=COLOR_SUCCESS_SOFT,
            border=ft.Border.all(1, "#bbf7d0"),
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            border_radius=20,
            ink=True,
            tooltip="Estado de sincronización (toca para sincronizar)",
            on_click=lambda e: lanzar_sincronizacion(descargar=True, avisar=True),
        )

        def actualizar_badge_nube(conectado=None):
            pendientes = len(db.obtener_pendientes_sync(uid))
            angosto = _es_pantalla_angosta()
            if not cloud.configurado or conectado is False:
                btn_sync.bgcolor = "#fee2e2"
                btn_sync.border = ft.Border.all(1, "#fecaca")
                icono_nube.name = ft.Icons.CLOUD_OFF_ROUNDED
                icono_nube.color = COLOR_DANGER
                txt_nube_label.value = "Sin red" if angosto else "Sin conexión"
                txt_nube_label.color = COLOR_DANGER
                badge_num_nube.visible = pendientes > 0
                badge_num_nube.bgcolor = COLOR_DANGER
                txt_pend_badge.visible = pendientes > 0
                txt_pend_badge.value = str(pendientes) if pendientes > 0 else ""
                btn_sync.tooltip = "No conectado"
            elif pendientes > 0:
                btn_sync.bgcolor = "#fef3c7"
                btn_sync.border = ft.Border.all(1, "#fde68a")
                icono_nube.name = ft.Icons.CLOUD_UPLOAD_ROUNDED
                icono_nube.color = COLOR_WARN
                txt_nube_label.value = "Pend." if angosto else "Pendientes"
                txt_nube_label.color = COLOR_WARN
                badge_num_nube.visible = True
                badge_num_nube.bgcolor = COLOR_WARN
                txt_pend_badge.visible = True
                txt_pend_badge.value = str(pendientes)
                btn_sync.tooltip = f"{pendientes} por sincronizar"
            else:
                btn_sync.bgcolor = COLOR_SUCCESS_SOFT
                btn_sync.border = ft.Border.all(1, "#bbf7d0")
                icono_nube.name = ft.Icons.CLOUD_DONE_ROUNDED
                icono_nube.color = COLOR_SUCCESS
                txt_nube_label.value = "Nube" if angosto else "Nube Sincronizada"
                txt_nube_label.color = COLOR_SUCCESS
                badge_num_nube.visible = False
                txt_pend_badge.visible = False
                txt_pend_badge.value = ""
                btn_sync.tooltip = "Sincronizado"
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

            usuario["nombre"] = nombre_rem
            usuario["correo"] = correo_rem
            usuario["rol"] = rol_rem
            usuario["activo"] = activo_rem

            if cambio_local:
                db.sincronizar_usuario_nube(
                    rut_usuario,
                    nombre_rem,
                    correo_rem,
                    clave_plana=clave_sesion or None,
                    rol=rol_rem,
                    activo=activo_rem,
                )
                lbl_nombre_usuario.value = f"{usuario['nombre']}" + (" (Admin)" if rol_rem == "admin" else "")
                try:
                    page.update()
                except Exception:
                    pass

        def refrescar_tarifas_vigentes():
            tarifas["vigentes"] = _combinar_tarifas(tarifas["estandar"], db.obtener_tarifas_usuario(uid))
            actualizar_vista_previa_monto()

        def _sincronizar_tarifas_personales():
            """Sube las tarifas personales pendientes o, si no hay cambios locales, descarga las de la nube."""
            if es_admin:
                return
            try:
                if db.tarifas_usuario_pendiente(uid):
                    propias = db.obtener_tarifas_usuario(uid)
                    if propias:
                        ok = cloud.subir_tarifas_usuario(rut_usuario, propias)
                    else:
                        ok = cloud.eliminar_tarifas_usuario(rut_usuario)
                    if ok:
                        db.marcar_tarifas_usuario_sincronizadas(uid)
                else:
                    remotas = cloud.descargar_tarifas_usuario(rut_usuario)
                    if remotas is not None:
                        db.reemplazar_tarifas_usuario(uid, remotas)
            except Exception as ex:
                print(f"[TARIFAS PERSONALES SYNC ERROR] {ex}")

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

                cloud.guardar_perfil_usuario(
                    rut_usuario, usuario["nombre"], usuario.get("correo"), usuario["rol"], usuario["activo"]
                )

                tarifas_nube = cloud.descargar_tarifas()
                if tarifas_nube:
                    tarifas["estandar"] = tarifas_nube
                _sincronizar_tarifas_personales()
                refrescar_tarifas_vigentes()

                if es_admin:
                    remotos_u = cloud.listar_todos_usuarios()
                    for u_rem in remotos_u:
                        if u_rem["rut"] == rut_usuario:
                            _aplicar_perfil_remoto_si_existe(u_rem)
                        else:
                            db.sincronizar_usuario_nube(
                                u_rem["rut"], u_rem["nombre"], u_rem["correo"],
                                rol=u_rem["rol"], activo=u_rem["activo"]
                            )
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
            threading.Thread(
                target=_tarea_sincronizar,
                args=(descargar, avisar, eliminar_sg),
                daemon=True,
            ).start()

        def calcular_monto(tipo, skus, arts, km_recorridos=0.0):
            km_cfg = tarifas["vigentes"].get(
                "Kilometro", {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO}
            )
            return calcular_ingreso(
                tipo,
                skus,
                arts,
                tarifas=tarifas["vigentes"],
                km_recorridos=km_recorridos,
                tarifa_km_ida=float(km_cfg.get("base", TARIFA_KM_IDA_DEFECTO)),
                tarifa_km_vuelta=float(km_cfg.get("unidad", TARIFA_KM_VUELTA_DEFECTO)),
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

        # ---- Campos principales del formulario ----
        txt_fecha = ft.TextField(
            label="Fecha (AAAA-MM-DD)",
            value=fecha_actual,
            expand=True,
            border_color="#cbd5e1",
            focused_border_color=COLOR_PRIMARY,
            border_radius=10,
            dense=True,
            on_change=lambda e: volver_a_dia(),
        )

        txt_sg = ft.TextField(
            label="Número de SG",
            hint_text="Escanee o ingrese el SG...",
            prefix_icon=ft.Icons.QR_CODE_2_ROUNDED,
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
            border_color="#cbd5e1",
            focused_border_color=COLOR_PRIMARY,
            border_radius=10,
            dense=True,
            on_submit=lambda e: procesar_texto_escaneado(txt_sg.value),
        )

        # ---- Selector visual de modalidad (Picking / Driver / Shopper) ----
        rg_tipo = ft.RadioGroup(value="Picking", content=ft.Container())  # se usa como fuente de valor
        _iconos_modalidad = {
            "Picking": ft.Icons.INVENTORY_2_OUTLINED,
            "Driver": ft.Icons.LOCAL_SHIPPING_OUTLINED,
            "Shopper": ft.Icons.SHOPPING_BAG_OUTLINED,
        }
        _tarjetas_modalidad = {}

        def _seleccionar_modalidad(valor):
            rg_tipo.value = valor
            for mod, cont in _tarjetas_modalidad.items():
                activo = mod == valor
                cont.bgcolor = COLOR_PRIMARY_SOFT if activo else COLOR_SURFACE
                cont.border = ft.Border.all(1.8 if activo else 1.0, COLOR_PRIMARY if activo else "#cbd5e1")
                fila = cont.content
                icono_chk = fila.controls[0]
                icono_mod = fila.controls[1]
                txt_mod = fila.controls[2]
                icono_chk.name = ft.Icons.CHECK_CIRCLE_ROUNDED if activo else ft.Icons.RADIO_BUTTON_UNCHECKED_ROUNDED
                icono_chk.color = COLOR_PRIMARY if activo else "#94a3b8"
                icono_mod.color = COLOR_PRIMARY if activo else COLOR_MUTED
                txt_mod.color = COLOR_PRIMARY if activo else COLOR_TEXT
                txt_mod.weight = ft.FontWeight.BOLD if activo else ft.FontWeight.W_500
            actualizar_vista_previa_monto()

        for _mod in ("Picking", "Driver", "Shopper"):
            _activo_ini = _mod == "Picking"
            _tarjetas_modalidad[_mod] = ft.Container(
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.CHECK_CIRCLE_ROUNDED if _activo_ini else ft.Icons.RADIO_BUTTON_UNCHECKED_ROUNDED,
                            size=17,
                            color=COLOR_PRIMARY if _activo_ini else "#94a3b8",
                        ),
                        ft.Icon(
                            _iconos_modalidad[_mod],
                            size=17,
                            color=COLOR_PRIMARY if _activo_ini else COLOR_MUTED,
                        ),
                        ft.Text(
                            _mod,
                            size=13,
                            weight=ft.FontWeight.BOLD if _activo_ini else ft.FontWeight.W_500,
                            color=COLOR_PRIMARY if _activo_ini else COLOR_TEXT,
                        ),
                    ],
                    spacing=5,
                    alignment=ft.MainAxisAlignment.CENTER,
                    tight=True,
                ),
                bgcolor=COLOR_PRIMARY_SOFT if _activo_ini else COLOR_SURFACE,
                border=ft.Border.all(1.8 if _activo_ini else 1.0, COLOR_PRIMARY if _activo_ini else "#cbd5e1"),
                border_radius=10,
                padding=ft.Padding.symmetric(horizontal=8, vertical=10),
                expand=True,
                ink=True,
                on_click=lambda e, m=_mod: _seleccionar_modalidad(m),
            )

        selector_modalidad = ft.Row(
            [_tarjetas_modalidad["Picking"], _tarjetas_modalidad["Driver"], _tarjetas_modalidad["Shopper"]],
            spacing=8,
        )

        txt_skus = ft.TextField(
            label="Cant. SKUs",
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
            border_color="#cbd5e1",
            focused_border_color=COLOR_PRIMARY,
            border_radius=10,
            dense=True,
            on_change=lambda e: actualizar_vista_previa_monto(),
        )

        txt_articulos = ft.TextField(
            label="Cant. Artículos",
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
            border_color="#cbd5e1",
            focused_border_color=COLOR_PRIMARY,
            border_radius=10,
            dense=True,
            on_change=lambda e: actualizar_vista_previa_monto(),
        )

        txt_desde = ft.TextField(
            label="Desde (AAAA-MM-DD)", value=primer_dia_mes, expand=True,
            border_color="#cbd5e1", focused_border_color=COLOR_PRIMARY, border_radius=10, dense=True,
        )
        txt_hasta = ft.TextField(
            label="Hasta (AAAA-MM-DD)", value=fecha_actual, expand=True,
            border_color="#cbd5e1", focused_border_color=COLOR_PRIMARY, border_radius=10, dense=True,
        )

        lbl_estimado = ft.Text("Ingreso estimado del pedido: $ 0", size=14, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT)

        pct_retencion = f"{float(TASA_RETENCION_SII) * 100:.2f}".rstrip("0").rstrip(".").replace(".", ",")

        # Etiquetas de KPIs (compartidas entre escritorio 3-cards y móvil 2+1)
        lbl_titulo_total = ft.Text("INGRESO BRUTO DEL DÍA", size=11, weight=ft.FontWeight.BOLD, color="#c7d2fe")
        lbl_total_dia = ft.Text("$ 0", size=26, weight=ft.FontWeight.BOLD, color="white")
        lbl_conteo_dia = ft.Text("0 pedido(s) registrado(s)", size=12, color="#e0e7ff")

        lbl_titulo_liquido = ft.Text(f"LÍQUIDO ESTIMADO (-{pct_retencion}%)", size=11, weight=ft.FontWeight.BOLD, color="#c7d2fe")
        lbl_liquido_dia = ft.Text("$ 0", size=26, weight=ft.FontWeight.BOLD, color="#86efac")
        lbl_sub_liquido = ft.Text("Retención SII aplicada", size=12, color="#e0e7ff")

        lbl_titulo_rendimiento = ft.Text(f"RENDIMIENTO DÍA ({fecha_actual})", size=11, weight=ft.FontWeight.BOLD, color="#c7d2fe")
        lbl_rendimiento_val = ft.Text("0 Pedidos Completados", size=20, weight=ft.FontWeight.BOLD, color="white")
        lbl_rendimiento_sub = ft.Text("Tasa de Picking: 0%", size=12, color="#e0e7ff")

        lbl_titulo_lista = ft.Text("Pedidos Tratados el Día", size=16, weight=ft.FontWeight.BOLD, color=COLOR_TEXT)
        lbl_resumen_tabla = ft.Text("Total: 0 pedidos  |  $ 0", size=13, weight=ft.FontWeight.BOLD, color=COLOR_TEXT)
        lista_pedidos_container = ft.Column(spacing=10)

        def _limpiar_campos_pedido():
            txt_sg.value = ""
            txt_skus.value = ""
            txt_articulos.value = ""
            actualizar_vista_previa_monto()

        def procesar_texto_escaneado(texto_crudo):
            """Procesa 'SG|SKUs|Cantidad' o SG individual y rellena los campos."""
            datos = (texto_crudo or "").strip()
            partes = [p.strip() for p in re.split(r"[|;\t]", datos)]
            sg_encontrado = partes[0]

            skus_detectados = 0
            arts_detectados = 0
            if len(partes) == 3 and partes[1].isdigit() and partes[2].isdigit():
                skus_detectados = int(partes[1])
                arts_detectados = int(partes[2])

            if not sg_encontrado:
                senal(False)
                _limpiar_campos_pedido()
                mostrar_alerta("No se pudo leer un código válido.", es_error=True, ms=3000)
                return

            if db.verificar_sg_existente(sg_encontrado, uid):
                mostrar_alerta(f"El SG '{sg_encontrado}' ya existe en la base de datos.", es_error=True, ms=3500)
                senal(False)
                _limpiar_campos_pedido()
                return

            senal(True)

            txt_sg.value = sg_encontrado
            txt_skus.value = str(skus_detectados)
            txt_articulos.value = str(arts_detectados)

            actualizar_vista_previa_monto()
            mostrar_alerta(f"¡Leído! SG {sg_encontrado} | SKUs {txt_skus.value} | Cant. {txt_articulos.value}")
            try:
                txt_sg.focus()
            except Exception:
                pass

        # =================================================================
        #  MOTOR DE ESCÁNER ÓPTICO ADAPTATIVO
        # =================================================================
        TIEMPO_MAX_ESCANEO = 15

        camara_activa = threading.Event()
        hilo_cam = {"t": None}

        def _estado_boton(activo):
            btn_escanear.content = ft.Text(
                "DETENER CÁMARA" if activo else "ESCANEAR CÓDIGO",
                weight=ft.FontWeight.BOLD,
                size=12,
            )
            btn_escanear.icon = ft.Icons.STOP_CIRCLE_OUTLINED if activo else ft.Icons.CAMERA_ALT_OUTLINED
            btn_escanear.style = ft.ButtonStyle(
                bgcolor=COLOR_DANGER if activo else COLOR_TEAL,
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            )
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

        cam_estado = {
            "cam": None,
            "activa": False,
            "procesando": False,
            "token": 0,
            "ultimo_codigo": None,
            "ultimo_ts": None,
            "linterna": False,
        }
        visor_camara_stack = ft.Stack(expand=True)
        overlay_camara = ft.Container(
            visible=False,
            expand=True,
            bgcolor="black",
            left=0,
            top=0,
            right=0,
            bottom=0,
            content=visor_camara_stack,
        )

        _detector_qr = cv2.QRCodeDetector() if cv2 is not None else None

        def _normalizar_superficie_fila(fila):
            n = len(fila)
            p5 = float(np.percentile(fila, 5))
            p92 = float(np.percentile(fila, 92))
            if p92 - p5 < 34.0:
                return None

            f_clip = np.clip(fila, p5, p92)
            win = max(29, (n // 7) | 1)
            pad = win // 2
            f_pad = np.pad(f_clip, pad, mode="edge")
            windows = np.lib.stride_tricks.as_strided(
                f_pad, shape=(n, win), strides=(f_pad.strides[0], f_pad.strides[0])
            )
            lo = np.min(windows, axis=1)
            hi = np.max(windows, axis=1)
            rango = hi - lo
            if float(np.percentile(rango, 75)) < 28.0:
                return None

            norm = np.where(rango > 22.0, (f_clip - lo) / np.maximum(rango, 1.0), 1.0)
            return norm.astype(np.float32)

        def _decodificar_qr_puro(gris):
            if np is None or gris is None or gris.ndim != 2:
                return None

            def _intentar_qr(img_g):
                h, w = img_g.shape
                if min(h, w) < 60:
                    return None

                bajo, alto = np.percentile(img_g, 8), np.percentile(img_g, 90)
                if alto - bajo < 40:
                    return None
                img_clip = np.clip(img_g, bajo, alto)
                umbral = (bajo + alto) * 0.5
                bin_img = img_clip < umbral

                def _buscar_patrones_fila(fila_bool):
                    cambios = np.flatnonzero(fila_bool[1:] != fila_bool[:-1]) + 1
                    bordes = np.concatenate(([0], cambios, [len(fila_bool)]))
                    longs = np.diff(bordes)
                    inicios = bordes[:-1]
                    es_negro = fila_bool[inicios]
                    centros = []
                    for idx in range(len(longs) - 4):
                        if not es_negro[idx]:
                            continue
                        r0, r1, r2, r3, r4 = longs[idx:idx + 5]
                        mod = (r0 + r1 + r2 + r3 + r4) / 7.0
                        if mod < 1.6:
                            continue
                        tol = mod * 0.50
                        if (abs(r0 - mod) < tol and abs(r1 - mod) < tol and
                                abs(r2 - 3 * mod) < tol * 1.5 and
                                abs(r3 - mod) < tol and abs(r4 - mod) < tol):
                            cx = inicios[idx] + (r0 + r1 + r2 + r3 + r4) / 2.0
                            centros.append((cx, mod))
                    return centros

                candidatos = []
                for y in range(2, h - 2, 2):
                    for cx, mod in _buscar_patrones_fila(bin_img[y]):
                        ix = int(round(cx))
                        if 0 <= ix < w:
                            col_ok = False
                            for cy_col, mod_col in _buscar_patrones_fila(bin_img[:, ix]):
                                if abs(cy_col - y) < mod * 1.4 and abs(mod_col - mod) < mod * 0.45:
                                    candidatos.append((cx, float(cy_col), (mod + mod_col) / 2.0))
                                    col_ok = True
                                    break
                            if col_ok and len(candidatos) > 100:
                                break
                    if len(candidatos) > 100:
                        break

                if len(candidatos) < 3:
                    return None

                clusters = []
                for cx, cy, mod in candidatos:
                    agregado = False
                    for cl in clusters:
                        if abs(cl[0] - cx) < mod * 2.5 and abs(cl[1] - cy) < mod * 2.5:
                            n_c = cl[3]
                            cl[0] = (cl[0] * n_c + cx) / (n_c + 1)
                            cl[1] = (cl[1] * n_c + cy) / (n_c + 1)
                            cl[2] = (cl[2] * n_c + mod) / (n_c + 1)
                            cl[3] = n_c + 1
                            agregado = True
                            break
                    if not agregado:
                        clusters.append([cx, cy, mod, 1])

                clusters = [c for c in clusters if c[3] >= 2]
                if len(clusters) < 3:
                    return None

                clusters.sort(key=lambda c: -c[3])
                pts = clusters[:6]

                mejor_trio = None
                mejor_err = 999.0
                for i in range(len(pts)):
                    for j in range(len(pts)):
                        if j == i:
                            continue
                        for k in range(len(pts)):
                            if k == i or k == j:
                                continue
                            tl, tr, bl = pts[i], pts[j], pts[k]
                            vx1, vy1 = tr[0] - tl[0], tr[1] - tl[1]
                            vx2, vy2 = bl[0] - tl[0], bl[1] - tl[1]
                            d1 = (vx1 ** 2 + vy1 ** 2) ** 0.5
                            d2 = (vx2 ** 2 + vy2 ** 2) ** 0.5
                            if d1 < 22 or d2 < 22:
                                continue
                            cross = vx1 * vy2 - vy1 * vx2
                            if abs(cross) < d1 * d2 * 0.82:
                                continue
                            if cross < 0:
                                tr, bl = bl, tr
                                vx1, vy1, vx2, vy2 = vx2, vy2, vx1, vy1
                                d1, d2 = d2, d1
                            cos_ang = abs(vx1 * vx2 + vy1 * vy2) / (d1 * d2)
                            ratio = abs(d1 - d2) / max(d1, d2)
                            err = cos_ang + ratio
                            if cos_ang < 0.20 and ratio < 0.20 and err < mejor_err:
                                mejor_err = err
                                mejor_trio = (tl, tr, bl, d1, d2)

                if mejor_trio is None:
                    return None

                tl, tr, bl, d1, d2 = mejor_trio
                mod_est = (tl[2] + tr[2] + bl[2]) / 3.0
                n_mod_est = int(round(((d1 + d2) / 2.0) / mod_est)) + 7
                version = int(round((n_mod_est - 17) / 4.0))
                if version < 1 or version > 6:
                    return None
                dim = 17 + 4 * version

                span = float(dim - 7)
                ux, uy = (tr[0] - tl[0]) / span, (tr[1] - tl[1]) / span
                vx, vy = (bl[0] - tl[0]) / span, (bl[1] - tl[1]) / span
                ox = tl[0] - 3.5 * ux - 3.5 * vx
                oy = tl[1] - 3.5 * uy - 3.5 * vy

                matriz = np.zeros((dim, dim), dtype=int)
                for r in range(dim):
                    for c in range(dim):
                        px = int(round(ox + (c + 0.5) * ux + (r + 0.5) * vx))
                        py = int(round(oy + (c + 0.5) * uy + (r + 0.5) * vy))
                        if 0 <= px < w and 0 <= py < h:
                            matriz[r, c] = 1 if bin_img[py, px] else 0

                fmt_coords = [
                    (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
                    (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)
                ]
                raw_fmt = 0
                for fr, fc_idx in fmt_coords:
                    raw_fmt = (raw_fmt << 1) | int(matriz[fr, fc_idx])
                raw_fmt ^= 0x5412

                def _bch_format(data5):
                    d = data5 << 10
                    for bit in range(4, -1, -1):
                        if d & (1 << (bit + 10)):
                            d ^= 0x537 << bit
                    return (data5 << 10) | d

                mejor_fmt = None
                min_dist = 3
                for cand5 in range(32):
                    val15 = _bch_format(cand5)
                    dist = bin(val15 ^ raw_fmt).count("1")
                    if dist < min_dist:
                        min_dist = dist
                        mejor_fmt = cand5
                if mejor_fmt is None:
                    return None

                ecc_level = (mejor_fmt >> 3) & 0x3
                mask_id = mejor_fmt & 0x7

                func = np.zeros((dim, dim), dtype=bool)
                func[:9, :9] = True
                func[:9, dim - 8:] = True
                func[dim - 8:, :9] = True
                func[6, :] = True
                func[:, 6] = True
                if version >= 2:
                    ap = dim - 7
                    func[ap - 2:ap + 3, ap - 2:ap + 3] = True

                def _aplicar_mascara(m_id, r, c):
                    if m_id == 0:
                        return (r + c) % 2 == 0
                    if m_id == 1:
                        return r % 2 == 0
                    if m_id == 2:
                        return c % 3 == 0
                    if m_id == 3:
                        return (r + c) % 3 == 0
                    if m_id == 4:
                        return ((r // 2) + (c // 3)) % 2 == 0
                    if m_id == 5:
                        return ((r * c) % 2) + ((r * c) % 3) == 0
                    if m_id == 6:
                        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
                    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0

                bits = []
                col = dim - 1
                subiendo = True
                while col > 0:
                    if col == 6:
                        col -= 1
                    filas_iter = range(dim - 1, -1, -1) if subiendo else range(dim)
                    for r in filas_iter:
                        for dc in (0, -1):
                            c = col + dc
                            if not func[r, c]:
                                val = matriz[r, c] ^ (1 if _aplicar_mascara(mask_id, r, c) else 0)
                                bits.append(val)
                    subiendo = not subiendo
                    col -= 2

                codewords = []
                for i in range(0, len(bits) - 7, 8):
                    cw = 0
                    for b in bits[i:i + 8]:
                        cw = (cw << 1) | b
                    codewords.append(cw)

                _CAP_QR = {
                    (1, 1): (26, 19), (1, 0): (26, 16), (1, 3): (26, 13), (1, 2): (26, 9),
                    (2, 1): (44, 34), (2, 0): (44, 28), (2, 3): (44, 22), (2, 2): (44, 16),
                    (3, 1): (70, 55), (3, 0): (70, 44), (3, 3): (70, 34), (3, 2): (70, 26),
                    (4, 1): (100, 80), (4, 0): (100, 64), (4, 3): (100, 48), (4, 2): (100, 36),
                    (5, 1): (134, 108), (5, 0): (134, 86), (5, 3): (134, 62), (5, 2): (134, 46),
                    (6, 1): (172, 136), (6, 0): (172, 108), (6, 3): (172, 76), (6, 2): (172, 60),
                }
                cap = _CAP_QR.get((version, ecc_level))
                if not cap or len(codewords) < cap[0]:
                    return None

                data_cw = codewords[:cap[1]]
                dbits = []
                for cw in data_cw:
                    for s in range(7, -1, -1):
                        dbits.append((cw >> s) & 1)

                def _leer_bits(pos, n_b):
                    if pos + n_b > len(dbits):
                        return None, pos
                    v = 0
                    for b in dbits[pos:pos + n_b]:
                        v = (v << 1) | b
                    return v, pos + n_b

                pos = 0
                salida = []
                _ALNUM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
                while pos + 4 <= len(dbits):
                    modo, pos = _leer_bits(pos, 4)
                    if modo == 0 or modo is None:
                        break
                    if modo == 1:
                        cnt, pos = _leer_bits(pos, 10)
                        if cnt is None:
                            return None
                        while cnt >= 3:
                            val, pos = _leer_bits(pos, 10)
                            if val is None or val >= 1000:
                                return None
                            salida.append(f"{val:03d}")
                            cnt -= 3
                        if cnt == 2:
                            val, pos = _leer_bits(pos, 7)
                            if val is None or val >= 100:
                                return None
                            salida.append(f"{val:02d}")
                        elif cnt == 1:
                            val, pos = _leer_bits(pos, 4)
                            if val is None or val >= 10:
                                return None
                            salida.append(f"{val:01d}")
                    elif modo == 2:
                        cnt, pos = _leer_bits(pos, 9)
                        if cnt is None:
                            return None
                        while cnt >= 2:
                            val, pos = _leer_bits(pos, 11)
                            if val is None or val >= 45 * 45:
                                return None
                            salida.append(_ALNUM[val // 45] + _ALNUM[val % 45])
                            cnt -= 2
                        if cnt == 1:
                            val, pos = _leer_bits(pos, 6)
                            if val is None or val >= 45:
                                return None
                            salida.append(_ALNUM[val])
                    elif modo == 4:
                        cnt, pos = _leer_bits(pos, 8)
                        if cnt is None:
                            return None
                        raw_b = bytearray()
                        for _ in range(cnt):
                            val, pos = _leer_bits(pos, 8)
                            if val is None:
                                return None
                            raw_b.append(val)
                        try:
                            salida.append(raw_b.decode("utf-8"))
                        except UnicodeDecodeError:
                            salida.append(raw_b.decode("latin-1", errors="ignore"))
                    else:
                        return None

                texto_final = "".join(salida).strip()
                return texto_final if texto_final else None

            res = _intentar_qr(gris)
            if res:
                return res
            return _intentar_qr(np.rot90(gris))

        def _decodificar_ean13_puro(gris):
            if np is None or gris is None or gris.ndim != 2:
                return None

            _PAT_L = {
                0: (3, 2, 1, 1), 1: (2, 2, 2, 1), 2: (2, 1, 2, 2), 3: (1, 4, 1, 1), 4: (1, 1, 3, 2),
                5: (1, 2, 3, 1), 6: (1, 1, 1, 4), 7: (1, 3, 1, 2), 8: (1, 2, 1, 3), 9: (3, 1, 1, 2),
            }
            _PAT_G = {d: pat[::-1] for d, pat in _PAT_L.items()}
            _PARIDAD_PRIMER_DIGITO = {
                "LLLLLL": 0, "LLGLGG": 1, "LLGGLG": 2, "LLGGGL": 3, "LGLLGG": 4,
                "LGGLLG": 5, "LGGGLL": 6, "LGLGLG": 7, "LGLGGL": 8, "LGGLGL": 9,
            }

            def _ajustar_digito(runs4, es_izq=True):
                total = float(runs4.sum())
                if total <= 0:
                    return None, None
                norm = (runs4 / total) * 7.0
                t1 = norm[0] + norm[1]
                t2 = norm[1] + norm[2]
                mejor_d, mejor_p, mejor_err = None, None, 999.0
                cands = [("L", d, p) for d, p in _PAT_L.items()]
                if es_izq:
                    cands += [("G", d, p) for d, p in _PAT_G.items()]
                for par, d, pat in cands:
                    err = abs(t1 - (pat[0] + pat[1])) + abs(t2 - (pat[1] + pat[2])) + 0.35 * float(np.max(np.abs(norm - pat)))
                    if err < mejor_err:
                        mejor_err, mejor_d, mejor_p = err, d, par
                if mejor_err > 1.15:
                    return None, None
                return mejor_d, mejor_p

            def _leer_fila_ean(fila):
                n = len(fila)
                if n < 110:
                    return None
                norm = _normalizar_superficie_fila(fila)
                if norm is None:
                    return None

                k = np.array([0.2, 0.6, 0.2], dtype=np.float32)
                f = np.convolve(norm, k, mode="same")
                bin_f = (f < 0.48).astype(np.uint8)

                cambios = np.flatnonzero(bin_f[1:] != bin_f[:-1]) + 1
                bordes = np.concatenate(([0], cambios, [n]))
                longs = np.diff(bordes).astype(np.float32)
                colores = bin_f[bordes[:-1]]

                for idx in range(1, len(longs) - 59):
                    if colores[idx] != 1:
                        continue
                    runs = longs[idx:idx + 59]
                    u_ini = runs[0:3].mean()
                    u_cen = runs[27:32].mean()
                    u_fin = runs[56:59].mean()
                    if u_ini < 1.2 or abs(u_ini - u_fin) > u_ini * 0.45 or abs(u_ini - u_cen) > u_ini * 0.45:
                        continue
                    if longs[idx - 1] < u_ini * 4.5 or longs[idx + 59] < u_fin * 4.5:
                        continue
                    if (np.max(runs[0:3]) > u_ini * 1.75 or np.min(runs[0:3]) < u_ini * 0.40 or
                            np.max(runs[56:59]) > u_fin * 1.75 or np.min(runs[56:59]) < u_fin * 0.40):
                        continue

                    digitos, paridad, ok = [], [], True
                    for d in range(6):
                        dig, par = _ajustar_digito(runs[3 + d * 4: 3 + (d + 1) * 4], es_izq=True)
                        if dig is None:
                            ok = False
                            break
                        digitos.append(dig)
                        paridad.append(par)
                    if not ok:
                        continue

                    primer = _PARIDAD_PRIMER_DIGITO.get("".join(paridad))
                    if primer is None:
                        continue

                    for d in range(6):
                        dig, _ = _ajustar_digito(runs[32 + d * 4: 32 + (d + 1) * 4], es_izq=False)
                        if dig is None:
                            ok = False
                            break
                        digitos.append(dig)
                    if not ok:
                        continue

                    completo = [primer] + digitos
                    suma = sum(completo[i] * (1 if i % 2 == 0 else 3) for i in range(12))
                    if (10 - (suma % 10)) % 10 == completo[12]:
                        cod = "".join(str(x) for x in completo)
                        return cod[1:] if cod.startswith("0") else cod

                for idx in range(1, len(longs) - 43):
                    if colores[idx] != 1:
                        continue
                    runs = longs[idx:idx + 43]
                    u_ini = runs[0:3].mean()
                    u_cen = runs[19:24].mean()
                    u_fin = runs[40:43].mean()
                    if u_ini < 1.2 or abs(u_ini - u_fin) > u_ini * 0.45 or abs(u_ini - u_cen) > u_ini * 0.45:
                        continue
                    if longs[idx - 1] < u_ini * 4.5 or longs[idx + 43] < u_fin * 4.5:
                        continue
                    digitos, ok = [], True
                    for d in range(4):
                        dig, par = _ajustar_digito(runs[3 + d * 4: 3 + (d + 1) * 4], es_izq=True)
                        if dig is None or par != "L":
                            ok = False
                            break
                        digitos.append(dig)
                    if not ok:
                        continue
                    for d in range(4):
                        dig, _ = _ajustar_digito(runs[24 + d * 4: 24 + (d + 1) * 4], es_izq=False)
                        if dig is None:
                            ok = False
                            break
                        digitos.append(dig)
                    if not ok:
                        continue
                    suma = sum(digitos[i] * (3 if i % 2 == 0 else 1) for i in range(7))
                    if (10 - (suma % 10)) % 10 == digitos[7]:
                        return "".join(str(x) for x in digitos)
                return None

            for img_o in (gris, np.rot90(gris)):
                h = img_o.shape[0]
                votos_ean = {}
                for y in np.linspace(int(h * 0.08), int(h * 0.92), 25, dtype=int):
                    y0, y1 = max(0, y - 1), min(h, y + 2)
                    res = _leer_fila_ean(img_o[y0:y1].mean(axis=0))
                    if res:
                        votos_ean[res] = votos_ean.get(res, 0) + 1
                        if votos_ean[res] >= 2:
                            return res
            return None

        def _decodificar_stream_o_bytes(evento):
            if np is None or evento is None:
                return None

            raw = None
            if isinstance(evento, (bytes, bytearray, memoryview)):
                raw = bytes(evento)
            else:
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
                        pil_img = Image.open(io.BytesIO(raw)).convert("RGB")
                        return np.asarray(pil_img)
                    except Exception:
                        pass

            planes = getattr(evento, "planes", None)
            width = getattr(evento, "width", None)
            height = getattr(evento, "height", None)
            if planes and width and height:
                try:
                    p0 = planes[0]
                    p0_bytes = getattr(p0, "bytes", None)
                    row_stride = getattr(p0, "bytes_per_row", width) or width
                    px_stride = getattr(p0, "bytes_per_pixel", 1) or 1
                    if p0_bytes:
                        buf = np.frombuffer(p0_bytes, dtype=np.uint8)
                        if px_stride >= 3 and len(buf) >= height * row_stride:
                            mat = buf[:height * row_stride].reshape((height, row_stride))
                            return mat[:, :width * px_stride].reshape((height, width, px_stride))[:, :, :3]
                        if len(buf) >= height * row_stride:
                            y_plane = buf[:height * row_stride].reshape((height, row_stride))[:, :width]
                            return y_plane.copy()
                except Exception as ex:
                    print(f"Error plano YUV: {ex}")

            if raw and width and height:
                try:
                    buf = np.frombuffer(raw, dtype=np.uint8)
                    if len(buf) >= width * height:
                        return buf[:width * height].reshape((height, width)).copy()
                except Exception:
                    pass

            return None

        def _decodificar_code128_adaptativo(gris):
            if decodificar_code128 is None:
                return None
            try:
                from code128 import _decodificar_runs, _runs_de_fila, _suavizar, _girar

                def _leer_fila(img_g, y):
                    h = img_g.shape[0]
                    y0, y1 = max(0, y - 1), min(h, y + 2)
                    fila = img_g[y0:y1].mean(axis=0)
                    norm = _normalizar_superficie_fila(fila)
                    if norm is None:
                        return None

                    for k in (1, 3):
                        f = _suavizar(norm, k)
                        for umbral in (0.48, 0.42):
                            for sentido in (f, f[::-1]):
                                res = _runs_de_fila(sentido, umbral)
                                if res is None:
                                    continue
                                txt = _decodificar_runs(res[0], res[1])
                                if txt and len(txt) >= 6:
                                    return txt
                    return None

                def _barrido_confirmado(img_g, n_lineas=29):
                    h, w = img_g.shape
                    if w < 80:
                        return None
                    ys = np.linspace(int(h * 0.06), int(h * 0.94), n_lineas, dtype=int)
                    for y in ys:
                        txt = _leer_fila(img_g, y)
                        if txt:
                            coincidencias = 1
                            for dy in (-4, 4, -8, 8):
                                y2 = y + dy
                                if 0 <= y2 < h and _leer_fila(img_g, y2) == txt:
                                    coincidencias += 1
                                    if coincidencias >= 3:
                                        return txt
                    return None

                for orient in (gris, np.rot90(gris)):
                    t = _barrido_confirmado(orient, n_lineas=29)
                    if t:
                        return t

                for orient in (gris, np.rot90(gris)):
                    for ang in (-6, 6):
                        g_rot = _girar(orient, ang)
                        if g_rot is not None:
                            t = _barrido_confirmado(g_rot, n_lineas=17)
                            if t:
                                return t
            except Exception:
                return decodificar_code128(gris)
            return None

        def _leer_codigo_desde_frame(frame):
            if frame is None or np is None:
                return None
            try:
                h, w = frame.shape[:2]
                y1, y2 = int(h * 0.06), int(h * 0.94)
                x1, x2 = int(w * 0.04), int(w * 0.96)
                recorte = frame[y1:y2, x1:x2]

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
                    return None

                if recorte.ndim == 3:
                    gris = recorte[:, :, :3].mean(axis=2).astype(np.float32)
                else:
                    gris = recorte.astype(np.float32)

                if max(gris.shape) > 1080:
                    gris = gris[::2, ::2]

                texto_bar = _decodificar_code128_adaptativo(gris)
                if texto_bar:
                    return texto_bar

                texto_qr_puro = _decodificar_qr_puro(gris)
                if texto_qr_puro:
                    return texto_qr_puro

                texto_ean = _decodificar_ean13_puro(gris)
                if texto_ean:
                    return texto_ean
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
            previo = cam_estado.get("ultimo_codigo")
            previo_ts = cam_estado.get("ultimo_ts")
            cam_estado["ultimo_codigo"] = texto
            cam_estado["ultimo_ts"] = ahora

            if previo == texto and previo_ts is not None and (ahora - previo_ts).total_seconds() <= 0.9:
                await cerrar_camara_movil()
                procesar_texto_escaneado(texto)

        async def abrir_camara_movil():
            if fc is None or permiso_camara is None:
                senal(False)
                mostrar_alerta("El escaneo con cámara no está disponible en este dispositivo. Ingresa el SG manualmente.",
                               es_error=True, ms=3000)
                return
            try:
                permiso = await permiso_camara.request(fph.Permission.CAMERA)
            except Exception:
                permiso = None
            if permiso != fph.PermissionStatus.GRANTED:
                senal(False)
                mostrar_alerta("Sin permiso de cámara. Actívalo en Ajustes o ingresa el SG manualmente.",
                               es_error=True, ms=3500)
                return

            cam = fc.Camera(
                expand=True,
                preview_enabled=True,
                on_stream_image=_al_recibir_cuadro,
            )

            async def _alternar_linterna(ev):
                if cam_estado["cam"] is None:
                    return
                try:
                    nuevo = not cam_estado["linterna"]
                    await cam_estado["cam"].set_flash_mode(
                        fc.FlashMode.TORCH if nuevo else fc.FlashMode.OFF
                    )
                    cam_estado["linterna"] = nuevo
                    btn_linterna.content = ft.Text("LINTERNA: ON" if nuevo else "LINTERNA: OFF", weight=ft.FontWeight.BOLD)
                    btn_linterna.style = ft.ButtonStyle(
                        bgcolor="#f57c00" if nuevo else "#37474f",
                        color="white",
                        shape=ft.RoundedRectangleBorder(radius=10),
                    )
                    page.update()
                except Exception:
                    mostrar_alerta("Linterna no disponible en este equipo.", es_error=True, ms=2000)

            async def _reenfocar(ev):
                if cam_estado["cam"] is None:
                    return
                try:
                    await cam_estado["cam"].set_focus_mode(fc.FocusMode.AUTO)
                    await cam_estado["cam"].set_focus_point(ft.Offset(0.5, 0.5))
                except Exception:
                    pass

            btn_linterna = ft.FilledButton(
                content=ft.Text("LINTERNA: OFF", weight=ft.FontWeight.BOLD),
                icon=ft.Icons.FLASHLIGHT_ON_ROUNDED,
                style=ft.ButtonStyle(
                    bgcolor="#37474f",
                    color="white",
                    shape=ft.RoundedRectangleBorder(radius=10),
                ),
                height=44,
                on_click=_alternar_linterna,
            )

            ancho_rec = min(320, max(240, _ancho_disponible() - 40))

            guia_enfoque = ft.Container(
                expand=True,
                alignment=ft.Alignment(0, 0),
                on_click=_reenfocar,
                content=ft.Column(
                    [
                        ft.Container(
                            padding=ft.Padding.symmetric(horizontal=12, vertical=6),
                            border_radius=8,
                            bgcolor=ft.Colors.with_opacity(0.70, "black"),
                            content=ft.Text(
                                "Enfoca el código (toca el recuadro para reenfocar)",
                                color="white",
                                size=13,
                                weight=ft.FontWeight.BOLD,
                                text_align=ft.TextAlign.CENTER,
                            ),
                        ),
                        ft.Container(
                            width=ancho_rec,
                            height=210,
                            border=ft.Border.all(3, "#00e676"),
                            border_radius=14,
                        ),
                        btn_linterna,
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=12,
                ),
            )

            btn_cerrar_fullscreen = ft.Container(
                bottom=28,
                left=18,
                right=18,
                content=ft.FilledButton(
                    content=ft.Text("CANCELAR ESCANEO", weight=ft.FontWeight.BOLD),
                    icon=ft.Icons.CLOSE_ROUNDED,
                    style=ft.ButtonStyle(
                        bgcolor=COLOR_DANGER,
                        color="white",
                        shape=ft.RoundedRectangleBorder(radius=10),
                    ),
                    height=48,
                    on_click=lambda e: page.run_task(cerrar_camara_movil),
                ),
            )

            visor_camara_stack.controls = [
                ft.Container(content=cam, expand=True),
                guia_enfoque,
                btn_cerrar_fullscreen,
            ]
            if overlay_camara not in page.overlay:
                page.overlay.append(overlay_camara)
            overlay_camara.visible = True
            _estado_boton(True)

            try:
                camaras = await cam.get_available_cameras()
                if not camaras:
                    raise RuntimeError("Sin cámaras disponibles")
                trasera = next((c for c in camaras if c.lens_direction == fc.CameraLensDirection.BACK), camaras[0])
                await cam.initialize(
                    description=trasera,
                    resolution_preset=fc.ResolutionPreset.HIGH,
                    enable_audio=False,
                    image_format_group=fc.ImageFormatGroup.YUV420,
                )
                try:
                    await cam.set_focus_mode(fc.FocusMode.AUTO)
                    await cam.set_exposure_mode(fc.ExposureMode.AUTO)
                except Exception:
                    pass

                if not await cam.supports_image_streaming():
                    raise RuntimeError("Este equipo no permite leer fotogramas de la cámara")

                cam_estado["token"] += 1
                cam_estado["cam"] = cam
                cam_estado["activa"] = True
                await cam.start_image_stream()
                page.run_task(_temporizador_escaneo, cam_estado["token"], TIEMPO_MAX_ESCANEO)
            except Exception as ex:
                print(f"Error al abrir la cámara: {ex}")
                await cerrar_camara_movil("No se pudo iniciar la cámara. Ingresa el SG manualmente.")

        async def iniciar_escaneo(e):
            if es_movil:
                if overlay_camara.visible:
                    await cerrar_camara_movil()
                else:
                    await abrir_camara_movil()
                return
            if page.web:
                mostrar_alerta("En el navegador el escaneo con cámara no está disponible. Ingresa el SG manualmente.", es_error=True)
                return
            if cv2 is None or (zxingcpp is None and decodificar_code128 is None):
                mostrar_alerta("El escaneo con cámara no está disponible en este dispositivo. Ingresa el SG manualmente.", es_error=True, ms=3000)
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

        btn_escanear = ft.FilledButton(
            content=ft.Text("ESCANEAR CÓDIGO", weight=ft.FontWeight.BOLD, size=12),
            icon=ft.Icons.CAMERA_ALT_OUTLINED,
            style=ft.ButtonStyle(
                bgcolor=COLOR_TEAL,
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            height=46,
            expand=True,
            on_click=iniciar_escaneo,
        )

        # =================================================================
        #  LECTURA DE BOLETA POR IMAGEN / CAPTURA (MANTIENE FLUJO MANUAL)
        # =================================================================
        async def _procesar_archivo_boleta_async(ruta_archivo=None, bytes_archivo=None):
            if analizar_imagen_boleta is None:
                mostrar_alerta(
                    "Módulo parser_boleta.py no encontrado. Puedes ingresar los datos manualmente.",
                    es_error=True,
                    ms=3500,
                )
                return

            origen = bytes_archivo if bytes_archivo is not None else ruta_archivo
            if not origen:
                return

            btn_subir_boleta.disabled = True
            btn_subir_boleta.content = ft.Text("LEYENDO BOLETA...", weight=ft.FontWeight.BOLD, size=12)
            page.update()
            try:
                ok, res = await asyncio.to_thread(analizar_imagen_boleta, origen)
            finally:
                btn_subir_boleta.disabled = False
                btn_subir_boleta.content = ft.Text("SUBIR BOLETA", weight=ft.FontWeight.BOLD, size=12)
                page.update()

            if not ok:
                senal(False)
                mostrar_alerta(str(res), es_error=True, ms=4200)
                return

            sg_leido = (res.get("sg") or "").strip()
            skus_leidos = int(res.get("skus") or 0)
            arts_leidos = int(res.get("articulos") or 0)
            estado["hora_boleta"] = (res.get("hora") or "").strip()

            if sg_leido and db.verificar_sg_existente(sg_leido, uid):
                mostrar_alerta(f"El SG '{sg_leido}' ya existe en la base de datos.", es_error=True, ms=3500)
                senal(False)
                return

            senal(True)
            if sg_leido:
                txt_sg.value = sg_leido
            if res.get("fecha"):
                txt_fecha.value = res["fecha"]  # fecha de emisión de la boleta
            if skus_leidos > 0:
                txt_skus.value = str(skus_leidos)
            if arts_leidos > 0:
                txt_articulos.value = str(arts_leidos)

            actualizar_vista_previa_monto()
            mostrar_alerta(
                f"Boleta leída -> SG: {sg_leido or '-'} | SKUs: {skus_leidos} | Art.: {arts_leidos} | Hora: {estado['hora_boleta'] or '-'} (revisa y guarda)",
                es_error=False,
                ms=4000,
            )

        selector_boleta = ft.FilePicker()
        if hasattr(page, "services") and selector_boleta not in page.services:
            page.services.append(selector_boleta)

        async def abrir_selector_boleta(e=None):
            try:
                res = selector_boleta.pick_files(
                    dialog_title="Seleccionar captura o foto de boleta",
                    allow_multiple=False,
                    file_type=ft.FilePickerFileType.CUSTOM,
                    allowed_extensions=["png", "jpg", "jpeg", "webp"],
                    with_data=True,
                )
                archivos = await res if asyncio.iscoroutine(res) else res
                if archivos:
                    archivo = archivos[0]
                    await _procesar_archivo_boleta_async(
                        getattr(archivo, "path", None),
                        getattr(archivo, "bytes", None),
                    )
            except Exception as ex:
                mostrar_alerta(f"No se pudo abrir el selector de archivos: {ex}", True, 3500)

        btn_subir_boleta = ft.FilledButton(
            content=ft.Text("SUBIR BOLETA", weight=ft.FontWeight.BOLD, size=12),
            icon=ft.Icons.RECEIPT_LONG_OUTLINED,
            style=ft.ButtonStyle(
                bgcolor=COLOR_ACCENT,
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            height=46,
            expand=True,
            on_click=abrir_selector_boleta,
        )

        # =================================================================
        #  OVERLAY PANTALLA COMPLETA DE RUTA OSRM (DESPACHO)
        # =================================================================
        lbl_mapa_titulo = ft.Text("Ruta de Despacho", size=16, weight=ft.FontWeight.BOLD, color="white", expand=True)
        lbl_mapa_km = ft.Text("Distancia: 0.0 km", size=20, weight=ft.FontWeight.BOLD, color="#86efac")
        lbl_mapa_detalle = ft.Text("", size=12, color="white")
        lbl_mapa_adicional = ft.Text("", size=13, weight=ft.FontWeight.BOLD, color="#fde047")
        contenedor_visor_mapa = ft.Container(
            bgcolor="#f8fafc",
            border_radius=12,
            padding=12,
        )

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
            km_obj = float(estado.get("ruta_actual_km", 0.0))
            if not sg_obj:
                mostrar_alerta("Selecciona o escribe un SG válido para aplicar los kilómetros.", True)
                return
            ok, msg = db.asignar_km_a_sg(uid, sg_obj, km_obj, tarifas["vigentes"])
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
            visible=False,
            expand=True,
            bgcolor="#0f172a",
            left=0,
            top=0,
            right=0,
            bottom=0,
            content=ft.SafeArea(
                expand=True,
                content=ft.Container(
                    padding=10,
                    expand=True,
                    content=ft.Column(
                        [
                            ft.Container(
                                bgcolor=COLOR_PRIMARY,
                                padding=14,
                                border_radius=14,
                                content=ft.Column(
                                    [
                                        ft.Row(
                                            [
                                                lbl_mapa_titulo,
                                                ft.FilledButton(
                                                    content=ft.Text("CERRAR"),
                                                    icon=ft.Icons.CLOSE_ROUNDED,
                                                    style=ft.ButtonStyle(
                                                        bgcolor=COLOR_DANGER,
                                                        color="white",
                                                        shape=ft.RoundedRectangleBorder(radius=8),
                                                    ),
                                                    height=36,
                                                    on_click=cerrar_overlay_mapa,
                                                ),
                                            ],
                                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        ),
                                        lbl_mapa_km,
                                        lbl_mapa_detalle,
                                        lbl_mapa_adicional,
                                        ft.Row(
                                            [
                                                ft.FilledButton(
                                                    content=ft.Text("GUARDAR KM EN BD"),
                                                    icon=ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED,
                                                    style=ft.ButtonStyle(
                                                        bgcolor=COLOR_SUCCESS,
                                                        color="white",
                                                        shape=ft.RoundedRectangleBorder(radius=8),
                                                    ),
                                                    height=42,
                                                    on_click=aplicar_ruta_al_sg,
                                                ),
                                                ft.FilledButton(
                                                    content=ft.Text("ABRIR GOOGLE MAPS"),
                                                    icon=ft.Icons.MAP_OUTLINED,
                                                    style=ft.ButtonStyle(
                                                        bgcolor=COLOR_ACCENT,
                                                        color="white",
                                                        shape=ft.RoundedRectangleBorder(radius=8),
                                                    ),
                                                    height=42,
                                                    on_click=lambda e: abrir_enlace_externo(estado["ruta_url_maps"]),
                                                ),
                                            ],
                                            spacing=8,
                                            wrap=True,
                                        ),
                                    ],
                                    spacing=6,
                                ),
                            ),
                            contenedor_visor_mapa,
                        ],
                        scroll=ft.ScrollMode.ADAPTIVE,
                        expand=True,
                        spacing=8,
                    ),
                ),
            ),
        )

        # =================================================================
        #  GESTIÓN DE PEDIDOS, CONSULTAS Y BÚSQUEDA DIRECTA POR SG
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
            monto = calcular_monto(rg_tipo.value, skus, arts, km_recorridos=0.0)
            lbl_estimado.value = f"Ingreso estimado del pedido: $ {monto:,.0f}".replace(",", ".")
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

        def abrir_dialogo_editar(p_id, fecha_actual_reg, sg_actual, tipo_actual, skus_actual, arts_actual, km_actual=0.0):
            if not sesion_activa():
                return

            ancho_dlg = min(320, max(230, _ancho_disponible() - 72))
            txt_edit_fecha = ft.TextField(label="Fecha (AAAA-MM-DD)", value=str(fecha_actual_reg), width=ancho_dlg, border_radius=10)
            txt_edit_sg = ft.TextField(label="Número de SG", value=str(sg_actual), width=ancho_dlg, border_radius=10)

            tipo_normalizado = str(tipo_actual).strip().capitalize()
            if tipo_normalizado not in ("Picking", "Driver", "Shopper"):
                tipo_normalizado = "Picking"

            dd_edit_tipo = ft.Dropdown(
                label="Modalidad",
                value=tipo_normalizado,
                options=[
                    ft.dropdown.Option("Picking"),
                    ft.dropdown.Option("Driver"),
                    ft.dropdown.Option("Shopper"),
                ],
                width=ancho_dlg,
                border_radius=10,
            )

            txt_edit_skus = ft.TextField(
                label="Cant. SKUs",
                value=str(skus_actual),
                keyboard_type=ft.KeyboardType.NUMBER,
                width=ancho_dlg,
                border_radius=10,
            )
            txt_edit_arts = ft.TextField(
                label="Cant. Artículos",
                value=str(arts_actual),
                keyboard_type=ft.KeyboardType.NUMBER,
                width=ancho_dlg,
                border_radius=10,
            )
            txt_edit_km = ft.TextField(
                label="Km recorridos (Driver/Shopper)",
                value=f"{float(km_actual or 0.0):g}",
                keyboard_type=ft.KeyboardType.NUMBER,
                width=ancho_dlg,
                border_radius=10,
            )

            def cerrar_dialogo(e=None):
                try:
                    page.pop_dialog()
                except AttributeError:
                    dlg.open = False
                    page.update()

            def guardar_cambios_dialogo(e):
                try:
                    nueva_fecha = (txt_edit_fecha.value or "").strip()
                    nuevo_sg = (txt_edit_sg.value or "").strip()
                    nuevo_tipo = dd_edit_tipo.value or tipo_normalizado
                    nuevos_skus = int((txt_edit_skus.value or "0").strip())
                    nuevos_arts = int((txt_edit_arts.value or "0").strip())
                    nuevos_km = float((txt_edit_km.value or "0").strip().replace(",", "."))

                    if not nueva_fecha or not nuevo_sg:
                        mostrar_alerta("La fecha y el SG no pueden estar vacíos.", True)
                        return

                    try:
                        datetime.strptime(nueva_fecha, "%Y-%m-%d")
                    except ValueError:
                        mostrar_alerta("Fecha inválida. Usa el formato AAAA-MM-DD.", True)
                        return

                    if nuevos_skus < 0 or nuevos_arts < 0 or nuevos_km < 0:
                        mostrar_alerta("Los valores numéricos no pueden ser negativos.", True)
                        return

                    if nuevo_tipo == "Picking":
                        nuevos_km = 0.0
                        if nuevos_skus <= 0:
                            mostrar_alerta("Para Picking debes ingresar al menos 1 SKU.", True)
                            return

                    if nuevo_tipo == "Driver" and nuevos_arts <= 0:
                        mostrar_alerta("Para Driver debes ingresar al menos 1 artículo.", True)
                        return

                    if nuevo_tipo == "Shopper" and nuevos_arts <= 0:
                        mostrar_alerta("Para Shopper debes ingresar al menos 1 unidad.", True)
                        return

                    sg_anterior = str(sg_actual).strip()
                    if nuevo_sg != sg_anterior and db.verificar_sg_existente(nuevo_sg, uid):
                        mostrar_alerta(f"El SG '{nuevo_sg}' ya existe en tus registros.", True)
                        return

                    nuevo_ingreso = calcular_monto(nuevo_tipo, nuevos_skus, nuevos_arts, km_recorridos=nuevos_km)
                    db.actualizar_pedido(
                        p_id, uid, nueva_fecha, nuevo_sg, nuevo_tipo, nuevos_skus, nuevos_arts, nuevo_ingreso, nuevos_km
                    )

                    cerrar_dialogo()
                    actualizar_vista_diaria()
                    actualizar_badge_nube()
                    lanzar_sincronizacion(eliminar_sg=sg_anterior if nuevo_sg != sg_anterior else None)
                    if estado["vista"] == "buscar_sg":
                        txt_buscar_sg.value = nuevo_sg
                        ejecutar_busqueda_sg()
                    mostrar_alerta("Pedido actualizado correctamente.")
                except ValueError:
                    mostrar_alerta("Verifica que SKUs, Artículos y Km sean números válidos.", True)

            dlg = ft.AlertDialog(
                modal=True,
                title=ft.Text("Editar Pedido", weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY, size=17),
                content=ft.Container(
                    width=ancho_dlg,
                    content=ft.Column([
                        txt_edit_fecha,
                        txt_edit_sg,
                        dd_edit_tipo,
                        txt_edit_skus,
                        txt_edit_arts,
                        txt_edit_km,
                    ], tight=True, spacing=8, scroll=ft.ScrollMode.ADAPTIVE),
                ),
                actions=[
                    ft.TextButton("Cancelar", on_click=cerrar_dialogo),
                    ft.FilledButton(
                        content=ft.Text("Guardar"),
                        icon=ft.Icons.SAVE_ROUNDED,
                        style=ft.ButtonStyle(bgcolor=COLOR_PRIMARY, color="white", shape=ft.RoundedRectangleBorder(radius=8)),
                        on_click=guardar_cambios_dialogo,
                    ),
                ],
                actions_alignment=ft.MainAxisAlignment.END,
            )

            try:
                page.show_dialog(dlg)
            except AttributeError:
                if dlg not in page.overlay:
                    page.overlay.append(dlg)
                dlg.open = True
                page.update()

        # ---- Subvista: Consulta directa por SG ----
        txt_buscar_sg = ft.TextField(
            label="Número de SG a consultar",
            hint_text="Ej: 8091325985336344...",
            prefix_icon=ft.Icons.SEARCH_ROUNDED,
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
            border_color="#cbd5e1",
            focused_border_color=COLOR_PRIMARY,
            border_radius=10,
            dense=True,
            on_submit=lambda e: ejecutar_busqueda_sg(),
        )
        resultado_sg_container = ft.Column(spacing=10)

        def _buscar_registros_sg_local(termino):
            t = (termino or "").strip().lower()
            if not t:
                return []
            if hasattr(db, "buscar_pedidos_por_sg"):
                try:
                    return db.buscar_pedidos_por_sg(uid, t)
                except Exception:
                    pass
            hoy_str = datetime.now().strftime("%Y-%m-%d")
            todos = db.obtener_pedidos_por_rango("2000-01-01", hoy_str, uid)
            exactos = [r for r in todos if str(r[2]).strip().lower() == t]
            if exactos:
                return exactos
            return [r for r in todos if t in str(r[2]).strip().lower()]

        def _construir_ficha_sg(fila):
            p_id, fecha, sg, tipo, skus, arts, ingreso = fila[:7]
            km_reg = float(fila[7]) if len(fila) > 7 else 0.0
            sinc_flag = fila[8] if len(fila) > 8 else 1

            tipo_cap = str(tipo or "Picking").strip().capitalize()
            aplica_despacho = tipo_cap in ("Driver", "Shopper") or km_reg > 0.0

            km_cfg = tarifas["vigentes"].get(
                "Kilometro", {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO}
            )
            tarifa_ida = float(km_cfg.get("base", TARIFA_KM_IDA_DEFECTO))
            tarifa_vuelta = float(km_cfg.get("unidad", TARIFA_KM_VUELTA_DEFECTO))
            adicional_km = km_reg * (tarifa_ida + tarifa_vuelta) if km_reg > 0 else 0.0
            base_sin_km = max(0.0, float(ingreso or 0.0) - adicional_km)

            if not aplica_despacho:
                despacho_txt = "No aplica (Picking)"
            elif km_reg > 0:
                despacho_txt = f"Aplica — {km_reg:g} km (+ {fmt_moneda(adicional_km)})"
            else:
                despacho_txt = "Aplica (Driver/Shopper — 0 km registrados)"

            estado_nube_txt = "Sincronizado en nube" if sinc_flag else "Pendiente de subir"

            return _card_surface(
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Text(f"SG: {sg}", size=16, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY, expand=True),
                                _chip_modalidad(tipo_cap),
                                ft.Container(
                                    padding=ft.Padding.symmetric(horizontal=10, vertical=4),
                                    border_radius=12,
                                    bgcolor=COLOR_SUCCESS_SOFT,
                                    content=ft.Text(fmt_moneda(ingreso), size=14, weight=ft.FontWeight.BOLD, color=COLOR_SUCCESS),
                                ),
                            ],
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row([
                            ft.Icon(ft.Icons.CALENDAR_TODAY_OUTLINED, size=14, color=COLOR_SUBTLE),
                            ft.Text(f"Fecha: {fecha}", size=13, color=COLOR_TEXT),
                        ], spacing=6),
                        ft.Row(
                            [
                                ft.Text(f"SKUs: {skus}", size=13, color=COLOR_TEXT, expand=True),
                                ft.Text(f"Artículos: {arts}", size=13, color=COLOR_TEXT, expand=True),
                            ],
                            wrap=True,
                        ),
                        ft.Text(f"Despacho / Ruta: {despacho_txt}", size=13, color=COLOR_TEXT),
                        ft.Text(
                            f"Desglose: Base/Unidades {fmt_moneda(base_sin_km)} + Ruta {fmt_moneda(adicional_km)}",
                            size=12,
                            color=COLOR_MUTED,
                        ),
                        ft.Text(f"Estado nube: {estado_nube_txt}", size=12, color=COLOR_SUBTLE),
                        ft.Row(
                            [
                                ft.FilledButton(
                                    content=ft.Text("Editar"),
                                    icon=ft.Icons.EDIT_OUTLINED,
                                    style=ft.ButtonStyle(bgcolor=COLOR_PRIMARY, color="white", shape=ft.RoundedRectangleBorder(radius=8)),
                                    height=36,
                                    on_click=lambda e, pid=p_id, f=fecha, s=sg, t=tipo_cap, sk=skus, ar=arts, km=km_reg: abrir_dialogo_editar(pid, f, s, t, sk, ar, km),
                                ),
                                ft.FilledButton(
                                    content=ft.Text("Eliminar"),
                                    icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                                    style=ft.ButtonStyle(bgcolor=COLOR_DANGER, color="white", shape=ft.RoundedRectangleBorder(radius=8)),
                                    height=36,
                                    on_click=lambda e, pid=p_id, s=sg: eliminar_registro(pid, s),
                                ),
                            ],
                            spacing=8,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                ),
                padding=14,
                border_color="#c7d2fe",
            )

        def ejecutar_busqueda_sg(e=None, intentar_nube=False):
            if not sesion_activa():
                return
            termino = (txt_buscar_sg.value or "").strip()
            resultado_sg_container.controls.clear()
            if not termino:
                resultado_sg_container.controls.append(
                    ft.Text("Ingresa o pega un número de SG para ver todos sus datos asociados.", size=13, color=COLOR_SUBTLE)
                )
                page.update()
                return

            encontrados = _buscar_registros_sg_local(termino)
            if not encontrados and intentar_nube and cloud.configurado:
                if not cloud.id_token and clave_sesion:
                    cloud.autenticar_o_registrar(rut_usuario, clave_sesion)
                if cloud.id_token:
                    remotos = cloud.descargar_pedidos(rut_usuario)
                    if remotos:
                        db.importar_desde_nube(uid, remotos)
                        encontrados = _buscar_registros_sg_local(termino)

            if encontrados:
                for reg in encontrados:
                    resultado_sg_container.controls.append(_construir_ficha_sg(reg))
            else:
                resultado_sg_container.controls.append(
                    ft.Container(
                        padding=14,
                        border_radius=12,
                        bgcolor="#fffbeb",
                        border=ft.Border.all(1, "#fde68a"),
                        content=ft.Column(
                            [
                                ft.Text(f"No se encontró el SG '{termino}' en la base local.", size=13, weight=ft.FontWeight.BOLD, color="#92400e"),
                                ft.FilledButton(
                                    content=ft.Text("Buscar en Firebase / Sincronizar"),
                                    icon=ft.Icons.CLOUD_SYNC_ROUNDED,
                                    style=ft.ButtonStyle(bgcolor=COLOR_WARN, color="white", shape=ft.RoundedRectangleBorder(radius=8)),
                                    height=36,
                                    on_click=lambda ev: ejecutar_busqueda_sg(intentar_nube=True),
                                ),
                            ],
                            spacing=8,
                        ),
                    )
                )
            page.update()

        def limpiar_busqueda_sg(e=None):
            txt_buscar_sg.value = ""
            resultado_sg_container.controls.clear()
            resultado_sg_container.controls.append(
                ft.Text("Ingresa o pega un número de SG para ver todos sus datos asociados.", size=13, color=COLOR_SUBTLE)
            )
            page.update()

        def _renderizar_estado_vacio(mensaje):
            return ft.Container(
                padding=ft.Padding.symmetric(vertical=28, horizontal=16),
                alignment=ft.Alignment(0, 0),
                content=ft.Column(
                    [
                        ft.Icon(ft.Icons.INBOX_OUTLINED, size=44, color="#94a3b8"),
                        ft.Text(mensaje, size=13, color=COLOR_SUBTLE, text_align=ft.TextAlign.CENTER),
                    ],
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=8,
                ),
            )

        def _renderizar_lista_movil(registros):
            cards = []
            for fila in registros:
                p_id, fecha, sg, tipo, skus, arts, ingreso = fila[:7]
                km_reg = float(fila[7]) if len(fila) > 7 else 0.0
                detalle_txt = f"{skus} SKU{'s' if skus != 1 else ''} · {arts} Art."
                if km_reg > 0:
                    detalle_txt += f" · {km_reg:g} km"
                cards.append(
                    ft.Container(
                        bgcolor="#f8fafc",
                        border=ft.Border.all(1, COLOR_BORDER),
                        border_radius=12,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=10),
                        content=ft.Row(
                            [
                                _chip_modalidad(tipo),
                                ft.Column(
                                    [
                                        ft.Text(
                                            str(sg),
                                            size=12,
                                            weight=ft.FontWeight.BOLD,
                                            color=COLOR_TEXT,
                                            max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                        ft.Text(detalle_txt, size=11, color=COLOR_SUBTLE),
                                    ],
                                    spacing=2,
                                    expand=True,
                                ),
                                ft.Text(fmt_moneda(ingreso), size=13, weight=ft.FontWeight.BOLD, color=COLOR_SUCCESS),
                                ft.IconButton(
                                    icon=ft.Icons.EDIT_OUTLINED,
                                    icon_size=18,
                                    icon_color=COLOR_MUTED,
                                    tooltip="Editar",
                                    on_click=lambda e, pid=p_id, f=fecha, s=sg, t=tipo, sk=skus, ar=arts, km=km_reg: abrir_dialogo_editar(pid, f, s, t, sk, ar, km),
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                                    icon_size=18,
                                    icon_color=COLOR_DANGER,
                                    tooltip="Eliminar",
                                    on_click=lambda e, pid=p_id, s=sg: eliminar_registro(pid, s),
                                ),
                            ],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
            return ft.Column(cards, spacing=8)

        def renderizar_tabla(registros):
            lista_pedidos_container.controls.clear()
            total_dinero = 0.0
            cant_picking = 0
            filas = []
            for fila in registros:
                p_id, fecha, sg, tipo, skus, arts, ingreso = fila[:7]
                km_reg = float(fila[7]) if len(fila) > 7 else 0.0
                total_dinero += ingreso
                if str(tipo or "").strip().lower() == "picking":
                    cant_picking += 1
                filas.append(
                    ft.DataRow(cells=[
                        ft.DataCell(ft.Text(str(fecha), size=12, color=COLOR_TEXT)),
                        ft.DataCell(ft.Text(str(sg), weight=ft.FontWeight.BOLD, size=12, color=COLOR_TEXT)),
                        ft.DataCell(_chip_modalidad(tipo)),
                        ft.DataCell(ft.Text(str(skus), size=12, color=COLOR_TEXT)),
                        ft.DataCell(ft.Text(str(arts), size=12, color=COLOR_TEXT)),
                        ft.DataCell(ft.Text(f"{km_reg:g}" if km_reg > 0 else "-", size=12, color=COLOR_MUTED)),
                        ft.DataCell(ft.Text(fmt_moneda(ingreso), weight=ft.FontWeight.BOLD, size=12, color=COLOR_SUCCESS)),
                        ft.DataCell(
                            ft.Row([
                                ft.IconButton(
                                    icon=ft.Icons.EDIT_OUTLINED,
                                    icon_size=18,
                                    icon_color=COLOR_PRIMARY,
                                    tooltip="Editar registro",
                                    on_click=lambda e, pid=p_id, f=fecha, s=sg, t=tipo, sk=skus, ar=arts, km=km_reg: abrir_dialogo_editar(pid, f, s, t, sk, ar, km),
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                                    icon_size=18,
                                    icon_color=COLOR_DANGER,
                                    tooltip="Eliminar registro",
                                    on_click=lambda e, pid=p_id, s=sg: eliminar_registro(pid, s),
                                ),
                            ], spacing=0, tight=True)
                        ),
                    ])
                )

            if estado["vista"] == "consultas" and not estado["mostrar"]:
                lista_pedidos_container.controls.append(
                    _renderizar_estado_vacio("Selecciona un filtro o rango y pulsa «Consultar rango» o «Ver día».")
                )
            elif registros:
                if _es_pantalla_angosta():
                    lista_pedidos_container.controls.append(_renderizar_lista_movil(registros))
                else:
                    tabla = ft.DataTable(
                        columns=[
                            ft.DataColumn(ft.Text("Fecha", weight=ft.FontWeight.BOLD, size=12, color=COLOR_MUTED)),
                            ft.DataColumn(ft.Text("SG", weight=ft.FontWeight.BOLD, size=12, color=COLOR_MUTED)),
                            ft.DataColumn(ft.Text("Tipo", weight=ft.FontWeight.BOLD, size=12, color=COLOR_MUTED)),
                            ft.DataColumn(ft.Text("SKUs", weight=ft.FontWeight.BOLD, size=12, color=COLOR_MUTED), numeric=True),
                            ft.DataColumn(ft.Text("Art.", weight=ft.FontWeight.BOLD, size=12, color=COLOR_MUTED), numeric=True),
                            ft.DataColumn(ft.Text("Km", weight=ft.FontWeight.BOLD, size=12, color=COLOR_MUTED), numeric=True),
                            ft.DataColumn(ft.Text("Ingreso", weight=ft.FontWeight.BOLD, size=12, color=COLOR_MUTED), numeric=True),
                            ft.DataColumn(ft.Text("Acc.", weight=ft.FontWeight.BOLD, size=12, color=COLOR_MUTED)),
                        ],
                        rows=filas,
                        column_spacing=16,
                        horizontal_margin=10,
                        divider_thickness=1,
                        heading_row_height=40,
                        data_row_min_height=44,
                        expand=True,
                    )
                    lista_pedidos_container.controls.append(
                        ft.Container(
                            content=ft.Row([tabla], scroll=ft.ScrollMode.AUTO),
                            border=ft.Border.all(1, COLOR_BORDER),
                            border_radius=10,
                            expand=True,
                        )
                    )
                lista_pedidos_container.controls.append(
                    ft.Container(
                        padding=ft.Padding.only(top=4),
                        alignment=ft.Alignment(1, 0) if not _es_pantalla_angosta() else ft.Alignment(-1, 0),
                        content=lbl_resumen_tabla,
                    )
                )
            else:
                msg_vacio = (
                    "No hay pedidos registrados para esta fecha."
                    if estado["vista"] == "inicio"
                    else "No hay pedidos registrados en este período."
                )
                lista_pedidos_container.controls.append(_renderizar_estado_vacio(msg_vacio))

            total_regs = len(registros)
            if estado["vista"] == "inicio" or estado["mostrar"]:
                lbl_total_dia.value = fmt_moneda(total_dinero)
                lbl_liquido_dia.value = fmt_moneda(calcular_liquido(total_dinero)[1])
                lbl_conteo_dia.value = f"{total_regs} pedido(s) registrado(s)"
                tasa_pk = int(round((cant_picking / total_regs) * 100)) if total_regs > 0 else 0
                lbl_rendimiento_val.value = f"{total_regs} Pedido{'s' if total_regs != 1 else ''} Completado{'s' if total_regs != 1 else ''}"
                lbl_rendimiento_sub.value = f"Tasa de Picking: {tasa_pk}%"
                lbl_resumen_tabla.value = f"Total: {total_regs} pedido{'s' if total_regs != 1 else ''}  |  {fmt_moneda(total_dinero)}"
            else:
                lbl_total_dia.value = fmt_moneda(0)
                lbl_liquido_dia.value = fmt_moneda(0)
                lbl_conteo_dia.value = "0 pedido(s) registrado(s)"
                lbl_rendimiento_val.value = "0 Pedidos Completados"
                lbl_rendimiento_sub.value = "Tasa de Picking: 0%"
                lbl_resumen_tabla.value = "Total: 0 pedidos  |  $ 0"
            page.update()

        def actualizar_vista_diaria():
            if not sesion_activa():
                return
            if estado["vista"] == "buscar_sg":
                tarjeta_tabla_pedidos.visible = False
                page.update()
                return
            tarjeta_tabla_pedidos.visible = True
            if estado["vista"] == "consultas" and estado["rango"]:
                desde, hasta = estado["rango"]
                registros = db.obtener_pedidos_por_rango(desde, hasta, uid)
                lbl_titulo_total.value = "INGRESO BRUTO DEL RANGO"
                lbl_titulo_rendimiento.value = "RENDIMIENTO DEL RANGO"
                lbl_titulo_lista.value = f"Pedidos del {desde} al {hasta}"
                estado["periodo_texto"] = f"Del {desde} al {hasta}"
            elif estado["vista"] == "consultas":
                fecha_sel = txt_fecha.value.strip()
                registros = db.obtener_pedidos_por_rango(fecha_sel, fecha_sel, uid)
                lbl_titulo_total.value = "INGRESO BRUTO DEL DÍA"
                lbl_titulo_rendimiento.value = f"RENDIMIENTO DÍA ({fecha_sel})"
                lbl_titulo_lista.value = f"Pedidos del Día ({fecha_sel})"
                estado["periodo_texto"] = f"Día {fecha_sel}"
            else:
                fecha_sel = txt_fecha.value.strip()
                registros = db.obtener_pedidos_por_rango(fecha_sel, fecha_sel, uid)
                lbl_titulo_total.value = "INGRESO BRUTO DEL DÍA"
                lbl_titulo_rendimiento.value = f"RENDIMIENTO DÍA ({fecha_sel})"
                lbl_titulo_lista.value = f"Pedidos Tratados el Día ({fecha_sel})"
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
                mostrar_alerta("Fechas inválidas. Usa el formato AAAA-MM-DD.", es_error=True)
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
            try:
                page.show_dialog(dp)
            except AttributeError:
                page.overlay.append(dp)
                dp.open = True
                page.update()

        def boton_calendario(campo):
            return ft.Container(
                content=ft.Icon(ft.Icons.CALENDAR_MONTH_OUTLINED, size=20, color=COLOR_PRIMARY),
                tooltip="Elegir fecha",
                padding=10,
                bgcolor="#f8fafc",
                border=ft.Border.all(1, "#cbd5e1"),
                border_radius=10,
                ink=True,
                on_click=lambda e: abrir_calendario(campo),
            )

        def boton_rango(texto, color, accion, icon=None):
            return ft.FilledButton(
                content=ft.Text(texto, size=12, weight=ft.FontWeight.W_600),
                icon=icon,
                style=ft.ButtonStyle(
                    bgcolor=color,
                    color="white",
                    shape=ft.RoundedRectangleBorder(radius=8),
                ),
                height=38,
                on_click=accion,
            )

        # =================================================================
        #  MÓDULO UNIFICADO DE GESTIÓN (Despacho + Usuarios + Tarifas)
        # =================================================================
        panel_gestion = _card_surface(ft.Column([]), padding=14, border_color="#c7d2fe")
        panel_gestion.visible = False

        subpanel_despacho = ft.Column(visible=True, spacing=10)
        subpanel_usuarios = ft.Column(visible=False, spacing=10)
        subpanel_tarifas = ft.Column(visible=False, spacing=10)

        def _al_seleccionar_sg_despacho(e):
            txt_sg_despacho_manual.value = dd_sg_despacho.value or ""
            page.update()

        ancho_desp_base = min(460, max(250, _ancho_disponible() - 48))

        dd_sg_despacho = ft.Dropdown(
            label="Seleccionar SG (Driver / Shopper)",
            hint_text="Elige el pedido a despachar...",
            width=ancho_desp_base,
            border_radius=10,
            on_select=_al_seleccionar_sg_despacho,
        )
        txt_sg_despacho_manual = ft.TextField(
            label="SG asociado",
            hint_text="Número de SG Driver/Shopper",
            width=ancho_desp_base,
            border_radius=10,
        )
        txt_direccion_despacho = ft.TextField(
            label="Dirección de entrega del pedido",
            hint_text="Ej: Av. Libertador Bernardo O'Higgins 3400, Estación Central",
            width=ancho_desp_base,
            border_radius=10,
        )
        btn_trazar_ruta = ft.FilledButton(
            content=ft.Text("TRAZAR RUTA OSRM", weight=ft.FontWeight.BOLD),
            icon=ft.Icons.ROUTE_ROUNDED,
            style=ft.ButtonStyle(
                bgcolor=COLOR_TEAL,
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            height=46,
            width=ancho_desp_base,
            on_click=lambda e: iniciar_despacho_maps(e),
        )

        def cargar_sgs_despacho():
            pedidos_ds = db.obtener_pedidos_despacho_recientes(uid)
            opciones = []
            for p in pedidos_ds:
                sg_p = str(p[2])
                tipo_p = str(p[3]).capitalize()
                km_p = float(p[7] or 0.0)
                etq = f"{sg_p} ({tipo_p} - {p[1]})" + (f" [{km_p:g} km]" if km_p > 0 else "")
                opciones.append(ft.dropdown.Option(key=sg_p, text=etq))
            dd_sg_despacho.options = opciones
            if opciones and not txt_sg_despacho_manual.value:
                dd_sg_despacho.value = opciones[0].key
                txt_sg_despacho_manual.value = opciones[0].key

        async def _obtener_origen_actual():
            """(lat, lon, nombre) desde el GPS del teléfono. Si no se puede, avisa y devuelve None."""
            if es_movil:
                if geolocalizador is None:
                    mostrar_alerta("Esta versión de la app no incluye el módulo de GPS.", True, 4000)
                    return None
                try:
                    if not await geolocalizador.is_location_service_enabled():
                        mostrar_alerta("Activa la ubicación (GPS) del teléfono para calcular el despacho.", True, 4000)
                        return None
                    permiso = await geolocalizador.request_permission()
                    if permiso not in (ftg.GeolocatorPermissionStatus.WHILE_IN_USE, ftg.GeolocatorPermissionStatus.ALWAYS):
                        mostrar_alerta(
                            "Sin permiso de ubicación. Actívalo en Ajustes > Aplicaciones > Control de Picking.",
                            True, 4500,
                        )
                        return None
                    pos = await asyncio.wait_for(geolocalizador.get_current_position(), timeout=25)
                    if pos.latitude is None or pos.longitude is None:
                        raise ValueError("posición vacía")
                    return float(pos.latitude), float(pos.longitude), "Ubicación actual (GPS)"
                except asyncio.TimeoutError:
                    mostrar_alerta("El GPS tardó demasiado. Sal a un lugar abierto e inténtalo de nuevo.", True, 4000)
                except Exception as ex:
                    mostrar_alerta(f"No se pudo leer tu ubicación GPS: {ex}", True, 4000)
                return None

            origen_ip = await asyncio.to_thread(_obtener_ubicacion_actual_ip)
            if origen_ip is None:
                mostrar_alerta("No se pudo obtener tu ubicación actual.", True, 3500)
                return None
            mostrar_alerta("Ubicación aproximada por IP (en el teléfono se usa el GPS).", False, 2500)
            return origen_ip

        async def _ejecutar_calculo_ruta(sg_sel, destino_txt):
            try:
                origen = await _obtener_origen_actual()
                if origen is None:
                    return
                lat_ori, lon_ori, nombre_ori = origen
                geo = await asyncio.to_thread(_geocodificar_direccion, destino_txt)
                if not geo:
                    mostrar_alerta("No se encontró la dirección ingresada. Agrega comuna o ciudad.", True, 3500)
                    return

                lat_dst, lon_dst, nombre_dst = geo
                ruta_info = await asyncio.to_thread(_calcular_mejor_ruta_osrm, lat_ori, lon_ori, lat_dst, lon_dst)
                if not ruta_info:
                    mostrar_alerta("No se pudo trazar la ruta vial hasta ese destino.", True, 3500)
                    return

                km_ruta, mins_ruta = ruta_info
                km_cfg = tarifas["vigentes"].get(
                    "Kilometro", {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO}
                )
                tarifa_ida = float(km_cfg.get("base", TARIFA_KM_IDA_DEFECTO))
                tarifa_vuelta = float(km_cfg.get("unidad", TARIFA_KM_VUELTA_DEFECTO))
                adicional_clp = km_ruta * (tarifa_ida + tarifa_vuelta)

                url_maps = (
                    f"https://www.google.com/maps/dir/?api=1"
                    f"&origin={lat_ori},{lon_ori}&destination={lat_dst},{lon_dst}&travelmode=driving"
                )

                estado["ruta_actual_km"] = km_ruta
                estado["ruta_url_maps"] = url_maps
                estado["ruta_sg_sel"] = sg_sel

                lbl_mapa_titulo.value = f"Ruta de Despacho — SG {sg_sel}"
                lbl_mapa_km.value = f"{km_ruta:g} km por recorrer (~{mins_ruta} min)"
                lbl_mapa_detalle.value = f"Origen: {nombre_ori}  →  Destino: {nombre_dst[:85]}"
                lbl_mapa_adicional.value = (
                    f"Adicional ruta (${tarifa_ida:g} ida + ${tarifa_vuelta:g} vuelta): "
                    f"+ $ {adicional_clp:,.0f}".replace(",", ".")
                )

                visor_items = [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.MY_LOCATION, color=COLOR_PRIMARY, size=18),
                            ft.Text(
                                f"Partida: {lat_ori:.5f}, {lon_ori:.5f}",
                                size=12,
                                weight=ft.FontWeight.BOLD,
                                expand=True,
                            ),
                        ]
                    ),
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.LOCATION_ON, color=COLOR_DANGER, size=18),
                            ft.Text(
                                f"Destino: {lat_dst:.5f}, {lon_dst:.5f}",
                                size=12,
                                weight=ft.FontWeight.BOLD,
                                expand=True,
                            ),
                        ]
                    ),
                    ft.Divider(height=6),
                    ft.Container(
                        padding=14,
                        border_radius=10,
                        bgcolor=COLOR_SURFACE,
                        border=ft.Border.all(1, COLOR_BORDER),
                        content=ft.Column(
                            [
                                ft.Icon(ft.Icons.ROUTE_ROUNDED, size=42, color=COLOR_PRIMARY),
                                ft.Text(
                                    "Ruta calculada por vías (OSRM) sin servicios externos de mapas.",
                                    size=13,
                                    weight=ft.FontWeight.BOLD,
                                    color=COLOR_PRIMARY,
                                    text_align=ft.TextAlign.CENTER,
                                ),
                                ft.Text(
                                    "Usa «GUARDAR KM EN BD» para registrar el recargo en el SG "
                                    "o «ABRIR GOOGLE MAPS» para ver el mapa interactivo en tu navegador/app.",
                                    size=12,
                                    color=COLOR_MUTED,
                                    text_align=ft.TextAlign.CENTER,
                                ),
                            ],
                            alignment=ft.MainAxisAlignment.CENTER,
                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                            spacing=8,
                        ),
                    ),
                ]

                contenedor_visor_mapa.content = ft.Column(visor_items, spacing=8)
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
            if not sg_sel:
                mostrar_alerta("Selecciona o ingresa el número de SG (Driver o Shopper).", True)
                return
            if not destino_txt:
                mostrar_alerta("Ingresa la dirección de destino para trazar la ruta.", True)
                return
            mostrar_alerta("Calculando mejor ruta y kilómetros...", False, 2000)
            page.run_task(_ejecutar_calculo_ruta, sg_sel, destino_txt)

        def renderizar_despacho():
            cargar_sgs_despacho()
            w_desp = min(520, max(240, _ancho_disponible() - 48))
            dd_sg_despacho.width = w_desp
            txt_sg_despacho_manual.width = w_desp
            txt_direccion_despacho.width = w_desp
            btn_trazar_ruta.width = w_desp
            subpanel_despacho.controls = [
                ft.Text("Despacho y Cálculo de Ruta (Driver / Shopper)", size=15, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                ft.Text(
                    "Los pedidos Picking no aplican recargo por distancia. Para Driver y Shopper se suma "
                    "$117 ida + $117 vuelta por kilómetro únicamente al SG que ajustes aquí.",
                    size=12,
                    color=COLOR_MUTED,
                ),
                dd_sg_despacho,
                txt_sg_despacho_manual,
                txt_direccion_despacho,
                btn_trazar_ruta,
            ]

        tab_despacho_btn = ft.FilledButton(
            content=ft.Text("Despacho", size=12),
            icon=ft.Icons.LOCAL_SHIPPING_OUTLINED,
            style=ft.ButtonStyle(bgcolor=COLOR_PRIMARY, color="white", shape=ft.RoundedRectangleBorder(radius=8)),
            height=36,
            on_click=lambda e: seleccionar_subpanel_gestion("despacho"),
        )
        tab_usuarios_btn = ft.FilledButton(
            content=ft.Text("Usuarios", size=12),
            icon=ft.Icons.GROUP_OUTLINED,
            style=ft.ButtonStyle(bgcolor="#4f46e5", color="white", shape=ft.RoundedRectangleBorder(radius=8)),
            height=36,
            visible=es_admin,
            on_click=lambda e: seleccionar_subpanel_gestion("usuarios"),
        )
        tab_tarifas_btn = ft.FilledButton(
            content=ft.Text("Tarifas" if es_admin else "Mis tarifas", size=12),
            icon=ft.Icons.ATTACH_MONEY_ROUNDED,
            style=ft.ButtonStyle(bgcolor=COLOR_PURPLE, color="white", shape=ft.RoundedRectangleBorder(radius=8)),
            height=36,
            on_click=lambda e: seleccionar_subpanel_gestion("tarifas"),
        )

        def seleccionar_subpanel_gestion(tab):
            subpanel_despacho.visible = tab == "despacho"
            subpanel_usuarios.visible = (tab == "usuarios") and es_admin
            subpanel_tarifas.visible = tab == "tarifas"
            if tab == "despacho":
                renderizar_despacho()
            elif tab == "usuarios" and es_admin:
                renderizar_usuarios()
            elif tab == "tarifas":
                if es_admin:
                    renderizar_tarifas()
                else:
                    renderizar_tarifas_usuario()
            page.update()

        def renderizar_tarifas_usuario():
            std = tarifas["estandar"]
            vig = tarifas["vigentes"]
            detalle = {"Driver": "por artículo", "Shopper": "por unidad"}
            campos, filas, referencias = {}, [], []
            for tipo in TIPOS_TARIFA_PERSONAL:
                t = vig[tipo]
                e = std.get(tipo, t)
                tf_base = ft.TextField(label=f"{tipo}: base ($)", value=f"{t['base']:g}",
                                       keyboard_type=ft.KeyboardType.NUMBER, expand=True, border_radius=10, dense=True)
                tf_unidad = ft.TextField(label=f"{tipo}: {detalle[tipo]} ($)", value=f"{t['unidad']:g}",
                                         keyboard_type=ft.KeyboardType.NUMBER, expand=True, border_radius=10, dense=True)
                campos[tipo] = (tf_base, tf_unidad)
                filas.append(ft.Row([tf_base, tf_unidad], spacing=8))
                referencias.append(
                    ft.Text(f"Estándar {tipo}: base {fmt_moneda(e['base'])} · {detalle[tipo]} {fmt_moneda(e['unidad'])}",
                            size=12, color=COLOR_SUBTLE)
                )

            km_t = std.get("Kilometro", {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO})

            def guardar_mis_tarifas(e):
                if not sesion_activa():
                    return
                try:
                    nuevas = {
                        tipo: {"base": float((b.value or "").strip().replace(",", ".")),
                               "unidad": float((u.value or "").strip().replace(",", "."))}
                        for tipo, (b, u) in campos.items()
                    }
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
                    try:
                        page.update()
                    except Exception:
                        pass
                mostrar_alerta(mensaje, es_error=not ok)

            subpanel_tarifas.controls = [
                ft.Text("Mis tarifas", size=15, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                ft.Text(
                    "Ajusta tu base y el valor por unidad de Driver y Shopper si corresponde. "
                    "Solo se usan para calcular tus ingresos estimados. Los pedidos ya guardados no cambian "
                    "(si editas uno, su ingreso se recalcula con las tarifas vigentes).",
                    size=12, color=COLOR_MUTED,
                ),
                *filas,
                *referencias,
                ft.Text(
                    f"Km ida/vuelta: {fmt_moneda(km_t['base'])} + {fmt_moneda(km_t['unidad'])} "
                    "(los define el administrador).",
                    size=12, color=COLOR_SUBTLE,
                ),
                ft.Row([
                    ft.FilledButton(
                        content=ft.Text("GUARDAR MIS TARIFAS"),
                        icon=ft.Icons.SAVE_ROUNDED,
                        style=ft.ButtonStyle(bgcolor=COLOR_PURPLE, color="white", shape=ft.RoundedRectangleBorder(radius=8)),
                        height=42,
                        on_click=guardar_mis_tarifas,
                    ),
                    ft.OutlinedButton(
                        content=ft.Text("RESTABLECER"),
                        icon=ft.Icons.RESTART_ALT_ROUNDED,
                        style=ft.ButtonStyle(color=COLOR_MUTED, shape=ft.RoundedRectangleBorder(radius=8)),
                        height=42,
                        on_click=restablecer_mis_tarifas,
                    ),
                ], spacing=8, wrap=True),
            ]

        def cambiar_estado_usuario(usuario_id, activar):
            u_obj = db.obtener_usuario(usuario_id)
            if db.cambiar_estado(uid, usuario_id, activar):
                if u_obj and cloud.id_token:
                    cloud.guardar_perfil_usuario(u_obj["rut"], u_obj["nombre"], u_obj["correo"], u_obj["rol"], activar)
                mostrar_alerta("Usuario activado." if activar else "Usuario suspendido/desactivado.")
            else:
                mostrar_alerta("No se pudo cambiar el estado.", True)
            renderizar_usuarios()

        def rechazar_usuario(usuario_id):
            u_obj = db.obtener_usuario(usuario_id)
            if db.rechazar_usuario(uid, usuario_id):
                if u_obj and cloud.id_token:
                    cloud.eliminar_usuario_nube(u_obj["rut"])
                mostrar_alerta("Solicitud rechazada.")
            else:
                mostrar_alerta("Solo se pueden rechazar solicitudes sin pedidos.", True)
            renderizar_usuarios()

        def renderizar_usuarios():
            usuarios = db.listar_usuarios(uid)
            pendientes = sum(1 for u in usuarios if not u["activo"])
            tab_usuarios_btn.content = ft.Text(f"Usuarios ({pendientes})" if pendientes else "Usuarios", size=12)

            filas = []
            for u in usuarios:
                if u["rol"] == "admin":
                    estado_txt = "Admin"
                    acciones = []
                else:
                    estado_txt = "Activo" if u["activo"] else "Pendiente"
                    acciones = [
                        ft.FilledButton(
                            content=ft.Text("Suspender" if u["activo"] else "Aprobar", size=12),
                            style=ft.ButtonStyle(
                                bgcolor=COLOR_DANGER if u["activo"] else COLOR_TEAL,
                                color="white",
                                shape=ft.RoundedRectangleBorder(radius=6),
                            ),
                            height=30,
                            on_click=lambda e, i=u["id"], a=u["activo"]: cambiar_estado_usuario(i, not a),
                        )
                    ]
                    if not u["activo"]:
                        acciones.append(
                            ft.OutlinedButton(
                                content=ft.Text("Rechazar", size=12),
                                height=30,
                                on_click=lambda e, i=u["id"]: rechazar_usuario(i),
                            )
                        )
                filas.append(
                    ft.DataRow(cells=[
                        ft.DataCell(ft.Text(u["rut"], size=12)),
                        ft.DataCell(ft.Text(u["nombre"], size=12)),
                        ft.DataCell(ft.Text(u["correo"] or "-", size=12)),
                        ft.DataCell(ft.Text(estado_txt, size=12, weight=ft.FontWeight.W_600)),
                        ft.DataCell(ft.Row(acciones, spacing=6)),
                    ])
                )

            tabla = ft.DataTable(
                columns=[
                    ft.DataColumn(ft.Text("RUT", weight=ft.FontWeight.BOLD, size=12)),
                    ft.DataColumn(ft.Text("Nombre", weight=ft.FontWeight.BOLD, size=12)),
                    ft.DataColumn(ft.Text("Correo", weight=ft.FontWeight.BOLD, size=12)),
                    ft.DataColumn(ft.Text("Estado", weight=ft.FontWeight.BOLD, size=12)),
                    ft.DataColumn(ft.Text("Acción", weight=ft.FontWeight.BOLD, size=12)),
                ],
                rows=filas,
                column_spacing=14,
                horizontal_margin=8,
                divider_thickness=1,
            )
            subpanel_usuarios.controls = [
                ft.Text("Aprobar, rechazar o suspender usuarios", size=15, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                ft.Container(
                    content=ft.Row([tabla], scroll=ft.ScrollMode.AUTO),
                    border=ft.Border.all(1, COLOR_BORDER),
                    border_radius=10,
                ),
            ]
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
                tf_base = ft.TextField(label=f"{tipo}: base ($)", value=f"{t['base']:g}",
                                       keyboard_type=ft.KeyboardType.NUMBER, expand=True, border_radius=10, dense=True)
                tf_unidad = ft.TextField(label=f"{tipo}: {detalle[tipo]} ($)", value=f"{t['unidad']:g}",
                                         keyboard_type=ft.KeyboardType.NUMBER, expand=True, border_radius=10, dense=True)
                campos[tipo] = (tf_base, tf_unidad)
                filas.append(ft.Row([tf_base, tf_unidad], spacing=8))

            km_t = actuales.get("Kilometro", {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO})
            tf_km_ida = ft.TextField(label="Km Ida ($)", value=f"{km_t['base']:g}",
                                     keyboard_type=ft.KeyboardType.NUMBER, expand=True, border_radius=10, dense=True)
            tf_km_vuelta = ft.TextField(label="Km Vuelta ($)", value=f"{km_t['unidad']:g}",
                                        keyboard_type=ft.KeyboardType.NUMBER, expand=True, border_radius=10, dense=True)
            campos["Kilometro"] = (tf_km_ida, tf_km_vuelta)
            filas.append(ft.Row([tf_km_ida, tf_km_vuelta], spacing=8))

            def guardar_tarifas(e):
                if not es_admin or not sesion_activa():
                    return
                try:
                    nuevas = {
                        tipo: {"base": float((b.value or "").strip().replace(",", ".")),
                               "unidad": float((u.value or "").strip().replace(",", "."))}
                        for tipo, (b, u) in campos.items()
                    }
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

            subpanel_tarifas.controls = [
                ft.Text("Ajuste de tarifas", size=15, weight=ft.FontWeight.BOLD, color=COLOR_PRIMARY),
                *filas,
                ft.FilledButton(
                    content=ft.Text("GUARDAR TARIFAS", weight=ft.FontWeight.BOLD),
                    icon=ft.Icons.SAVE_ROUNDED,
                    style=ft.ButtonStyle(bgcolor=COLOR_PURPLE, color="white", shape=ft.RoundedRectangleBorder(radius=8)),
                    height=44,
                    on_click=guardar_tarifas,
                ),
            ]
            page.update()

        panel_gestion.content = ft.Column(
            [
                ft.Row(
                    [
                        ft.Row([tab_despacho_btn, tab_usuarios_btn, tab_tarifas_btn], spacing=6, wrap=True, expand=True),
                        ft.IconButton(
                            icon=ft.Icons.CLOSE_ROUNDED,
                            tooltip="Cerrar Gestión",
                            on_click=lambda e: alternar_panel_gestion(forzar_cerrar=True),
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Divider(height=6, color=COLOR_BORDER),
                subpanel_despacho,
                subpanel_usuarios,
                subpanel_tarifas,
            ],
            spacing=8,
        )

        def alternar_panel_gestion(forzar_cerrar=False):
            if not sesion_activa():
                return
            if forzar_cerrar:
                panel_gestion.visible = False
                page.update()
                return
            panel_gestion.visible = not panel_gestion.visible
            if panel_gestion.visible:
                seleccionar_subpanel_gestion("despacho")
            else:
                page.update()

        def guardar_pedido(e):
            if not sesion_activa():
                return
            fecha_val = txt_fecha.value.strip()
            if re.search(r"[|;\t]", txt_sg.value or ""):
                procesar_texto_escaneado(txt_sg.value)
            sg_val = txt_sg.value.strip()
            skus, arts = obtener_valores_numericos()

            if not fecha_val or not sg_val:
                mostrar_alerta("Por favor ingresa la Fecha y el número de SG.", es_error=True)
                return

            if db.verificar_sg_existente(sg_val, uid):
                mostrar_alerta(f"El SG '{sg_val}' ya existe en la base de datos.", es_error=True)
                senal(False)
                return

            if rg_tipo.value == "Picking" and skus <= 0:
                mostrar_alerta("Para Picking debes ingresar al menos 1 SKU.", es_error=True)
                return

            if rg_tipo.value == "Driver" and arts <= 0:
                mostrar_alerta("Para Driver debes ingresar al menos 1 artículo.", es_error=True)
                return

            if rg_tipo.value == "Shopper" and arts <= 0:
                mostrar_alerta("Para Shopper debes ingresar al menos 1 unidad (Cant. Artículos).", es_error=True)
                return

            ingreso = calcular_monto(rg_tipo.value, skus, arts, km_recorridos=0.0)
            db.insertar_pedido(fecha_val, sg_val, rg_tipo.value, skus, arts, ingreso, uid, sincronizado=0, km_recorridos=0.0,
                               hora=estado.get("hora_boleta", ""))
            estado["hora_boleta"] = ""

            txt_sg.value = ""
            txt_skus.value = ""
            txt_articulos.value = ""
            actualizar_vista_previa_monto()
            estado["mostrar"] = True
            actualizar_vista_diaria()
            actualizar_badge_nube()
            lanzar_sincronizacion()

            mostrar_alerta("Pedido registrado correctamente.")

        def _ocultar_subvistas_principales():
            tarjeta_registro.visible = False
            tarjeta_consultas.visible = False
            tarjeta_consulta_sg.visible = False
            tarjeta_tabla_pedidos.visible = False
            fila_kpis_desktop.visible = False
            card_kpi_movil.visible = False

        def _mostrar_kpis_actuales():
            angosto = _es_pantalla_angosta()
            fila_kpis_desktop.visible = not angosto
            card_kpi_movil.visible = angosto

        def ir_a_buscar_sg():
            if not sesion_activa():
                return
            panel_gestion.visible = False
            estado["vista"] = "buscar_sg"
            _ocultar_subvistas_principales()
            tarjeta_consulta_sg.visible = True
            if not resultado_sg_container.controls:
                limpiar_busqueda_sg()
            else:
                page.update()

        def ir_a_consultas():
            if not sesion_activa():
                return
            panel_gestion.visible = False
            estado["vista"] = "consultas"
            estado["rango"] = None
            estado["mostrar"] = False
            _ocultar_subvistas_principales()
            tarjeta_consultas.visible = True
            tarjeta_tabla_pedidos.visible = True
            _mostrar_kpis_actuales()
            actualizar_vista_diaria()

        def ir_a_menu():
            if not sesion_activa():
                return
            estado["vista"] = "inicio"
            estado["rango"] = None
            estado["mostrar"] = True
            _ocultar_subvistas_principales()
            tarjeta_registro.visible = True
            tarjeta_tabla_pedidos.visible = True
            _mostrar_kpis_actuales()
            actualizar_vista_diaria()

        def exportar_pdf_consulta(e=None):
            if not sesion_activa():
                return
            if not estado["mostrar"] or not estado["registros"]:
                mostrar_alerta("Primero realiza una consulta con pedidos para generar el PDF.", es_error=True, ms=3000)
                return
            try:
                ruta_pdf = generar_pdf_consulta(
                    estado["registros"],
                    usuario,
                    estado["periodo_texto"],
                    tarifas["vigentes"],
                )
                if ruta_pdf:
                    mostrar_alerta(f"PDF guardado en: {ruta_pdf}", es_error=False, ms=4500)
                    if platform.system() == "Windows":
                        try:
                            os.startfile(ruta_pdf)
                        except Exception:
                            pass
                    else:
                        abrir_enlace_externo(f"file://{ruta_pdf}")
            except Exception as ex:
                mostrar_alerta(f"No se pudo generar el PDF: {ex}", es_error=True, ms=4000)

        # ---- Encabezado moderno y responsivo ----
        logo_app = ft.Container(
            width=40,
            height=40,
            border_radius=12,
            bgcolor=COLOR_PRIMARY,
            alignment=ft.Alignment(0, 0),
            content=ft.Icon(ft.Icons.INVENTORY_2_ROUNDED, size=22, color="white"),
        )
        marca_usuario = ft.Row(
            [
                logo_app,
                ft.Column(
                    [
                        ft.Text("Control de Picking", size=17, weight=ft.FontWeight.BOLD, color=COLOR_TEXT),
                        ft.Row(
                            [
                                ft.Icon(ft.Icons.PERSON_ROUNDED, size=13, color=COLOR_PRIMARY),
                                lbl_nombre_usuario,
                            ],
                            spacing=4,
                            tight=True,
                        ),
                    ],
                    spacing=1,
                    tight=True,
                ),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        btn_gestion = ft.FilledButton(
            content=ft.Text("Gestión", size=12, weight=ft.FontWeight.W_600),
            icon=ft.Icons.SETTINGS_OUTLINED,
            style=ft.ButtonStyle(bgcolor=COLOR_PURPLE, color="white", shape=ft.RoundedRectangleBorder(radius=20)),
            height=36,
            on_click=lambda e: alternar_panel_gestion(),
        )
        btn_buscar_sg = ft.FilledButton(
            content=ft.Text("SG", size=12, weight=ft.FontWeight.W_600),
            icon=ft.Icons.SEARCH_ROUNDED,
            style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="white", shape=ft.RoundedRectangleBorder(radius=20)),
            height=36,
            on_click=lambda e: ir_a_buscar_sg(),
        )
        btn_consultas = ft.FilledButton(
            content=ft.Text("Consultas", size=12, weight=ft.FontWeight.W_600),
            icon=ft.Icons.ANALYTICS_OUTLINED,
            style=ft.ButtonStyle(bgcolor=COLOR_TEAL, color="white", shape=ft.RoundedRectangleBorder(radius=20)),
            height=36,
            on_click=lambda e: ir_a_consultas(),
        )
        btn_salir = ft.OutlinedButton(
            content=ft.Text("Salir", size=12, weight=ft.FontWeight.W_600),
            icon=ft.Icons.LOGOUT_ROUNDED,
            style=ft.ButtonStyle(
                color=COLOR_MUTED,
                side=ft.BorderSide(1, "#cbd5e1"),
                shape=ft.RoundedRectangleBorder(radius=20),
            ),
            height=36,
            on_click=lambda e: cerrar_sesion(),
        )

        barra_nav = ft.Row([btn_gestion, btn_buscar_sg, btn_consultas, btn_salir], spacing=6, wrap=True)

        header_desktop = ft.Row(
            [marca_usuario, barra_nav, btn_sync],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        header_movil = ft.Column(
            [
                ft.Row(
                    [marca_usuario, btn_sync],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                barra_nav,
            ],
            spacing=8,
            visible=False,
        )

        # ---- Tarjetas de KPIs (Escritorio: 3 cards / Móvil: bloque compacto 2+1) ----
        def _kpi_card_desk(titulo_ctrl, valor_ctrl, sub_ctrl, icon_name):
            return ft.Container(
                expand=True,
                padding=18,
                border_radius=14,
                gradient=ft.LinearGradient(
                    begin=ft.Alignment(-1, -1),
                    end=ft.Alignment(1, 1),
                    colors=["#1e3a8a", "#1a237e"],
                ),
                content=ft.Row(
                    [
                        ft.Column([titulo_ctrl, valor_ctrl, sub_ctrl], spacing=4, expand=True),
                        ft.Icon(icon_name, size=34, color=ft.Colors.with_opacity(0.65, "white")),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

        fila_kpis_desktop = ft.Row(
            [
                _kpi_card_desk(lbl_titulo_total, lbl_total_dia, lbl_conteo_dia, ft.Icons.RECEIPT_LONG_ROUNDED),
                _kpi_card_desk(lbl_titulo_liquido, lbl_liquido_dia, lbl_sub_liquido, ft.Icons.ACCOUNT_BALANCE_WALLET_OUTLINED),
                _kpi_card_desk(lbl_titulo_rendimiento, lbl_rendimiento_val, lbl_rendimiento_sub, ft.Icons.INSIGHTS_ROUNDED),
            ],
            spacing=12,
        )

        lbl_movil_bruto = ft.Text("$ 0", size=22, weight=ft.FontWeight.BOLD, color="white")
        lbl_movil_liquido = ft.Text("$ 0", size=22, weight=ft.FontWeight.BOLD, color="#86efac")
        lbl_movil_conteo = ft.Text("0 pedido(s)", size=11, color="#e0e7ff")
        lbl_movil_rend = ft.Text("0 Pedidos Completados · 0% Picking", size=12, color="white", weight=ft.FontWeight.W_500)

        card_kpi_movil = ft.Container(
            visible=False,
            padding=16,
            border_radius=14,
            gradient=ft.LinearGradient(
                begin=ft.Alignment(-1, -1),
                end=ft.Alignment(1, 1),
                colors=["#1e3a8a", "#1a237e"],
            ),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Column(
                                [
                                    ft.Text("INGRESO BRUTO DÍA", size=10, weight=ft.FontWeight.BOLD, color="#c7d2fe"),
                                    lbl_movil_bruto,
                                    lbl_movil_conteo,
                                ],
                                spacing=2,
                                expand=True,
                            ),
                            ft.Column(
                                [
                                    ft.Text(f"LÍQUIDO (-{pct_retencion}%)", size=10, weight=ft.FontWeight.BOLD, color="#c7d2fe"),
                                    lbl_movil_liquido,
                                    ft.Text("Retención SII aplicada", size=11, color="#e0e7ff"),
                                ],
                                spacing=2,
                                horizontal_alignment=ft.CrossAxisAlignment.END,
                            ),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    ),
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                        border_radius=8,
                        bgcolor=ft.Colors.with_opacity(0.18, "white"),
                        content=ft.Row(
                            [
                                ft.Icon(ft.Icons.INVENTORY_2_OUTLINED, size=14, color="white"),
                                lbl_movil_rend,
                            ],
                            spacing=6,
                        ),
                    ),
                ],
                spacing=10,
            ),
        )

        # Mantener sincronizados los KPIs móviles cada vez que cambia renderizar_tabla
        _renderizar_tabla_orig = renderizar_tabla

        def renderizar_tabla(registros):
            _renderizar_tabla_orig(registros)
            lbl_movil_bruto.value = lbl_total_dia.value
            lbl_movil_liquido.value = lbl_liquido_dia.value
            lbl_movil_conteo.value = lbl_conteo_dia.value
            total_r = len(registros)
            cant_pk = sum(1 for r in registros if str(r[3] or "").strip().lower() == "picking")
            tasa_pk = int(round((cant_pk / total_r) * 100)) if total_r > 0 else 0
            lbl_movil_rend.value = f"{total_r} Pedidos Completados · {tasa_pk}% Picking"
            try:
                page.update()
            except Exception:
                pass

        # ---- Tarjeta de Registro de Pedido ----
        btn_guardar_pedido = ft.FilledButton(
            content=ft.Text("GUARDAR PEDIDO", weight=ft.FontWeight.BOLD, size=13),
            icon=ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED,
            style=ft.ButtonStyle(
                bgcolor=COLOR_PRIMARY,
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            height=48,
            expand=True,
            on_click=guardar_pedido,
        )

        tarjeta_registro = _card_surface(
            ft.Column(
                [
                    ft.Text("Registrar Nuevo Pedido", size=16, weight=ft.FontWeight.BOLD, color=COLOR_TEXT),
                    ft.Row([txt_fecha, boton_calendario(txt_fecha)], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    ft.Row([btn_escanear, btn_subir_boleta], spacing=8),
                    ft.Row([txt_sg], spacing=0),
                    ft.Text("Modalidad de Preparación:", size=13, weight=ft.FontWeight.W_600, color=COLOR_TEXT),
                    selector_modalidad,
                    ft.Row([txt_skus, txt_articulos], spacing=8),
                    lbl_estimado,
                    ft.Row([btn_guardar_pedido], spacing=0),
                ],
                spacing=10,
                tight=True,
            ),
            padding=18,
        )

        # ---- Tarjeta de Tabla de Pedidos ----
        tarjeta_tabla_pedidos = _card_surface(
            ft.Column(
                [
                    lbl_titulo_lista,
                    lista_pedidos_container,
                ],
                spacing=10,
                tight=True,
            ),
            padding=18,
            expand=True,
        )

        # ---- Tarjeta de Consulta por SG ----
        tarjeta_consulta_sg = _card_surface(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("Consulta rápida por SG", size=16, weight=ft.FontWeight.BOLD, color=COLOR_TEXT, expand=True),
                            ft.FilledButton(
                                content=ft.Text("Menú"),
                                icon=ft.Icons.ARROW_BACK_ROUNDED,
                                style=ft.ButtonStyle(bgcolor=COLOR_PRIMARY, color="white", shape=ft.RoundedRectangleBorder(radius=8)),
                                height=36,
                                on_click=lambda e: ir_a_menu(),
                            ),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            txt_buscar_sg,
                            ft.FilledButton(
                                content=ft.Text("Buscar"),
                                icon=ft.Icons.SEARCH_ROUNDED,
                                style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="white", shape=ft.RoundedRectangleBorder(radius=10)),
                                height=44,
                                on_click=lambda e: ejecutar_busqueda_sg(),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLEAR_ROUNDED,
                                tooltip="Limpiar",
                                on_click=limpiar_busqueda_sg,
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    resultado_sg_container,
                ],
                spacing=10,
                tight=True,
            ),
            padding=18,
        )
        tarjeta_consulta_sg.visible = False

        # ---- Tarjeta de Consultas por Rango ----
        tarjeta_consultas = _card_surface(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("Consultar histórico", size=16, weight=ft.FontWeight.BOLD, color=COLOR_TEXT, expand=True),
                            ft.FilledButton(
                                content=ft.Text("Menú"),
                                icon=ft.Icons.ARROW_BACK_ROUNDED,
                                style=ft.ButtonStyle(bgcolor=COLOR_PRIMARY, color="white", shape=ft.RoundedRectangleBorder(radius=8)),
                                height=36,
                                on_click=lambda e: ir_a_menu(),
                            ),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text("«Ver día» usa la fecha del campo Fecha principal; para otro período elige un rango.",
                            size=12, color=COLOR_SUBTLE),
                    ft.Row(
                        [txt_desde, boton_calendario(txt_desde), txt_hasta, boton_calendario(txt_hasta)],
                        spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            boton_rango("Consultar rango", COLOR_PRIMARY, consultar_rango, ft.Icons.SEARCH_ROUNDED),
                            boton_rango("Esta semana", "#4f46e5", lambda e: rango_rapido("semana")),
                            boton_rango("Este mes", "#4f46e5", lambda e: rango_rapido("mes")),
                            boton_rango("Mes anterior", "#4f46e5", lambda e: rango_rapido("anterior")),
                            boton_rango("Ver día", COLOR_TEAL, ver_pedidos_del_dia, ft.Icons.TODAY_OUTLINED),
                            boton_rango("PDF", "#ea580c", exportar_pdf_consulta, ft.Icons.PICTURE_AS_PDF_OUTLINED),
                            boton_rango("Limpiar", COLOR_DANGER, borrar_consulta, ft.Icons.CLEANING_SERVICES_OUTLINED),
                        ],
                        wrap=True,
                        spacing=8,
                    ),
                ],
                spacing=10,
                tight=True,
            ),
            padding=18,
        )
        tarjeta_consultas.visible = False

        # ---- Contenedor principal adaptativo (2 columnas en PC, 1 columna en móvil) ----
        grid_principal_desktop = ft.Row(
            [tarjeta_registro, tarjeta_tabla_pedidos],
            spacing=14,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        columna_principal_movil = ft.Column(
            [],
            spacing=12,
            visible=False,
        )

        def _recalcular_app(w, angosto):
            w_desp = min(520, max(240, w - 48))
            dd_sg_despacho.width = w_desp
            txt_sg_despacho_manual.width = w_desp
            txt_direccion_despacho.width = w_desp
            btn_trazar_ruta.width = w_desp

            header_desktop.visible = not angosto
            header_movil.visible = angosto
            if estado["vista"] in ("inicio", "consultas"):
                fila_kpis_desktop.visible = not angosto
                card_kpi_movil.visible = angosto
            else:
                fila_kpis_desktop.visible = False
                card_kpi_movil.visible = False

            if angosto:
                tarjeta_registro.width = None
                grid_principal_desktop.controls.clear()
                grid_principal_desktop.visible = False
                columna_principal_movil.controls = [tarjeta_registro, tarjeta_tabla_pedidos]
                columna_principal_movil.visible = True
            else:
                tarjeta_registro.width = min(460, max(380, w * 0.38))
                columna_principal_movil.controls.clear()
                columna_principal_movil.visible = False
                grid_principal_desktop.controls = [tarjeta_registro, tarjeta_tabla_pedidos]
                grid_principal_desktop.visible = True

            actualizar_badge_nube()
            renderizar_tabla(estado.get("registros", []))

        ajustes_responsivos["callback"] = _recalcular_app

        cuerpo_scroll.controls.extend([
            header_desktop,
            header_movil,
            panel_gestion,
            fila_kpis_desktop,
            card_kpi_movil,
            tarjeta_consulta_sg,
            tarjeta_consultas,
            grid_principal_desktop,
            columna_principal_movil,
            ft.Container(height=20),
        ])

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
