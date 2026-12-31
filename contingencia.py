"""Gestión de contingencia: el administrador consulta (solo lectura) los pedidos de un usuario."""
import asyncio
import unicodedata
from datetime import date, datetime, timedelta

import flet as ft

NOCHE, AZUL, GRIS = "#0B1B4D", "#0066FF", "#64748B"
MODOS = {"Picking": ("Picker", "#0088A8", ft.Icons.INVENTORY_2_ROUNDED),
         "Driver": ("Driver", "#7C3AED", ft.Icons.LOCAL_SHIPPING_ROUNDED),
         "Shopper": ("Shopper", "#D6157A", ft.Icons.SHOPPING_CART_ROUNDED)}
PERIODOS = ("Hoy", "Semana", "Mes", "Mes anterior", "Rango")


def _simple(texto):
    """Sin tildes ni mayúsculas, para comparar nombres."""
    normal = unicodedata.normalize("NFD", str(texto or "").casefold())
    return "".join(c for c in normal if not unicodedata.combining(c))


def _pesos(valor):
    return f"$ {valor or 0:,.0f}".replace(",", ".")


def _hora(valor):
    """HH:MM de la gestión; 00:00 si el pedido no la tiene."""
    for formato in ("%H:%M", "%H:%M:%S"):
        try:
            return f"{datetime.strptime(str(valor or '').strip(), formato):%H:%M}"
        except ValueError:
            pass
    return "00:00"


def _fechas(periodo):
    hoy = date.today()
    if periodo == "Semana":
        return hoy - timedelta(days=hoy.weekday()), hoy
    if periodo == "Mes":
        return hoy.replace(day=1), hoy
    if periodo == "Mes anterior":
        fin = hoy.replace(day=1) - timedelta(days=1)
        return fin.replace(day=1), fin
    return hoy, hoy


def _etiqueta(tipo):
    nombre, color, icono = MODOS.get(str(tipo).capitalize(), MODOS["Picking"])
    return ft.Container(
        bgcolor=color, border_radius=10, padding=6,
        content=ft.Row([ft.Icon(icono, size=14, color="white"),
                        ft.Text(nombre, size=12, weight=ft.FontWeight.BOLD, color="white")],
                       spacing=4, tight=True))


def _tarjeta(contenido, **extra):
    return ft.Container(content=contenido, bgcolor="#ffffff", border_radius=14, padding=12, **extra)


