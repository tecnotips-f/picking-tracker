"""Sincronización Offline-First con Firebase Auth y Cloud Firestore (API REST)."""
import requests

FIREBASE_PROJECT_ID = "cpicking-9c14b"
FIREBASE_API_KEY = "AIzaSyC1xhpT_0uJ9DPti2_GFIaFnFxVECLhCiQ"

AUTH_SIGNIN_URL = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={FIREBASE_API_KEY}"
AUTH_SIGNUP_URL = f"https://identitytoolkit.googleapis.com/v1/accounts:signUp?key={FIREBASE_API_KEY}"
AUTH_REFRESH_URL = f"https://securetoken.googleapis.com/v1/token?key={FIREBASE_API_KEY}"
FIRESTORE_BASE_URL = f"https://firestore.googleapis.com/v1/projects/{FIREBASE_PROJECT_ID}/databases/(default)/documents"


def _rut_a_email(rut: str) -> str:
    return f"{rut.lower()}@cpicking.cl"


def _clave_firebase(id_boosmap_o_clave: str) -> str:
    return f"cpk_{id_boosmap_o_clave}"


def _leer_numero_firestore(campo: dict, defecto: float = 0.0) -> float:
    if not isinstance(campo, dict):
        return defecto
    if "doubleValue" in campo:
        return float(campo["doubleValue"])
    if "integerValue" in campo:
        return float(campo["integerValue"])
    return defecto


