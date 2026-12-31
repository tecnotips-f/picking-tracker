"""Espera de aprobación y autoactivación de cuentas nuevas."""
import asyncio
from datetime import datetime, timezone

import flet as ft

from firebase_sync import FirebaseCloudSync
from seguridad import validar_correo, validar_nombre, validar_rut

SEGUNDOS_ESPERA = 180


def pasa_filtros(rut, perfil):
    return validar_rut(rut) and validar_nombre(perfil.get("nombre")) and validar_correo(perfil.get("correo"))


def segundos_restantes(creado):
    """creado: fecha puesta por el servidor, ej. 2026-12-31T15:00:00.123Z"""
    try:
        inicio = datetime.fromisoformat(str(creado).replace("Z", "+00:00"))
        pasados = (datetime.now(timezone.utc) - inicio).total_seconds()
    except (ValueError, TypeError):
        return SEGUNDOS_ESPERA
    return int(min(max(SEGUNDOS_ESPERA - pasados, 0), SEGUNDOS_ESPERA))


def mostrar_espera(page, rut, clave, al_activar):
    """Muestra la cuenta regresiva y llama a al_activar(rut, clave) cuando la cuenta queda activa."""
    abierto = {"si": True}
    mensaje = ft.Text("Consultando tu solicitud…", text_align=ft.TextAlign.CENTER)
    reloj = ft.Text("", size=40, weight=ft.FontWeight.BOLD, color="#0066FF")

    def cerrar(e=None):
        abierto["si"] = False
        dialogo.open = False
        page.update()

    dialogo = ft.AlertDialog(
        modal=True,
        title=ft.Text("Esperando aprobación"),
        content=ft.Column([ft.Icon(ft.Icons.HOURGLASS_TOP_ROUNDED, size=48, color="#0B1B4D"),
                           mensaje, reloj],
                          tight=True, width=280, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
        actions=[ft.TextButton("Cerrar", on_click=cerrar)],
    )

    def informar(texto, tiempo=""):
        mensaje.value, reloj.value = texto, tiempo
        page.update()

    async def esperar():
        nube = FirebaseCloudSync()   # sesión propia: no toca la de la app
        if await asyncio.to_thread(nube.autenticar_solo_login, rut, clave) != "ok":
            informar("Sin conexión. Intenta ingresar nuevamente en unos minutos.")
            return
        perfil, restan, vuelta = None, SEGUNDOS_ESPERA, 0
        while abierto["si"]:
            if vuelta % 10 == 0:     # cada 10 s: ¿ya decidió el administrador?
                nuevo = await asyncio.to_thread(nube.obtener_perfil_usuario, rut)
                if nuevo:
                    if perfil is None:
                        restan = segundos_restantes(nuevo.get("creado"))
                    perfil = nuevo
            if perfil and perfil["activo"]:
                break
            if perfil and perfil.get("revisado"):
                informar("El administrador no aprobó tu cuenta. Contáctalo.")
                return
            automatica = bool(perfil and perfil.get("creado") and pasa_filtros(rut, perfil))
            if perfil and not automatica:
                informar("Tu solicitud queda pendiente de aprobación del administrador.")
                return
            if automatica and restan == 0 and vuelta % 10 == 0:
                if await asyncio.to_thread(nube.autoactivar, rut):
                    break
            if automatica:
                informar("Si el administrador no responde, tu cuenta se activará sola." if restan
                         else "Activando tu cuenta…",
                         f"{restan // 60}:{restan % 60:02d}" if restan else "")
            await asyncio.sleep(1)
            restan, vuelta = max(restan - 1, 0), vuelta + 1
        if abierto["si"]:
            cerrar()
            al_activar(rut, clave)

    page.show_dialog(dialogo)
    page.run_task(esperar)
