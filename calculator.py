"""Cálculo de ingresos por pedido.

Las tarifas vigentes se guardan en la base de datos y solo el administrador puede
verlas y cambiarlas desde la app. Los valores de abajo son los iniciales / de respaldo.
"""

TARIFAS_POR_DEFECTO = {
    # base = monto fijo por pedido; unidad = valor por SKU (Picking) o por artículo/unidad (Driver, Shopper)
    "Picking": {"base": 1300.0, "unidad": 80.0},
    "Driver": {"base": 1850.0, "unidad": 38.0},
    "Shopper": {"base": 3600.0, "unidad": 38.0},
}

TARIFA_KM_IDA_DEFECTO = 117.0
TARIFA_KM_VUELTA_DEFECTO = 117.0


def calcular_ingreso(
    tipo_pedido: str,
    skus: int,
    articulos: int,
    tarifas: dict | None = None,
    km_recorridos: float = 0.0,
    tarifa_km_ida: float = TARIFA_KM_IDA_DEFECTO,
    tarifa_km_vuelta: float = TARIFA_KM_VUELTA_DEFECTO,
) -> float:
    """
    Ingreso según la modalidad:
    - Picking: base + (valor por SKU * cantidad de SKUs). No aplica adicional por km.
    - Driver:  base + (valor por artículo * cantidad de artículos) + (km * (ida + vuelta))
    - Shopper: base + (valor por unidad * cantidad de artículos/unidades) + (km * (ida + vuelta))
    """
    tarifas = tarifas or TARIFAS_POR_DEFECTO
    tipo = (tipo_pedido or "").strip().capitalize()
    t = tarifas.get(tipo)
    if not t:
        return 0.0
    cantidad = skus if tipo == "Picking" else articulos
    monto_base = float(t["base"]) + float(t["unidad"]) * cantidad

    if tipo in ("Driver", "Shopper") and float(km_recorridos or 0.0) > 0:
        adicional_km = float(km_recorridos) * (float(tarifa_km_ida) + float(tarifa_km_vuelta))
        return monto_base + adicional_km

    return monto_base