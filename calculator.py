"""Cálculo de ingresos por pedido y retención SII por fecha.

Las tarifas estándar y la tabla de retenciones SII se guardan en la base de datos
y solo el administrador puede cambiarlas.
Cada usuario puede ajustar sus propias tarifas de Driver y Shopper (tarifas personales).
Los valores de abajo son los iniciales / de respaldo.
"""
from decimal import Decimal, ROUND_HALF_UP

TARIFAS_POR_DEFECTO = {
    # base = monto fijo por pedido; unidad = valor por SKU (Picking) o por artículo/unidad (Driver, Shopper)
    "Picking": {"base": 1300.0, "unidad": 80.0},
    "Driver": {"base": 1850.0, "unidad": 38.0},
    "Shopper": {"base": 3600.0, "unidad": 38.0},
}

TARIFA_KM_IDA_DEFECTO = 117.0
TARIFA_KM_VUELTA_DEFECTO = 117.0

# Retenciones SII históricas / por defecto (lista ordenada por fecha ascendente)
RETENCIONES_POR_DEFECTO = [
    {"desde": "2000-01-01", "tasa": 0.1525},  # Hasta 31/12/2026: 15,25 %
    {"desde": "2027-01-01", "tasa": 0.16},    # Desde 01/01/2027: 16 % (ajustable por admin)
]

# Constante de respaldo (compatibilidad)
TASA_RETENCION_SII = Decimal("0.16")


def calcular_ingreso(
    tipo_pedido: str,
    skus: int,
    articulos: int,
    tarifas: dict | None = None,
    km_recorridos: float = 0.0,
    tarifa_km_ida: float = TARIFA_KM_IDA_DEFECTO,
    tarifa_km_vuelta: float = TARIFA_KM_VUELTA_DEFECTO,
    km_ida: float | None = None,
    km_vuelta: float | None = None,
) -> float:
    """
    Ingreso según la modalidad:
    - Picking: base + (valor por SKU * cantidad de SKUs). No aplica adicional por km.
    - Driver:  base + (valor por artículo * cantidad de artículos) + (km_ida * t_ida + km_vuelta * t_vuelta)
    - Shopper: base + (valor por unidad * cantidad de artículos/unidades) + (km_ida * t_ida + km_vuelta * t_vuelta)
    Si km_ida y km_vuelta no se especifican, usa km_recorridos para ambos tramos (compatibilidad).
    """
    tarifas = tarifas or TARIFAS_POR_DEFECTO
    tipo = (tipo_pedido or "").strip().capitalize()
    t = tarifas.get(tipo)
    if not t:
        return 0.0
    cantidad = skus if tipo == "Picking" else articulos
    monto_base = float(t["base"]) + float(t["unidad"]) * cantidad

    if tipo in ("Driver", "Shopper"):
        if km_ida is not None or km_vuelta is not None:
            ki = max(0.0, float(km_ida or 0.0))
            kv = max(0.0, float(km_vuelta or 0.0))
            if ki > 0 or kv > 0:
                return monto_base + (ki * float(tarifa_km_ida)) + (kv * float(tarifa_km_vuelta))
        elif float(km_recorridos or 0.0) > 0:
            adicional_km = float(km_recorridos) * (float(tarifa_km_ida) + float(tarifa_km_vuelta))
            return monto_base + adicional_km

    return monto_base


def tasa_retencion_para_fecha(fecha: str, tramos: list[dict] | None = None) -> Decimal:
    """Devuelve la tasa decimal vigente para una fecha 'AAAA-MM-DD'."""
    lista = tramos if tramos else RETENCIONES_POR_DEFECTO
    ordenadas = sorted(lista, key=lambda x: str(x.get("desde", "2000-01-01")))
    f_str = str(fecha or "").strip()[:10]
    if not f_str:
        return Decimal(str(ordenadas[-1]["tasa"]))
    tasa_aplicada = Decimal(str(ordenadas[0]["tasa"]))
    for tramo in ordenadas:
        if f_str >= str(tramo.get("desde", "2000-01-01")):
            tasa_aplicada = Decimal(str(tramo["tasa"]))
        else:
            break
    return tasa_aplicada


def formatear_porcentaje(tasa) -> str:
    """Convierte 0.1525 -> '15,25' y 0.16 -> '16'."""
    pct = f"{float(tasa) * 100:.2f}".rstrip("0").rstrip(".")
    return pct.replace(".", ",")


def calcular_liquido(bruto, tasa: Decimal | float | None = None, fecha: str | None = None, tramos: list[dict] | None = None) -> tuple[int, int]:
    """Devuelve (retencion, liquido) en pesos enteros a partir del monto bruto."""
    if tasa is not None:
        tasa_dec = Decimal(str(tasa))
    elif fecha is not None:
        tasa_dec = tasa_retencion_para_fecha(fecha, tramos)
    else:
        tasa_dec = TASA_RETENCION_SII
    bruto_dec = Decimal(str(bruto or 0))
    retencion = int((bruto_dec * tasa_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    liquido = int(bruto_dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP)) - retencion
    return retencion, liquido


def calcular_retenciones_por_registros(registros, tramos: list[dict] | None = None) -> tuple[list[dict], int, int]:
    """
    Agrupa los ingresos por tasa de retención según la fecha de cada pedido.
    registros: filas con fecha en índice 1 e ingreso en índice 6.
    Devuelve: (detalle_por_tasa, retencion_total, liquido_total)
    donde cada elemento de detalle_por_tasa es:
    {"tasa": Decimal, "pct_txt": str, "bruto": float, "retencion": int}
    """
    agrupado: dict[Decimal, float] = {}
    for fila in registros or []:
        fecha_f = str(fila[1]) if len(fila) > 1 else ""
        ingreso_f = float(fila[6] or 0.0) if len(fila) > 6 else 0.0
        tasa = tasa_retencion_para_fecha(fecha_f, tramos)
        agrupado[tasa] = agrupado.get(tasa, 0.0) + ingreso_f

    detalle = []
    retencion_total = 0
    bruto_total = Decimal("0")
    for tasa in sorted(agrupado.keys()):
        bruto_t = agrupado[tasa]
        bruto_dec = Decimal(str(bruto_t))
        ret_t = int((bruto_dec * tasa).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        bruto_total += bruto_dec
        retencion_total += ret_t
        detalle.append({
            "tasa": tasa,
            "pct_txt": formatear_porcentaje(tasa),
            "bruto": bruto_t,
            "retencion": ret_t,
        })

    liquido_total = int(bruto_total.quantize(Decimal("1"), rounding=ROUND_HALF_UP)) - retencion_total
    return detalle, retencion_total, liquido_total
