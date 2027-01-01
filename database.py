import os
import sqlite3
import hmac
import math
from datetime import datetime, timedelta

from seguridad import (
    normalizar_rut,
    validar_rut,
    validar_id_boosmap,
    hash_clave,
    carpetas_de_datos,
    carpeta_destino,
)
from calculator import (
    TARIFAS_POR_DEFECTO,
    TARIFA_KM_IDA_DEFECTO,
    TARIFA_KM_VUELTA_DEFECTO,
    RETENCIONES_POR_DEFECTO,
    calcular_ingreso,
)

MAX_INTENTOS = 5          # intentos fallidos antes de bloquear
MINUTOS_BLOQUEO = 15      # duración del bloqueo
NOMBRE_BD = "picking_tracker.db"
TIPOS_TARIFA_USUARIO = ("Driver", "Shopper")   # modalidades que cada usuario puede ajustar
MONTO_MAXIMO = 1_000_000

BASE_RUTA_DEFECTO = {
    "direccion": "Lider Express, El Rodeo 12850, Lo Barnechea",
    "lat": -33.3563,
    "lon": -70.5173,
}


def _contenido(ruta):
    """Cantidad de filas (usuarios + pedidos) de una base; sirve para elegir la que tiene datos."""
    try:
        conn = sqlite3.connect(str(ruta))
        try:
            total = 0
            for tabla in ("usuarios", "pedidos"):
                try:
                    total += conn.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]
                except sqlite3.Error:
                    pass
            return total
        finally:
            conn.close()
    except sqlite3.Error:
        return -1


def elegir_base(nombre=NOMBRE_BD):
    """Usa la base que ya existe (la de `flet run`, la de la carpeta del código o la de Flet en el móvil)."""
    existentes = [c / nombre for c in carpetas_de_datos() if (c / nombre).is_file()]
    if not existentes:
        destino = carpeta_destino()
        destino.mkdir(parents=True, exist_ok=True)
        return str(destino / nombre)
    return str(max(existentes, key=_contenido))


