import io
import json
import os
import re
import urllib.error
import urllib.request

try:
    from PIL import Image, ImageEnhance, ImageOps
except ImportError:
    Image = None
    ImageEnhance = None
    ImageOps = None

# Clave por defecto de OCR.space (plan gratuito de prueba; puedes reemplazarla por tu propia API key o variable de entorno OCR_SPACE_API_KEY)
OCR_SPACE_API_KEY_DEFECTO = os.environ.get("OCR_SPACE_API_KEY", "helloworld")
OCR_SPACE_ENDPOINT = "https://api.ocr.space/parse/image"


def preparar_imagen_boleta(ruta_o_bytes, max_bytes: int = 900_000) -> bytes:
    """
    Optimiza una captura de pantalla o foto de boleta para OCR:
    - Corrige orientación EXIF
    - Convierte a escala de grises y mejora contraste/nitidez del texto térmico
    - Ajusta dimensiones y compresión JPEG para cumplir límites de API (< 1 MB)
    """
    if isinstance(ruta_o_bytes, (bytes, bytearray, memoryview)):
        raw = bytes(ruta_o_bytes)
    else:
        with open(ruta_o_bytes, "rb") as f:
            raw = f.read()

    if Image is None:
        return raw

    img = Image.open(io.BytesIO(raw))
    img = ImageOps.exif_transpose(img).convert("L")

    w, h = img.size
    # Asegurar ancho mínimo legible para boletas angostas sin exceder altura excesiva
    if w < 900:
        escala = 1100.0 / max(1, w)
        nuevo_w = int(round(w * escala))
        nuevo_h = int(round(h * escala))
        if nuevo_h <= 3200:
            img = img.resize((nuevo_w, nuevo_h), Image.Resampling.LANCZOS)
    elif max(w, h) > 2600:
        escala = 2600.0 / max(w, h)
        img = img.resize((int(round(w * escala)), int(round(h * escala))), Image.Resampling.LANCZOS)

    img = ImageOps.autocontrast(img, cutoff=1)
    if ImageEnhance is not None:
        img = ImageEnhance.Contrast(img).enhance(1.35)
        img = ImageEnhance.Sharpness(img).enhance(1.25)

    for calidad in (88, 78, 68, 55):
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=calidad, optimize=True)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            return data

    # Reducción adicional si la captura es extremadamente larga
    w2, h2 = img.size
    img_small = img.resize((max(600, int(w2 * 0.75)), max(800, int(h2 * 0.75))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img_small.save(buf, format="JPEG", quality=70, optimize=True)
    return buf.getvalue()


def ocr_imagen_boleta(ruta_o_bytes, api_key: str | None = None, timeout: int = 20) -> tuple[bool, str]:
    """
    Envía la imagen preparada a OCR.space usando solo librería estándar (urllib)
    para evitar dependencias pesadas en el APK Android.
    Devuelve (ok, texto_o_error).
    """
    clave = (api_key or OCR_SPACE_API_KEY_DEFECTO or "").strip()
    if not clave:
        return False, "No hay API key configurada para OCR."

    try:
        img_bytes = preparar_imagen_boleta(ruta_o_bytes)
    except Exception as ex:
        return False, f"No se pudo leer la imagen de la boleta: {ex}"

    boundary = "----ControlPickingOCRBoundary7MA4YWxkTrZu0gW"
    campos = {
        "language": "spa",
        "isOverlayRequired": "false",
        "detectOrientation": "true",
        "scale": "true",
        "isTable": "true",
        "OCREngine": "2",
    }

    cuerpo = bytearray()
    for nombre, valor in campos.items():
        cuerpo.extend(f"--{boundary}\r\n".encode("utf-8"))
        cuerpo.extend(f'Content-Disposition: form-data; name="{nombre}"\r\n\r\n'.encode("utf-8"))
        cuerpo.extend(f"{valor}\r\n".encode("utf-8"))

    cuerpo.extend(f"--{boundary}\r\n".encode("utf-8"))
    cuerpo.extend(
        b'Content-Disposition: form-data; name="file"; filename="boleta.jpg"\r\n'
        b"Content-Type: image/jpeg\r\n\r\n"
    )
    cuerpo.extend(img_bytes)
    cuerpo.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    req = urllib.request.Request(
        OCR_SPACE_ENDPOINT,
        data=bytes(cuerpo),
        headers={
            "apikey": clave,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "ControlPickingApp/1.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as ex:
        return False, f"Error HTTP del servicio OCR ({ex.code})."
    except urllib.error.URLError:
        return False, "Sin conexión a internet para leer la boleta. Puedes ingresarla manualmente."
    except Exception as ex:
        return False, f"Error al consultar OCR: {ex}"

    if data.get("IsErroredOnProcessing"):
        err_msg = data.get("ErrorMessage") or data.get("ErrorDetails") or "Error al procesar la imagen."
        if isinstance(err_msg, list):
            err_msg = "; ".join(str(x) for x in err_msg)
        return False, str(err_msg)

    resultados = data.get("ParsedResults") or []
    textos = [r.get("ParsedText", "") for r in resultados if r.get("ParsedText")]
    texto_completo = "\n".join(textos).strip()
    if not texto_completo:
        return False, "No se detectó texto legible en la boleta."

    return True, texto_completo


def extraer_datos_boleta(texto_ocr: str) -> dict:
    """
    Extrae SG, cantidad de SKUs y cantidad total de artículos desde el texto OCR
    de una boleta electrónica (Lider / Express de Lider).
    """
    texto = texto_ocr or ""
    # Normalizar confusiones frecuentes de OCR en etiquetas clave
    texto_norm = (
        texto.replace("C0DIGO", "CODIGO")
        .replace("CÓDIGO", "CODIGO")
        .replace("ARTÍCULOS", "ARTICULOS")
        .replace("ARTICUL0S", "ARTICULOS")
    )

    # 1. Número de SG (ej: SG: 6000001417349280000)
    sg = ""
    for patron_sg in (
        r"\bS\s*G\s*[:;\-]?\s*(\d{10,25})",
        r"\b(6\d{15,22})\b",
    ):
        m_sg = re.search(patron_sg, texto_norm, re.IGNORECASE)
        if m_sg:
            sg = re.sub(r"\D", "", m_sg.group(1))
            break

    # 2. Cantidad total de artículos (ej: TOTAL ARTICULOS = 36)
    articulos = 0
    m_arts = re.search(
        r"TOTAL\s+ART[I1L]CULOS\s*[=:\-]?\s*(\d+)",
        texto_norm,
        re.IGNORECASE,
    )
    if m_arts:
        articulos = int(m_arts.group(1))

    # 3. Cantidad de SKUs distintos
    # Método A: líneas CODIGO: 07802920011035
    codigos = re.findall(r"C[O0]D[I1]G[O0]\s*[:;\-]?\s*(\d{8,14})", texto_norm, re.IGNORECASE)

    # Método B: líneas de cantidad por ítem (ej: "9.0X 370 YOG ORI CHI" o "1.0X 2.570 MANTEQUILLA")
    lineas_cant = re.findall(
        r"(?m)^\s*(\d+)(?:[.,]\d+)?\s*[Xx\*]\s+\d",
        texto_norm,
    )

    if codigos:
        # Preservar conteo de líneas de producto; si OCR leyó códigos duplicados por error, usar el mayor confiable
        skus = len(codigos) if len(codigos) == len(set(codigos)) else max(len(set(codigos)), len(lineas_cant))
    else:
        skus = len(lineas_cant)

    # Respaldo si no se leyó "TOTAL ARTICULOS = XX" pero sí las líneas de cantidad
    if articulos == 0 and lineas_cant:
        articulos = sum(int(c) for c in lineas_cant)

    # 4. Fecha de emisión opcional (DD-MM-AAAA -> AAAA-MM-DD)
    fecha_boleta = ""
    m_fecha = re.search(r"FECHA\s+EMISI[O0]N\s*[:;\-]?\s*(\d{2})[-/](\d{2})[-/](\d{4})", texto_norm, re.IGNORECASE)
    if m_fecha:
        dd, mm, yyyy = m_fecha.groups()
        fecha_boleta = f"{yyyy}-{mm}-{dd}"

    # 5. Hora de emisión (HH:MM)
    hora_boleta = ""
    m_hora = (
        # "HORA: 11:15" (tolera H0RA y separadores . o :)
        re.search(r"\bH[O0]RA\s*[:;\-]?\s*(\d{1,2})\s*[:.]\s*(\d{2})", texto_norm, re.IGNORECASE)
        # Respaldo: línea del pie "05.12.26 11:15 AC-00"
        or re.search(r"\b\d{2}\.\d{2}\.\d{2}\s+(\d{1,2})\s*[:.]\s*(\d{2})\b", texto_norm)
    )
    if m_hora:
        hh, mi = int(m_hora.group(1)), int(m_hora.group(2))
        if hh < 24 and mi < 60:
            hora_boleta = f"{hh:02d}:{mi:02d}"

    return {
        "sg": sg,
        "skus": skus,
        "articulos": articulos,
        "fecha": fecha_boleta,
        "hora": hora_boleta,
    }


def analizar_imagen_boleta(ruta_o_bytes, api_key: str | None = None) -> tuple[bool, dict | str]:
    """
    Flujo completo: procesa la imagen de la boleta con OCR y devuelve
    (True, {'sg': ..., 'skus': ..., 'articulos': ..., 'fecha': ..., 'hora': ..., 'texto_crudo': ...})
    o (False, mensaje_error).
    """
    ok, resultado = ocr_imagen_boleta(ruta_o_bytes, api_key=api_key)
    if not ok:
        return False, resultado

    datos = extraer_datos_boleta(resultado)
    datos["texto_crudo"] = resultado

    if not datos["sg"] and datos["skus"] == 0 and datos["articulos"] == 0:
        return False, "No se encontraron datos de SG, SKUs ni artículos en la captura. Puedes ingresarlos manualmente."

    return True, datos