class FirebaseCloudSync:
    def __init__(self, timeout: int = 8):
        self.timeout = timeout
        self.id_token: str | None = None
        self.refresh_token: str | None = None
        self.local_id: str | None = None
        self.autoactivados: set[str] = set()

    @property
    def configurado(self) -> bool:
        clave = (FIREBASE_API_KEY or "").strip()
        return len(clave) > 20 and not clave.startswith("PEGA_")

    def autenticar_solo_login(self, rut: str, clave: str) -> str:
        if not self.configurado:
            return "error_red"
        payload = {
            "email": _rut_a_email(rut),
            "password": _clave_firebase(clave),
            "returnSecureToken": True,
        }
        try:
            resp = requests.post(AUTH_SIGNIN_URL, json=payload, timeout=self.timeout)
            if resp.status_code == 200:
                data = resp.json()
                self.id_token = data["idToken"]
                self.refresh_token = data["refreshToken"]
                self.local_id = data["localId"]
                return "ok"
            err = resp.json().get("error", {}).get("message", "")
            if err in ("EMAIL_NOT_FOUND", "INVALID_PASSWORD", "INVALID_LOGIN_CREDENTIALS"):
                return "credenciales"
            return "error_red"
        except Exception as ex:
            print(f"[FIREBASE LOGIN ERROR] {ex}")
            return "error_red"

    def autenticar_o_registrar(self, rut: str, clave: str) -> bool:
        if not self.configurado:
            return False
        estado = self.autenticar_solo_login(rut, clave)
        if estado == "ok":
            return True
        if estado == "credenciales":
            payload = {
                "email": _rut_a_email(rut),
                "password": _clave_firebase(clave),
                "returnSecureToken": True,
            }
            try:
                resp = requests.post(AUTH_SIGNUP_URL, json=payload, timeout=self.timeout)
                if resp.status_code == 200:
                    data = resp.json()
                    self.id_token = data["idToken"]
                    self.refresh_token = data["refreshToken"]
                    self.local_id = data["localId"]
                    return True
            except Exception as ex:
                print(f"[FIREBASE SIGNUP ERROR] {ex}")
        return False

    def renovar_token(self) -> bool:
        if not self.configurado or not self.refresh_token:
            return False
        try:
            resp = requests.post(
                AUTH_REFRESH_URL,
                data={"grant_type": "refresh_token", "refresh_token": self.refresh_token},
                timeout=self.timeout,
            )
            if resp.status_code == 200:
                data = resp.json()
                self.id_token = data["id_token"]
                self.refresh_token = data["refresh_token"]
                return True
        except Exception:
            pass
        return False

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.id_token}", "Content-Type": "application/json"}

    def _request(self, metodo: str, url: str, json_body: dict | None = None):
        if not self.id_token:
            return None
        resp = requests.request(metodo, url, json=json_body, headers=self._headers(), timeout=self.timeout)
        if resp.status_code == 401 and self.renovar_token():
            resp = requests.request(metodo, url, json=json_body, headers=self._headers(), timeout=self.timeout)
        return resp

    # -------------------- USUARIOS Y SOLICITUDES --------------------
    def guardar_perfil_usuario(self, rut: str, nombre: str, correo: str | None, rol: str, activo: bool,
                               revisado: bool = False, rechazado: bool = False) -> bool:
        if not self.id_token:
            return False
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}"
        doc = {
            "fields": {
                "rut": {"stringValue": rut.upper()},
                "nombre": {"stringValue": str(nombre)},
                "correo": {"stringValue": str(correo or "")},
                "rol": {"stringValue": str(rol)},
                "activo": {"booleanValue": bool(activo)},
            }
        }
        if revisado:
            doc["fields"]["revisado"] = {"booleanValue": True}
            doc["fields"]["rechazado"] = {"booleanValue": bool(rechazado)}
        url += "?" + "&".join(f"updateMask.fieldPaths={c}" for c in doc["fields"])
        try:
            resp = self._request("PATCH", url, json_body=doc)
            return resp is not None and resp.status_code == 200
        except Exception as ex:
            print(f"[FIREBASE PERFIL GUARDAR ERROR] {ex}")
            return False

    def registrar_solicitud(self, rut: str, nombre: str, correo: str) -> bool:
        if not self.id_token:
            return False
        nombre_doc = f"projects/{FIREBASE_PROJECT_ID}/databases/(default)/documents/usuarios/{rut.lower()}"
        campos = {
            "rut": {"stringValue": rut.upper()},
            "nombre": {"stringValue": str(nombre)},
            "correo": {"stringValue": str(correo)},
            "rol": {"stringValue": "usuario"},
            "activo": {"booleanValue": False},
            "revisado": {"booleanValue": False},
            "autoactivado": {"booleanValue": False},
        }
        escritura = {
            "update": {"name": nombre_doc, "fields": campos},
            "updateTransforms": [{"fieldPath": "creado", "setToServerValue": "REQUEST_TIME"}],
            "currentDocument": {"exists": False},
        }
        try:
            resp = self._request("POST", f"{FIRESTORE_BASE_URL}:commit", json_body={"writes": [escritura]})
            return resp is not None and resp.status_code == 200
        except Exception as ex:
            print(f"[FIREBASE SOLICITUD ERROR] {ex}")
            return False

    def autoactivar(self, rut: str) -> bool:
        if not self.id_token:
            return False
        url = (f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}"
               "?updateMask.fieldPaths=activo&updateMask.fieldPaths=autoactivado")
        doc = {"fields": {"activo": {"booleanValue": True}, "autoactivado": {"booleanValue": True}}}
        try:
            resp = self._request("PATCH", url, json_body=doc)
            return resp is not None and resp.status_code == 200
        except Exception:
            return False

    def obtener_perfil_usuario(self, rut: str) -> dict | None:
        if not self.id_token:
            return None
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}"
        try:
            resp = self._request("GET", url)
            if resp is None or resp.status_code != 200:
                return None
            f = resp.json().get("fields", {})
            return {
                "rut": f.get("rut", {}).get("stringValue", rut.upper()),
                "nombre": f.get("nombre", {}).get("stringValue", "Usuario"),
                "correo": f.get("correo", {}).get("stringValue", "") or None,
                "rol": f.get("rol", {}).get("stringValue", "usuario"),
                "activo": bool(f.get("activo", {}).get("booleanValue", False)),
                "revisado": bool(f.get("revisado", {}).get("booleanValue", False)),
                "creado": f.get("creado", {}).get("timestampValue"),
            }
        except Exception as ex:
            print(f"[FIREBASE PERFIL LEER ERROR] {ex}")
            return None

    def listar_todos_usuarios(self) -> list[dict]:
        if not self.id_token:
            return []
        url = f"{FIRESTORE_BASE_URL}/usuarios?pageSize=500"
        try:
            resp = self._request("GET", url)
            if resp is None or resp.status_code != 200:
                return []
            resultado = []
            for d in resp.json().get("documents", []):
                f = d.get("fields", {})
                rut_val = f.get("rut", {}).get("stringValue", "")
                if f.get("autoactivado", {}).get("booleanValue"):
                    self.autoactivados.add(rut_val.upper())
                else:
                    self.autoactivados.discard(rut_val.upper())
                if rut_val and not f.get("rechazado", {}).get("booleanValue"):
                    resultado.append({
                        "rut": rut_val.upper(),
                        "nombre": f.get("nombre", {}).get("stringValue", "Usuario"),
                        "correo": f.get("correo", {}).get("stringValue", "") or None,
                        "rol": f.get("rol", {}).get("stringValue", "usuario"),
                        "activo": bool(f.get("activo", {}).get("booleanValue", False)),
                    })
            return resultado
        except Exception as ex:
            print(f"[FIREBASE LISTAR USUARIOS ERROR] {ex}")
            return []

    def eliminar_usuario_nube(self, rut: str) -> bool:
        if not self.id_token:
            return False
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}"
        try:
            resp = self._request("DELETE", url)
            return resp is not None and resp.status_code in (200, 404)
        except Exception:
            return False

    # -------------------- TARIFAS GLOBALES --------------------
    def subir_tarifas(self, tarifas: dict) -> bool:
        if not self.id_token:
            return False
        url = f"{FIRESTORE_BASE_URL}/config/tarifas"
        fields = {}
        for tipo, vals in tarifas.items():
            fields[f"{tipo}_base"] = {"doubleValue": float(vals["base"])}
            fields[f"{tipo}_unidad"] = {"doubleValue": float(vals["unidad"])}
        try:
            resp = self._request("PATCH", url, json_body={"fields": fields})
            return resp is not None and resp.status_code == 200
        except Exception:
            return False

    def descargar_tarifas(self) -> dict | None:
        if not self.id_token:
            return None
        url = f"{FIRESTORE_BASE_URL}/config/tarifas"
        try:
            resp = self._request("GET", url)
            if resp is None or resp.status_code != 200:
                return None
            f = resp.json().get("fields", {})
            resultado = {}
            for tipo in ("Picking", "Driver", "Shopper", "Kilometro"):
                if f"{tipo}_base" in f and f"{tipo}_unidad" in f:
                    resultado[tipo] = {
                        "base": _leer_numero_firestore(f[f"{tipo}_base"], 0.0),
                        "unidad": _leer_numero_firestore(f[f"{tipo}_unidad"], 0.0),
                    }
            if all(k in resultado for k in ("Picking", "Driver", "Shopper")):
                if "Kilometro" not in resultado:
                    resultado["Kilometro"] = {"base": 117.0, "unidad": 117.0}
                return resultado
            return None
        except Exception:
            return None

    # -------------------- RETENCIONES SII (SOLO ADMIN ESCRIBE) --------------------
    def subir_retenciones(self, tramos: list[dict]) -> bool:
        if not self.id_token:
            return False
        url = f"{FIRESTORE_BASE_URL}/config/retenciones"
        values = []
        for item in tramos:
            values.append({
                "mapValue": {
                    "fields": {
                        "desde": {"stringValue": str(item["desde"])},
                        "tasa": {"doubleValue": float(item["tasa"])},
                    }
                }
            })
        doc = {"fields": {"tramos": {"arrayValue": {"values": values}}}}
        try:
            resp = self._request("PATCH", url, json_body=doc)
            return resp is not None and resp.status_code == 200
        except Exception:
            return False

    def descargar_retenciones(self) -> list[dict] | None:
        if not self.id_token:
            return None
        url = f"{FIRESTORE_BASE_URL}/config/retenciones"
        try:
            resp = self._request("GET", url)
            if resp is None or resp.status_code != 200:
                return None
            vals = resp.json().get("fields", {}).get("tramos", {}).get("arrayValue", {}).get("values", [])
            resultado = []
            for v in vals:
                mf = v.get("mapValue", {}).get("fields", {})
                desde = mf.get("desde", {}).get("stringValue", "")
                tasa = _leer_numero_firestore(mf.get("tasa", {}), -1.0)
                if desde and 0.0 <= tasa <= 0.5:
                    resultado.append({"desde": desde, "tasa": tasa})
            return resultado if resultado else None
        except Exception:
            return None

    # -------------------- TARIFAS PERSONALES (Driver / Shopper) --------------------
    def subir_tarifas_usuario(self, rut: str, tarifas: dict) -> bool:
        if not self.id_token:
            return False
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}/config/tarifas"
        fields = {}
        for tipo in ("Driver", "Shopper"):
            vals = tarifas.get(tipo)
            if vals:
                fields[f"{tipo}_base"] = {"doubleValue": float(vals["base"])}
                fields[f"{tipo}_unidad"] = {"doubleValue": float(vals["unidad"])}
        try:
            resp = self._request("PATCH", url, json_body={"fields": fields})
            return resp is not None and resp.status_code == 200
        except Exception:
            return False

    def descargar_tarifas_usuario(self, rut: str) -> dict | None:
        if not self.id_token:
            return None
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}/config/tarifas"
        try:
            resp = self._request("GET", url)
            if resp is None:
                return None
            if resp.status_code == 404:
                return {}
            if resp.status_code != 200:
                return None
            f = resp.json().get("fields", {})
            resultado = {}
            for tipo in ("Driver", "Shopper"):
                if f"{tipo}_base" in f and f"{tipo}_unidad" in f:
                    resultado[tipo] = {
                        "base": _leer_numero_firestore(f[f"{tipo}_base"], 0.0),
                        "unidad": _leer_numero_firestore(f[f"{tipo}_unidad"], 0.0),
                    }
            return resultado
        except Exception:
            return None

    def eliminar_tarifas_usuario(self, rut: str) -> bool:
        if not self.id_token:
            return False
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}/config/tarifas"
        try:
            resp = self._request("DELETE", url)
            return resp is not None and resp.status_code in (200, 404)
        except Exception:
            return False

    # -------------------- BASE RUTA / LUGAR DE TRABAJO (POR USUARIO) --------------------
    def subir_base_ruta(self, rut: str, base_info: dict) -> bool:
        if not self.id_token:
            return False
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}/config/base_ruta"
        doc = {
            "fields": {
                "direccion": {"stringValue": str(base_info.get("direccion", ""))},
                "lat": {"doubleValue": float(base_info.get("lat", 0.0))},
                "lon": {"doubleValue": float(base_info.get("lon", 0.0))},
            }
        }
        try:
            resp = self._request("PATCH", url, json_body=doc)
            return resp is not None and resp.status_code == 200
        except Exception:
            return False

    def descargar_base_ruta(self, rut: str) -> dict | None:
        if not self.id_token:
            return None
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}/config/base_ruta"
        try:
            resp = self._request("GET", url)
            if resp is None or resp.status_code != 200:
                return None
            f = resp.json().get("fields", {})
            direccion = f.get("direccion", {}).get("stringValue", "").strip()
            if not direccion:
                return None
            return {
                "direccion": direccion,
                "lat": _leer_numero_firestore(f.get("lat", {}), -33.3563),
                "lon": _leer_numero_firestore(f.get("lon", {}), -70.5173),
            }
        except Exception:
            return None

    # -------------------- PEDIDOS --------------------
    def subir_pedido(self, rut: str, pedido: dict) -> bool:
        if not self.id_token:
            return False
        sg_doc = str(pedido["sg"]).replace("/", "_")
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}/pedidos/{sg_doc}"
        doc = {
            "fields": {
                "fecha": {"stringValue": str(pedido["fecha"])},
                "hora": {"stringValue": str(pedido.get("hora", "") or "")},
                "sg": {"stringValue": str(pedido["sg"])},
                "tipo": {"stringValue": str(pedido["tipo"])},
                "skus": {"integerValue": str(int(pedido["skus"]))},
                "articulos": {"integerValue": str(int(pedido["articulos"]))},
                "ingreso": {"doubleValue": float(pedido["ingreso"])},
                "km_recorridos": {"doubleValue": float(pedido.get("km_recorridos", 0.0) or 0.0)},
                "km_ida": {"doubleValue": float(pedido.get("km_ida", 0.0) or 0.0)},
                "km_vuelta": {"doubleValue": float(pedido.get("km_vuelta", 0.0) or 0.0)},
            }
        }
        try:
            resp = self._request("PATCH", url, json_body=doc)
            return resp is not None and resp.status_code == 200
        except Exception:
            return False

    def eliminar_pedido_nube(self, rut: str, sg: str) -> bool:
        if not self.id_token:
            return False
        sg_doc = str(sg).replace("/", "_")
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}/pedidos/{sg_doc}"
        try:
            resp = self._request("DELETE", url)
            return resp is not None and resp.status_code in (200, 404)
        except Exception:
            return False

    def descargar_pedidos(self, rut: str) -> list[dict] | None:
        if not self.id_token:
            return None
        url = f"{FIRESTORE_BASE_URL}/usuarios/{rut.lower()}/pedidos?pageSize=300"
        try:
            documentos, pagina = [], ""
            while True:
                resp = self._request("GET", url + pagina)
                if resp is None or resp.status_code != 200:
                    print(f"[FIREBASE PEDIDOS] HTTP {getattr(resp, 'status_code', '-')}")
                    return None
                datos = resp.json()
                documentos += datos.get("documents", [])
                if not datos.get("nextPageToken"):
                    break
                pagina = f"&pageToken={datos['nextPageToken']}"
            resultado = []
            for d in documentos:
                f = d.get("fields", {})
                resultado.append({
                    "fecha": f.get("fecha", {}).get("stringValue", ""),
                    "hora": f.get("hora", {}).get("stringValue", ""),
                    "sg": f.get("sg", {}).get("stringValue", ""),
                    "tipo": f.get("tipo", {}).get("stringValue", "Picking"),
                    "skus": int(_leer_numero_firestore(f.get("skus", {}), 0.0)),
                    "articulos": int(_leer_numero_firestore(f.get("articulos", {}), 0.0)),
                    "ingreso": _leer_numero_firestore(f.get("ingreso", {}), 0.0),
                    "km_recorridos": _leer_numero_firestore(f.get("km_recorridos", {}), 0.0),
                    "km_ida": _leer_numero_firestore(f.get("km_ida", {}), 0.0),
                    "km_vuelta": _leer_numero_firestore(f.get("km_vuelta", {}), 0.0),
                })
            return resultado
        except Exception:
            return None