def crear_panel_contingencia(page, db, cloud, admin_id, conectar_nube):
    """Devuelve (panel, reiniciar). conectar_nube() deja la nube autenticada como administrador."""
    estado = {"usuario": None, "periodo": "Hoy", "aviso": ""}
    cuerpo = ft.Column(spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    buscador = ft.TextField(label="Nombre del usuario", prefix_icon=ft.Icons.SEARCH_ROUNDED,
                            border_radius=12, on_change=lambda e: listar())
    desde = ft.TextField(label="Desde (DD-MM-AAAA)", expand=True)
    hasta = ft.TextField(label="Hasta (DD-MM-AAAA)", expand=True)

    def usuarios():
        # La base de datos entrega la lista solo si quien consulta es administrador
        return [u for u in db.listar_usuarios(admin_id) if u["id"] != admin_id]

    def pedidos(usuario, inicio="0000-01-01", fin="9999-12-31"):
        return db.obtener_pedidos_por_rango(inicio, fin, usuario["id"])

    def listar():
        texto = _simple(buscador.value).strip()
        if not texto:
            cuerpo.controls = [ft.Text("Escribe parte del nombre.", color=GRIS)]
        else:
            hallados = [u for u in usuarios() if texto in _simple(u["nombre"])]
            cuerpo.controls = [ft.Text(f"{len(hallados)} coincidencias", size=12, color=GRIS)]
            for u in hallados[:20]:
                tipos = sorted({str(p[3]).capitalize() for p in pedidos(u)})
                cuerpo.controls.append(_tarjeta(
                    ft.Row([
                        ft.Column([ft.Text(u["nombre"], weight=ft.FontWeight.BOLD, color=NOCHE),
                                   ft.Text(f"RUT {u['rut']}", size=12, color=GRIS),
                                   ft.Row([_etiqueta(t) for t in tipos], spacing=4)],
                                  spacing=3, expand=True),
                        ft.Icon(ft.Icons.CHEVRON_RIGHT_ROUNDED, color=GRIS)]),
                    ink=True, on_click=lambda e, u=u: elegir(u)))
        page.update()

    def elegir(usuario):
        estado.update(usuario=usuario, periodo="Hoy", aviso="Actualizando desde la nube…")
        buscador.visible = False
        mostrar()
        page.run_task(descargar, usuario)

    async def descargar(usuario):
        def traer():
            if not cloud.configurado:
                return None
            conectar_nube()
            return cloud.descargar_pedidos(usuario["rut"]) if cloud.id_token else None

        try:
            remotos = await asyncio.to_thread(traer)
            if remotos == []:
                aviso = "Este usuario aún no tiene pedidos en la nube."
            elif remotos:
                db.importar_desde_nube(usuario["id"], remotos)
                aviso = f"Actualizado desde la nube a las {datetime.now():%H:%M}"
            else:
                aviso = "Sin acceso a la nube (conexión o permisos). Ves lo guardado en este teléfono."
        except Exception:
            aviso = "No se pudo consultar la nube. Ves lo guardado en este teléfono."
        if estado["usuario"] and estado["usuario"]["id"] == usuario["id"]:
            estado["aviso"] = aviso
            mostrar()

    def cambiar_periodo(periodo):
        estado["periodo"] = periodo
        mostrar()

    def mostrar():
        usuario, periodo = estado["usuario"], estado["periodo"]
        if usuario is None or not any(u["id"] == usuario["id"] for u in usuarios()):
            return
        cabecera = _tarjeta(ft.Row([
            ft.Column([ft.Text(usuario["nombre"], weight=ft.FontWeight.BOLD, color=NOCHE),
                       ft.Text(f"RUT {usuario['rut']} · Solo lectura", size=12, color=GRIS)],
                      spacing=2, expand=True),
            ft.TextButton("Cambiar", on_click=lambda e: reiniciar())]))
        filtros = ft.Row(
            [ft.Button(content=p, bgcolor=AZUL if p == periodo else "#ffffff",
                       color="white" if p == periodo else NOCHE,
                       on_click=lambda e, p=p: cambiar_periodo(p)) for p in PERIODOS],
            wrap=True, spacing=6, run_spacing=6)
        cuerpo.controls = [cabecera, filtros]
        try:
            if periodo == "Rango":
                cuerpo.controls += [ft.Row([desde, hasta], spacing=8),
                                    ft.Button(content="Ver rango", on_click=lambda e: mostrar())]
                inicio, fin = (datetime.strptime((c.value or "").strip(), "%d-%m-%Y").date()
                               for c in (desde, hasta))
            else:
                inicio, fin = _fechas(periodo)
        except ValueError:
            cuerpo.controls.append(ft.Text("Indica ambas fechas como DD-MM-AAAA.", color=GRIS))
            page.update()
            return

        filas = pedidos(usuario, inicio.isoformat(), fin.isoformat())
        cuerpo.controls.append(ft.Container(
            bgcolor=NOCHE, border_radius=16, padding=14,
            content=ft.Column([
                ft.Text(f"Ingreso · {periodo}", size=12, color="#CBD5E1"),
                ft.Text(_pesos(sum(p[6] or 0 for p in filas)), size=28,
                        weight=ft.FontWeight.BOLD, color="white"),
                ft.Text(f"{len(filas)} pedidos", size=12, color="#CBD5E1")], spacing=2)))
        resumen = []
        for tipo, (nombre, color, _) in MODOS.items():
            del_tipo = [p for p in filas if str(p[3]).capitalize() == tipo]
            resumen.append(ft.Container(
                expand=True, border=ft.Border.all(2, color), border_radius=12, padding=8,
                bgcolor="#ffffff",
                content=ft.Column([ft.Text(nombre, weight=ft.FontWeight.BOLD, color=color),
                                   ft.Text(f"{len(del_tipo)} ped.", size=12, color=color),
                                   ft.Text(_pesos(sum(p[6] or 0 for p in del_tipo)), size=12, color=color)],
                                  spacing=1, horizontal_alignment=ft.CrossAxisAlignment.CENTER)))
        cuerpo.controls += [ft.Row(resumen, spacing=6),
                            ft.Text(estado["aviso"], size=12, color=GRIS)]
        for _, fecha, sg, tipo, skus, arts, ingreso, km, _sync, hora in filas[:200]:
            detalle = f"{fecha} {_hora(hora)} · {skus} SKU · {arts} art." + (f" · {km:g} km" if km else "")
            cuerpo.controls.append(_tarjeta(ft.Column([
                ft.Text(f"SG {sg}", size=12, weight=ft.FontWeight.BOLD, color=NOCHE),
                ft.Row([_etiqueta(tipo), ft.Text(_pesos(ingreso), weight=ft.FontWeight.BOLD, color=NOCHE)],
                       alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                ft.Text(detalle, size=12, color=GRIS)], spacing=4)))
        if len(filas) > 200:
            cuerpo.controls.append(ft.Text("Se muestran los 200 más recientes.", color=GRIS))
        page.update()

    def reiniciar():
        estado["usuario"] = None
        buscador.value, buscador.visible = "", True
        listar()

    panel = ft.Column(
        [ft.Text("Gestión de contingencia", size=18, weight=ft.FontWeight.BOLD, color=NOCHE),
         buscador, cuerpo],
        spacing=10, visible=False, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    return panel, reiniciar