class DatabaseManager:
    def __init__(self, db_name=None):
        if db_name is None:
            db_name = elegir_base()
        self.db_name = db_name
        self.crear_tabla()
        self._admin_desde_entorno()

    def conectar(self):
        return sqlite3.connect(self.db_name, timeout=10)

    # ------------------------------------------------------------------ esquema
    def crear_tabla(self):
        with self.conectar() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS usuarios (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    rut TEXT NOT NULL UNIQUE,
                    nombre TEXT NOT NULL,
                    correo TEXT,
                    clave_hash TEXT NOT NULL UNIQUE,
                    rol TEXT NOT NULL DEFAULT 'usuario',
                    activo INTEGER NOT NULL DEFAULT 0,
                    creado TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS intentos_login (
                    rut TEXT PRIMARY KEY,
                    fallos INTEGER NOT NULL DEFAULT 0,
                    bloqueado_hasta TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS pedidos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fecha TEXT,
                    sg TEXT,
                    tipo TEXT,
                    skus INTEGER,
                    articulos INTEGER,
                    ingreso REAL,
                    usuario_id INTEGER,
                    sincronizado INTEGER NOT NULL DEFAULT 0,
                    km_recorridos REAL NOT NULL DEFAULT 0,
                    km_ida REAL NOT NULL DEFAULT 0,
                    km_vuelta REAL NOT NULL DEFAULT 0,
                    hora TEXT NOT NULL DEFAULT ''
                )
            """)
            # Migraciones seguras para bases existentes
            columnas = [fila[1] for fila in conn.execute("PRAGMA table_info(pedidos)")]
            if "hora" not in columnas:
                conn.execute("ALTER TABLE pedidos ADD COLUMN hora TEXT NOT NULL DEFAULT ''")
            if "usuario_id" not in columnas:
                conn.execute("ALTER TABLE pedidos ADD COLUMN usuario_id INTEGER")
            if "sincronizado" not in columnas:
                conn.execute("ALTER TABLE pedidos ADD COLUMN sincronizado INTEGER NOT NULL DEFAULT 0")
            if "km_recorridos" not in columnas:
                conn.execute("ALTER TABLE pedidos ADD COLUMN km_recorridos REAL NOT NULL DEFAULT 0")
            if "km_ida" not in columnas:
                conn.execute("ALTER TABLE pedidos ADD COLUMN km_ida REAL NOT NULL DEFAULT 0")
            if "km_vuelta" not in columnas:
                conn.execute("ALTER TABLE pedidos ADD COLUMN km_vuelta REAL NOT NULL DEFAULT 0")
            try:
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_usuarios_clave ON usuarios(clave_hash)")
            except sqlite3.IntegrityError:
                pass
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pedidos_usuario_fecha ON pedidos(usuario_id, fecha)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pedidos_usuario_sg ON pedidos(usuario_id, sg)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS boletas (
                    pedido_id INTEGER PRIMARY KEY,
                    usuario_id INTEGER NOT NULL,
                    imagen BLOB NOT NULL,
                    creada TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_borrar_boleta AFTER DELETE ON pedidos
                BEGIN DELETE FROM boletas WHERE pedido_id = OLD.id; END
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sesion_local (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    rut TEXT NOT NULL,
                    clave TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tarifas (
                    tipo TEXT PRIMARY KEY,
                    base REAL NOT NULL,
                    unidad REAL NOT NULL
                )
            """)
            for tipo, t in TARIFAS_POR_DEFECTO.items():
                conn.execute(
                    "INSERT OR IGNORE INTO tarifas (tipo, base, unidad) VALUES (?, ?, ?)",
                    (tipo, t["base"], t["unidad"]),
                )
            conn.execute(
                "INSERT OR IGNORE INTO tarifas (tipo, base, unidad) VALUES ('Kilometro', ?, ?)",
                (TARIFA_KM_IDA_DEFECTO, TARIFA_KM_VUELTA_DEFECTO),
            )
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tarifas_usuario (
                    usuario_id INTEGER NOT NULL,
                    tipo TEXT NOT NULL,
                    base REAL NOT NULL,
                    unidad REAL NOT NULL,
                    PRIMARY KEY (usuario_id, tipo)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tarifas_usuario_estado (
                    usuario_id INTEGER PRIMARY KEY,
                    pendiente INTEGER NOT NULL DEFAULT 0
                )
            """)
            # Historial de retenciones SII por fecha de vigencia
            conn.execute("""
                CREATE TABLE IF NOT EXISTS retenciones_sii (
                    vigente_desde TEXT PRIMARY KEY,
                    tasa REAL NOT NULL
                )
            """)
            for r in RETENCIONES_POR_DEFECTO:
                conn.execute(
                    "INSERT OR IGNORE INTO retenciones_sii (vigente_desde, tasa) VALUES (?, ?)",
                    (r["desde"], float(r["tasa"])),
                )
            # Lugar de trabajo (punto de partida y retorno de la ruta) por usuario
            conn.execute("""
                CREATE TABLE IF NOT EXISTS base_ruta_usuario (
                    usuario_id INTEGER PRIMARY KEY,
                    direccion TEXT NOT NULL,
                    lat REAL NOT NULL,
                    lon REAL NOT NULL,
                    pendiente INTEGER NOT NULL DEFAULT 0
                )
            """)
            conn.commit()

    def _admin_desde_entorno(self):
        rut = os.environ.get("PICKING_ADMIN_RUT")
        clave = os.environ.get("PICKING_ADMIN_CLAVE")
        if rut and clave:
            self.crear_admin(
                rut,
                os.environ.get("PICKING_ADMIN_NOMBRE", "Administrador"),
                os.environ.get("PICKING_ADMIN_CORREO", ""),
                clave,
            )

    # ------------------------------------------------------------------ usuarios
    @staticmethod
    def _usuario(fila):
        if not fila:
            return None
        return {
            "id": fila[0],
            "rut": fila[1],
            "nombre": fila[2],
            "correo": fila[3],
            "rol": fila[4],
            "activo": bool(fila[5]),
        }

    def obtener_usuario(self, usuario_id):
        with self.conectar() as conn:
            fila = conn.execute(
                "SELECT id, rut, nombre, correo, rol, activo FROM usuarios WHERE id = ?",
                (usuario_id,),
            ).fetchone()
            return self._usuario(fila)

    def obtener_usuario_por_rut(self, rut):
        rut = normalizar_rut(rut)
        with self.conectar() as conn:
            fila = conn.execute(
                "SELECT id, rut, nombre, correo, rol, activo FROM usuarios WHERE rut = ?",
                (rut,),
            ).fetchone()
            return self._usuario(fila)

    def registrar_usuario(self, rut, nombre, correo, id_boosmap):
        rut = normalizar_rut(rut)
        nombre = (nombre or "").strip()
        correo = (correo or "").strip() or None
        if not validar_rut(rut):
            return False, "RUT inválido."
        if not validar_id_boosmap(id_boosmap):
            return False, "El ID Boosmap debe tener exactamente 6 dígitos."
        if len(nombre) < 3:
            return False, "Ingresa tu nombre."
        try:
            with self.conectar() as conn:
                conn.execute(
                    "INSERT INTO usuarios (rut, nombre, correo, clave_hash, rol, activo, creado) "
                    "VALUES (?, ?, ?, ?, 'usuario', 0, ?)",
                    (rut, nombre, correo, hash_clave(id_boosmap), datetime.now().isoformat(timespec="seconds")),
                )
                conn.commit()
        except sqlite3.IntegrityError:
            return False, "No fue posible registrar: el RUT o el ID ya están en uso. Contacta al administrador."
        return True, "Solicitud enviada. Tu cuenta quedará disponible cuando el administrador la active."

    def crear_admin(self, rut, nombre, correo, clave):
        rut = normalizar_rut(rut)
        if not validar_rut(rut):
            return False, "RUT inválido."
        correo = (correo or "").strip() or None
        ahora = datetime.now().isoformat(timespec="seconds")
        try:
            with self.conectar() as conn:
                try:
                    cur = conn.execute(
                        "INSERT INTO usuarios (rut, nombre, correo, clave_hash, rol, activo, creado) "
                        "VALUES (?, ?, ?, ?, 'admin', 1, ?)",
                        (rut, nombre, correo, hash_clave(clave), ahora),
                    )
                    admin_id = cur.lastrowid
                except sqlite3.IntegrityError:
                    conn.execute(
                        "UPDATE usuarios SET nombre=?, correo=?, clave_hash=?, rol='admin', activo=1 WHERE rut=?",
                        (nombre, correo, hash_clave(clave), rut),
                    )
                    admin_id = conn.execute("SELECT id FROM usuarios WHERE rut=?", (rut,)).fetchone()[0]
                huerfanos = conn.execute(
                    "UPDATE pedidos SET usuario_id = ? WHERE usuario_id IS NULL",
                    (admin_id,),
                ).rowcount
                conn.commit()
        except sqlite3.IntegrityError:
            return False, "Esa clave ya la usa otro usuario. Elige una distinta."
        return True, f"Administrador listo. Pedidos antiguos asignados: {huerfanos}."

    def sincronizar_usuario_nube(self, rut, nombre, correo, clave_plana=None, rol="usuario", activo=False):
        rut = normalizar_rut(rut)
        if not validar_rut(rut):
            return None
        correo = (correo or "").strip() or None
        activo_int = 1 if activo else 0
        with self.conectar() as conn:
            fila = conn.execute("SELECT id FROM usuarios WHERE rut = ?", (rut,)).fetchone()
            if fila:
                if clave_plana:
                    conn.execute(
                        "UPDATE usuarios SET nombre=?, correo=?, clave_hash=?, rol=?, activo=? WHERE rut=?",
                        (nombre, correo, hash_clave(clave_plana), rol, activo_int, rut),
                    )
                else:
                    conn.execute(
                        "UPDATE usuarios SET nombre=?, correo=?, rol=?, activo=? WHERE rut=?",
                        (nombre, correo, rol, activo_int, rut),
                    )
                conn.commit()
            else:
                clave_para_hash = clave_plana if clave_plana else f"pendiente_{rut}_{datetime.now().timestamp()}"
                conn.execute(
                    "INSERT INTO usuarios (rut, nombre, correo, clave_hash, rol, activo, creado) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        rut,
                        nombre,
                        correo,
                        hash_clave(clave_para_hash),
                        rol,
                        activo_int,
                        datetime.now().isoformat(timespec="seconds"),
                    ),
                )
                conn.commit()
        return self.obtener_usuario_por_rut(rut)

    def autenticar(self, rut, clave):
        rut = normalizar_rut(rut)
        if not validar_rut(rut) or not clave:
            return "credenciales", None
        ahora = datetime.now()
        with self.conectar() as conn:
            intento = conn.execute(
                "SELECT fallos, bloqueado_hasta FROM intentos_login WHERE rut = ?",
                (rut,),
            ).fetchone()
            if intento and intento[1]:
                hasta = datetime.fromisoformat(intento[1])
                if hasta > ahora:
                    return "bloqueado", int((hasta - ahora).total_seconds() // 60) + 1

            fila = conn.execute(
                "SELECT id, rut, nombre, correo, rol, activo, clave_hash FROM usuarios WHERE rut = ?",
                (rut,),
            ).fetchone()
            hash_ingresado = hash_clave(clave)
            correcto = fila is not None and hmac.compare_digest(fila[6], hash_ingresado)

            if not correcto:
                fallos = (intento[0] if intento else 0) + 1
                bloqueado = None
                if fallos >= MAX_INTENTOS:
                    bloqueado = (ahora + timedelta(minutes=MINUTOS_BLOQUEO)).isoformat()
                    fallos = 0
                conn.execute(
                    "INSERT INTO intentos_login (rut, fallos, bloqueado_hasta) VALUES (?, ?, ?) "
                    "ON CONFLICT(rut) DO UPDATE SET fallos = excluded.fallos, bloqueado_hasta = excluded.bloqueado_hasta",
                    (rut, fallos, bloqueado),
                )
                conn.commit()
                return "credenciales", None

            conn.execute("DELETE FROM intentos_login WHERE rut = ?", (rut,))
            conn.commit()
            if not fila[5]:
                return "inactivo", None
            return "ok", self._usuario(fila[:6])

    # ---------------------------------------------------- administración de usuarios
    def _es_admin_activo(self, conn, usuario_id):
        return (
            conn.execute(
                "SELECT 1 FROM usuarios WHERE id = ? AND rol = 'admin' AND activo = 1",
                (usuario_id,),
            ).fetchone()
            is not None
        )

    def listar_usuarios(self, solicitante_id):
        with self.conectar() as conn:
            if not self._es_admin_activo(conn, solicitante_id):
                return []
            filas = conn.execute(
                "SELECT id, rut, nombre, correo, rol, activo FROM usuarios ORDER BY activo ASC, creado DESC"
            ).fetchall()
            return [self._usuario(f) for f in filas]

    def cambiar_estado(self, solicitante_id, usuario_id, activo):
        with self.conectar() as conn:
            if not self._es_admin_activo(conn, solicitante_id):
                return False
            cur = conn.execute(
                "UPDATE usuarios SET activo = ? WHERE id = ? AND rol != 'admin'",
                (1 if activo else 0, usuario_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def rechazar_usuario(self, solicitante_id, usuario_id):
        with self.conectar() as conn:
            if not self._es_admin_activo(conn, solicitante_id):
                return False
            cur = conn.execute(
                "DELETE FROM usuarios WHERE id = ? AND activo = 0 AND rol != 'admin' "
                "AND NOT EXISTS (SELECT 1 FROM pedidos p WHERE p.usuario_id = usuarios.id)",
                (usuario_id,),
            )
            conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------ retenciones SII
    def obtener_retenciones(self):
        """Lista de tramos [{'desde': 'AAAA-MM-DD', 'tasa': float}, ...] ordenada por fecha."""
        with self.conectar() as conn:
            filas = conn.execute(
                "SELECT vigente_desde, tasa FROM retenciones_sii ORDER BY vigente_desde ASC"
            ).fetchall()
        if not filas:
            return [dict(r) for r in RETENCIONES_POR_DEFECTO]
        return [{"desde": f[0], "tasa": float(f[1])} for f in filas]

    def guardar_retencion(self, solicitante_id, vigente_desde, tasa_pct):
        """Agrega o actualiza un tramo de retención SII (solo admin). tasa_pct en porcentaje (ej: 16.0)."""
        desde = str(vigente_desde or "").strip()[:10]
        try:
            datetime.strptime(desde, "%Y-%m-%d")
        except ValueError:
            return False, "Fecha de vigencia inválida. Usa formato AAAA-MM-DD."
        try:
            pct = float(str(tasa_pct).replace(",", "."))
        except (TypeError, ValueError):
            return False, "Porcentaje de retención inválido."
        if not (0.0 <= pct <= 50.0):
            return False, "El porcentaje debe estar entre 0% y 50%."
        tasa_dec = round(pct / 100.0, 6)
        with self.conectar() as conn:
            if not self._es_admin_activo(conn, solicitante_id):
                return False, "Solo el administrador puede cambiar la retención SII."
            conn.execute(
                "INSERT INTO retenciones_sii (vigente_desde, tasa) VALUES (?, ?) "
                "ON CONFLICT(vigente_desde) DO UPDATE SET tasa = excluded.tasa",
                (desde, tasa_dec),
            )
            conn.commit()
        return True, f"Retención SII guardada: {pct:g}% vigente desde {desde}."

    def reemplazar_retenciones_nube(self, tramos):
        """Actualiza la tabla local con los tramos descargados de Firebase."""
        if not tramos:
            return False
        with self.conectar() as conn:
            for item in tramos:
                desde = str(item.get("desde", "")).strip()[:10]
                tasa = float(item.get("tasa", 0.0))
                if desde and 0.0 <= tasa <= 0.5:
                    conn.execute(
                        "INSERT INTO retenciones_sii (vigente_desde, tasa) VALUES (?, ?) "
                        "ON CONFLICT(vigente_desde) DO UPDATE SET tasa = excluded.tasa",
                        (desde, tasa),
                    )
            conn.commit()
        return True

    # ------------------------------------------------------------------ base ruta / lugar de trabajo
    def obtener_base_ruta(self, usuario_id):
        with self.conectar() as conn:
            fila = conn.execute(
                "SELECT direccion, lat, lon, pendiente FROM base_ruta_usuario WHERE usuario_id = ?",
                (usuario_id,),
            ).fetchone()
        if fila:
            return {
                "direccion": fila[0],
                "lat": float(fila[1]),
                "lon": float(fila[2]),
                "pendiente": bool(fila[3]),
            }
        return dict(BASE_RUTA_DEFECTO, pendiente=False)

    def guardar_base_ruta(self, usuario_id, direccion, lat, lon, pendiente=1):
        dir_limpia = str(direccion or "").strip()
        if not dir_limpia:
            return False, "La dirección del lugar de trabajo no puede estar vacía."
        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError):
            return False, "Coordenadas inválidas."
        with self.conectar() as conn:
            conn.execute(
                "INSERT INTO base_ruta_usuario (usuario_id, direccion, lat, lon, pendiente) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(usuario_id) DO UPDATE SET direccion = excluded.direccion, "
                "lat = excluded.lat, lon = excluded.lon, pendiente = excluded.pendiente",
                (usuario_id, dir_limpia, lat_f, lon_f, 1 if pendiente else 0),
            )
            conn.commit()
        return True, "Lugar de trabajo actualizado."

    def marcar_base_ruta_sincronizada(self, usuario_id):
        with self.conectar() as conn:
            conn.execute("UPDATE base_ruta_usuario SET pendiente = 0 WHERE usuario_id = ?", (usuario_id,))
            conn.commit()

    # ------------------------------------------------------------------ tarifas
    def obtener_tarifas(self, usuario_id=None):
        tarifas = {t: dict(v) for t, v in TARIFAS_POR_DEFECTO.items()}
        tarifas["Kilometro"] = {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO}
        with self.conectar() as conn:
            for tipo, base, unidad in conn.execute("SELECT tipo, base, unidad FROM tarifas"):
                if tipo in tarifas:
                    tarifas[tipo] = {"base": float(base), "unidad": float(unidad)}
            if usuario_id is not None:
                for tipo, base, unidad in conn.execute(
                    "SELECT tipo, base, unidad FROM tarifas_usuario WHERE usuario_id = ?", (usuario_id,)
                ):
                    if tipo in TIPOS_TARIFA_USUARIO:
                        tarifas[tipo] = {"base": float(base), "unidad": float(unidad)}
        return tarifas

    @staticmethod
    def _monto_valido(valor):
        return math.isfinite(valor) and 0 <= valor <= MONTO_MAXIMO

    def obtener_tarifas_usuario(self, usuario_id):
        with self.conectar() as conn:
            filas = conn.execute(
                "SELECT tipo, base, unidad FROM tarifas_usuario WHERE usuario_id = ?", (usuario_id,)
            ).fetchall()
        return {
            tipo: {"base": float(base), "unidad": float(unidad)}
            for tipo, base, unidad in filas
            if tipo in TIPOS_TARIFA_USUARIO
        }

    def guardar_tarifas_usuario(self, usuario_id, nuevas):
        limpias = {}
        for tipo, t in (nuevas or {}).items():
            if tipo not in TIPOS_TARIFA_USUARIO:
                return False, "Solo puedes ajustar las tarifas de Driver y Shopper."
            try:
                base, unidad = float(t["base"]), float(t["unidad"])
            except (KeyError, TypeError, ValueError):
                return False, f"Montos inválidos en {tipo}."
            if not (self._monto_valido(base) and self._monto_valido(unidad)):
                return False, f"Los montos de {tipo} deben estar entre 0 y 1.000.000."
            limpias[tipo] = (base, unidad)
        if not limpias:
            return False, "No hay tarifas para guardar."
        with self.conectar() as conn:
            activo = conn.execute(
                "SELECT 1 FROM usuarios WHERE id = ? AND activo = 1", (usuario_id,)
            ).fetchone()
            if not activo:
                return False, "Tu cuenta no está activa."
            for tipo, (base, unidad) in limpias.items():
                conn.execute(
                    "INSERT INTO tarifas_usuario (usuario_id, tipo, base, unidad) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(usuario_id, tipo) DO UPDATE SET base = excluded.base, unidad = excluded.unidad",
                    (usuario_id, tipo, base, unidad),
                )
            conn.execute(
                "INSERT INTO tarifas_usuario_estado (usuario_id, pendiente) VALUES (?, 1) "
                "ON CONFLICT(usuario_id) DO UPDATE SET pendiente = 1",
                (usuario_id,),
            )
            conn.commit()
        return True, "Tus tarifas fueron actualizadas."

    def restablecer_tarifas_usuario(self, usuario_id):
        with self.conectar() as conn:
            conn.execute("DELETE FROM tarifas_usuario WHERE usuario_id = ?", (usuario_id,))
            conn.execute(
                "INSERT INTO tarifas_usuario_estado (usuario_id, pendiente) VALUES (?, 1) "
                "ON CONFLICT(usuario_id) DO UPDATE SET pendiente = 1",
                (usuario_id,),
            )
            conn.commit()
        return True, "Tarifas restablecidas a las estándar."

    def tarifas_usuario_pendiente(self, usuario_id):
        with self.conectar() as conn:
            fila = conn.execute(
                "SELECT pendiente FROM tarifas_usuario_estado WHERE usuario_id = ?", (usuario_id,)
            ).fetchone()
        return bool(fila and fila[0])

    def marcar_tarifas_usuario_sincronizadas(self, usuario_id):
        with self.conectar() as conn:
            conn.execute(
                "INSERT INTO tarifas_usuario_estado (usuario_id, pendiente) VALUES (?, 0) "
                "ON CONFLICT(usuario_id) DO UPDATE SET pendiente = 0",
                (usuario_id,),
            )
            conn.commit()

    def reemplazar_tarifas_usuario(self, usuario_id, remotas):
        with self.conectar() as conn:
            fila = conn.execute(
                "SELECT pendiente FROM tarifas_usuario_estado WHERE usuario_id = ?", (usuario_id,)
            ).fetchone()
            if fila and fila[0]:
                return False
            conn.execute("DELETE FROM tarifas_usuario WHERE usuario_id = ?", (usuario_id,))
            for tipo, t in (remotas or {}).items():
                if tipo not in TIPOS_TARIFA_USUARIO:
                    continue
                try:
                    base, unidad = float(t["base"]), float(t["unidad"])
                except (KeyError, TypeError, ValueError):
                    continue
                if self._monto_valido(base) and self._monto_valido(unidad):
                    conn.execute(
                        "INSERT INTO tarifas_usuario (usuario_id, tipo, base, unidad) VALUES (?, ?, ?, ?)",
                        (usuario_id, tipo, base, unidad),
                    )
            conn.commit()
        return True

    def guardar_tarifas(self, solicitante_id, nuevas):
        permitidos = set(TARIFAS_POR_DEFECTO.keys()) | {"Kilometro"}
        limpias = {}
        for tipo, t in (nuevas or {}).items():
            if tipo not in permitidos:
                return False, f"Modalidad desconocida: {tipo}."
            try:
                base, unidad = float(t["base"]), float(t["unidad"])
            except (KeyError, TypeError, ValueError):
                return False, f"Montos inválidos en {tipo}."
            if (
                not (math.isfinite(base) and math.isfinite(unidad))
                or not (0 <= base <= 1_000_000)
                or not (0 <= unidad <= 1_000_000)
            ):
                return False, f"Los montos de {tipo} deben estar entre 0 y 1.000.000."
            limpias[tipo] = (base, unidad)
        if not limpias:
            return False, "No hay tarifas para guardar."
        with self.conectar() as conn:
            if not self._es_admin_activo(conn, solicitante_id):
                return False, "Solo el administrador puede cambiar las tarifas."
            for tipo, (base, unidad) in limpias.items():
                conn.execute(
                    "INSERT INTO tarifas (tipo, base, unidad) VALUES (?, ?, ?) "
                    "ON CONFLICT(tipo) DO UPDATE SET base = excluded.base, unidad = excluded.unidad",
                    (tipo, base, unidad),
                )
            conn.commit()
        return True, "Tarifas actualizadas."

    # ------------------------------------------------------------------ pedidos
    def verificar_sg_existente(self, sg, usuario_id):
        with self.conectar() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM pedidos WHERE sg = ? AND usuario_id = ?", (sg, usuario_id))
            return cursor.fetchone()[0] > 0

    def guardar_boleta(self, pedido_id, usuario_id, imagen):
        with self.conectar() as conn:
            conn.execute("INSERT OR REPLACE INTO boletas (pedido_id, usuario_id, imagen) VALUES (?, ?, ?)",
                         (pedido_id, usuario_id, sqlite3.Binary(imagen)))
            conn.commit()

    def obtener_boleta(self, pedido_id, usuario_id):
        with self.conectar() as conn:
            fila = conn.execute("SELECT imagen FROM boletas WHERE pedido_id = ? AND usuario_id = ?",
                                (pedido_id, usuario_id)).fetchone()
        return bytes(fila[0]) if fila else None

    def insertar_pedido(
        self, fecha, sg, tipo, skus, articulos, ingreso, usuario_id,
        sincronizado=0, km_recorridos=0.0, hora="", km_ida=0.0, km_vuelta=0.0
    ):
        tipo_cap = str(tipo).strip().capitalize()
        if tipo_cap == "Picking":
            km_val, ki_val, kv_val = 0.0, 0.0, 0.0
        else:
            ki_val = float(km_ida or 0.0)
            kv_val = float(km_vuelta or 0.0)
            km_val = round(ki_val + kv_val, 2) if (ki_val > 0 or kv_val > 0) else float(km_recorridos or 0.0)
        with self.conectar() as conn:
            cur = conn.execute(
                """
                INSERT INTO pedidos (fecha, hora, sg, tipo, skus, articulos, ingreso, usuario_id, sincronizado, km_recorridos, km_ida, km_vuelta)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (fecha, hora or "", sg, tipo, skus, articulos, ingreso, usuario_id, sincronizado, km_val, ki_val, kv_val),
            )
            conn.commit()
            return cur.lastrowid

    def actualizar_pedido(
        self, pedido_id, usuario_id, fecha, sg, tipo, skus, articulos, ingreso,
        km_recorridos=0.0, km_ida=0.0, km_vuelta=0.0
    ):
        tipo_cap = str(tipo).strip().capitalize()
        if tipo_cap == "Picking":
            km_val, ki_val, kv_val = 0.0, 0.0, 0.0
        else:
            ki_val = float(km_ida or 0.0)
            kv_val = float(km_vuelta or 0.0)
            km_val = round(ki_val + kv_val, 2) if (ki_val > 0 or kv_val > 0) else float(km_recorridos or 0.0)
        with self.conectar() as conn:
            conn.execute(
                """
                UPDATE pedidos
                SET fecha = ?, sg = ?, tipo = ?, skus = ?, articulos = ?, ingreso = ?,
                    km_recorridos = ?, km_ida = ?, km_vuelta = ?, sincronizado = 0
                WHERE id = ? AND usuario_id = ?
                """,
                (fecha, sg, tipo, skus, articulos, ingreso, km_val, ki_val, kv_val, pedido_id, usuario_id),
            )
            conn.commit()

    def buscar_pedidos_por_sg(self, usuario_id, termino):
        t = str(termino or "").strip()
        if not t:
            return []
        with self.conectar() as conn:
            exactas = conn.execute(
                """
                SELECT id, fecha, sg, tipo, skus, articulos, ingreso,
                       COALESCE(km_recorridos, 0), COALESCE(sincronizado, 0), COALESCE(hora, ''),
                       COALESCE(km_ida, 0), COALESCE(km_vuelta, 0)
                FROM pedidos
                WHERE usuario_id = ? AND LOWER(TRIM(sg)) = LOWER(?)
                ORDER BY fecha DESC, id DESC
                """,
                (usuario_id, t),
            ).fetchall()
            if exactas:
                return exactas

            return conn.execute(
                """
                SELECT id, fecha, sg, tipo, skus, articulos, ingreso,
                       COALESCE(km_recorridos, 0), COALESCE(sincronizado, 0), COALESCE(hora, ''),
                       COALESCE(km_ida, 0), COALESCE(km_vuelta, 0)
                FROM pedidos
                WHERE usuario_id = ? AND LOWER(sg) LIKE LOWER(?)
                ORDER BY fecha DESC, id DESC
                """,
                (usuario_id, f"%{t}%"),
            ).fetchall()

    def asignar_km_a_sg(self, usuario_id, sg, km_ida, km_vuelta=None, tarifas=None):
        """Aplica los kilómetros reales (ida y vuelta) únicamente al SG indicado si es Driver o Shopper."""
        sg_limpio = str(sg or "").strip()
        if not sg_limpio:
            return False, "Debes indicar un número de SG válido."
        ki_val = round(max(0.0, float(km_ida or 0.0)), 2)
        kv_val = round(max(0.0, float(km_vuelta if km_vuelta is not None else ki_val)), 2)
        km_total = round(ki_val + kv_val, 2)
        if km_total <= 0:
            return False, "La distancia calculada debe ser mayor a 0 km."

        tarifas_vig = tarifas or self.obtener_tarifas(usuario_id)
        km_cfg = tarifas_vig.get("Kilometro", {"base": TARIFA_KM_IDA_DEFECTO, "unidad": TARIFA_KM_VUELTA_DEFECTO})

        with self.conectar() as conn:
            fila = conn.execute(
                """
                SELECT id, tipo, skus, articulos
                FROM pedidos WHERE sg = ? AND usuario_id = ?
                """,
                (sg_limpio, usuario_id),
            ).fetchone()

            if not fila:
                return False, f"No se encontró el SG '{sg_limpio}' en tus pedidos."

            p_id, tipo, skus, articulos = fila
            tipo_cap = str(tipo).strip().capitalize()
            if tipo_cap == "Picking":
                return False, f"El SG '{sg_limpio}' es modalidad Picking y no aplica adicional por kilómetros."

            nuevo_ingreso = calcular_ingreso(
                tipo_cap,
                int(skus or 0),
                int(articulos or 0),
                tarifas=tarifas_vig,
                km_ida=ki_val,
                km_vuelta=kv_val,
                tarifa_km_ida=float(km_cfg.get("base", TARIFA_KM_IDA_DEFECTO)),
                tarifa_km_vuelta=float(km_cfg.get("unidad", TARIFA_KM_VUELTA_DEFECTO)),
            )
            conn.execute(
                """
                UPDATE pedidos
                SET km_recorridos = ?, km_ida = ?, km_vuelta = ?, ingreso = ?, sincronizado = 0
                WHERE id = ? AND usuario_id = ?
                """,
                (km_total, ki_val, kv_val, nuevo_ingreso, p_id, usuario_id),
            )
            conn.commit()
            return True, f"SG {sg_limpio} actualizado: {ki_val:g} km ida + {kv_val:g} km vuelta (Total: $ {nuevo_ingreso:,.0f}).".replace(",", ".")

    def obtener_pedidos_despacho_recientes(self, usuario_id, limite=40):
        with self.conectar() as conn:
            return conn.execute(
                """
                SELECT id, fecha, sg, tipo, skus, articulos, ingreso,
                       COALESCE(km_recorridos, 0), COALESCE(km_ida, 0), COALESCE(km_vuelta, 0)
                FROM pedidos
                WHERE usuario_id = ? AND LOWER(tipo) IN ('driver', 'shopper')
                ORDER BY fecha DESC, id DESC
                LIMIT ?
                """,
                (usuario_id, limite),
            ).fetchall()

    def obtener_pedidos_por_fecha(self, fecha, usuario_id):
        with self.conectar() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id, sg, tipo, skus, articulos, ingreso,
                       COALESCE(km_recorridos, 0), COALESCE(km_ida, 0), COALESCE(km_vuelta, 0)
                FROM pedidos WHERE fecha = ? AND usuario_id = ? ORDER BY id DESC
                """,
                (fecha, usuario_id),
            )
            return cursor.fetchall()

    def obtener_pedidos_por_rango(self, fecha_desde, fecha_hasta, usuario_id):
        """Columnas: id, fecha, sg, tipo, skus, articulos, ingreso, km, sincronizado, hora, km_ida, km_vuelta."""
        with self.conectar() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id, fecha, sg, tipo, skus, articulos, ingreso, COALESCE(km_recorridos, 0),
                       COALESCE(sincronizado, 0), COALESCE(hora, ''),
                       COALESCE(km_ida, 0), COALESCE(km_vuelta, 0)
                FROM pedidos WHERE fecha BETWEEN ? AND ? AND usuario_id = ?
                ORDER BY fecha DESC, id DESC
                """,
                (fecha_desde, fecha_hasta, usuario_id),
            )
            return cursor.fetchall()

    def eliminar_pedido(self, pedido_id, usuario_id):
        with self.conectar() as conn:
            conn.execute("DELETE FROM pedidos WHERE id = ? AND usuario_id = ?", (pedido_id, usuario_id))
            conn.commit()

    # ---------------------------------------------------- sincronización con Firebase
    def obtener_pendientes_sync(self, usuario_id):
        with self.conectar() as conn:
            filas = conn.execute(
                """
                SELECT id, fecha, sg, tipo, skus, articulos, ingreso, COALESCE(km_recorridos, 0),
                       COALESCE(hora, ''), COALESCE(km_ida, 0), COALESCE(km_vuelta, 0)
                FROM pedidos WHERE usuario_id = ? AND sincronizado = 0
                ORDER BY id ASC
                """,
                (usuario_id,),
            ).fetchall()
            return [
                {
                    "id": f[0],
                    "fecha": f[1],
                    "sg": f[2],
                    "tipo": f[3],
                    "skus": f[4],
                    "articulos": f[5],
                    "ingreso": f[6],
                    "km_recorridos": float(f[7] or 0.0),
                    "hora": f[8] or "",
                    "km_ida": float(f[9] or 0.0),
                    "km_vuelta": float(f[10] or 0.0),
                }
                for f in filas
            ]

    def marcar_sincronizado(self, pedido_id):
        with self.conectar() as conn:
            conn.execute("UPDATE pedidos SET sincronizado = 1 WHERE id = ?", (pedido_id,))
            conn.commit()

    def importar_desde_nube(self, usuario_id, lista_pedidos):
        importados = 0
        with self.conectar() as conn:
            for p in lista_pedidos:
                sg = str(p.get("sg") or "").strip()
                if not sg:
                    continue
                km_nube = float(p.get("km_recorridos", 0.0) or 0.0)
                ki_nube = float(p.get("km_ida", 0.0) or 0.0)
                kv_nube = float(p.get("km_vuelta", 0.0) or 0.0)
                if str(p.get("tipo", "")).strip().capitalize() == "Picking":
                    km_nube, ki_nube, kv_nube = 0.0, 0.0, 0.0
                existe = conn.execute(
                    "SELECT 1 FROM pedidos WHERE sg = ? AND usuario_id = ?",
                    (sg, usuario_id),
                ).fetchone()
                if existe:
                    conn.execute(
                        """
                        UPDATE pedidos SET fecha = ?, hora = COALESCE(NULLIF(?, ''), hora), tipo = ?,
                               skus = ?, articulos = ?, ingreso = ?, km_recorridos = ?, km_ida = ?, km_vuelta = ?
                        WHERE sg = ? AND usuario_id = ? AND sincronizado = 1
                        """,
                        (p["fecha"], p.get("hora") or "", p["tipo"], p["skus"], p["articulos"],
                         p["ingreso"], km_nube, ki_nube, kv_nube, sg, usuario_id),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO pedidos (fecha, hora, sg, tipo, skus, articulos, ingreso, usuario_id, sincronizado, km_recorridos, km_ida, km_vuelta)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (p["fecha"], p.get("hora") or "", sg, p["tipo"], p["skus"], p["articulos"], p["ingreso"], usuario_id, km_nube, ki_nube, kv_nube),
                    )
                    importados += 1
            conn.commit()
        return importados

    # ---------------------------------------------------- sesión persistente local
    def guardar_sesion_local(self, rut, clave):
        rut = normalizar_rut(rut)
        if not rut or not clave:
            return
        with self.conectar() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO sesion_local (id, rut, clave) VALUES (1, ?, ?)",
                (rut, str(clave).strip()),
            )
            conn.commit()

    def obtener_sesion_local(self):
        with self.conectar() as conn:
            fila = conn.execute("SELECT rut, clave FROM sesion_local WHERE id = 1").fetchone()
            if fila:
                return {"rut": fila[0], "clave": fila[1]}
            return None

    def borrar_sesion_local(self):
        with self.conectar() as conn:
            conn.execute("DELETE FROM sesion_local WHERE id = 1")
            conn.commit()
