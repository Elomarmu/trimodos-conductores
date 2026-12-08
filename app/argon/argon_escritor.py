"""Escritura real en Odoo de los servicios de la Excel ARGON (pedidos de venta de Carburos).

- Un pedido por contenedor, de descarga a descarga (origin «ARGON|<contenedor>|ROT <fecha>»).
- Líneas en orden de fecha: las de pago y las «INFO ·» (producto de seguimiento a 0 €).
- Solo entran servicios desde FECHA_INICIO (por defecto 15/10/2026) y pedidos con algo que facturar.
- No duplica: una línea ya existe si el pedido de la rotación tiene el mismo producto, contenedor y fecha.
- Los pedidos se quedan en PRESUPUESTO: los confirma el personal después de revisarlos.
- Mientras el pedido es presupuesto, el proceso lo mantiene igual que la Excel (añade, corrige y anula líneas).
- Un pedido CONFIRMADO ya está revisado: no se toca. Si después cambia en la Excel algo de ese pedido, se avisa en el
  correo para corregirlo a mano. Lo que la Excel añade a esa rotación con fecha posterior a lo ya confirmado va a un
  presupuesto de continuación («| 2»).
- Solo se permite escribir en Odoo de pruebas (stinsa18) salvo ARGON_PERMITIR_PRODUCCION=1.
- Lista blanca de modelos y métodos: no puede borrar nada.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import time
import urllib.request
from collections import defaultdict

import argon_facturacion as F
import argon_odoo as AO
import argon_referencias as R

PERMITIDO = {
    ("sale.order", "search_read"), ("sale.order", "create"), ("sale.order", "write"), ("sale.order", "action_confirm"),
    ("sale.order.line", "search_read"), ("tms.equipment", "search_read"), ("tms.equipment", "create"),
    ("sale.order", "action_unlock"), ("sale.order", "action_lock"),  # corregir líneas de pedidos bloqueados
    ("product.product", "search_read"), ("res.partner", "search_read"),  # referencias de la Excel (solo lectura)
    ("product.supplierinfo", "search_read"),  # coste de cada proveedor en el producto (Odoo manda; solo lectura)
    ("account.analytic.account", "search_read"), ("fleet.vehicle", "search_read"),
    ("account.analytic.distribution.model", "search_read"),  # analítica por producto (solo lectura)
}


class Odoo:
    def __init__(self, url: str, db: str, usuario: str, clave: str, empresa_id: int):
        if "stinsa18" not in url and os.environ.get("ARGON_PERMITIR_PRODUCCION") != "1":
            raise RuntimeError(f"Por seguridad solo se escribe en Odoo de pruebas (stinsa18), no en {url}")
        self.url, self.db, self.clave, self.empresa = url.rstrip("/"), db, clave, empresa_id
        self.uid = self._rpc("common", "authenticate", [db, usuario, clave, {}])
        if not self.uid:
            raise RuntimeError("Odoo no acepta el usuario o la clave API")
        self.llamadas = 0

    def enlace(self, pedido_id: int) -> str:
        """Dirección del pedido en Odoo (para el hipervínculo del correo)."""
        return f"{self.url}/odoo/action-sale.action_orders/{pedido_id}"

    def _rpc(self, servicio, metodo, args):
        datos = json.dumps({"jsonrpc": "2.0", "method": "call", "params": {"service": servicio, "method": metodo, "args": args}})
        req = urllib.request.Request(self.url + "/jsonrpc", data=datos.encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=25) as r:
            res = json.loads(r.read())
        if res.get("error"):
            e = res["error"].get("data", {}).get("message") or res["error"].get("message")
            raise RuntimeError(f"Odoo: {e}")
        return res.get("result")

    def __call__(self, modelo, metodo, args, **kw):
        if (modelo, metodo) not in PERMITIDO:
            raise PermissionError(f"{modelo}.{metodo} no está permitido")
        self.llamadas += 1
        kw.setdefault("context", {"allowed_company_ids": [self.empresa], "lang": "es_ES", "tz": "Europe/Madrid"})
        return self._rpc("object", "execute_kw", [self.db, self.uid, self.clave, modelo, metodo, args, kw])


def preparar(servicios: list[F.Servicio], desde: dt.date, solo_con_pago: bool = True) -> dict[str, list[F.Servicio]]:
    """Rotaciones con algo que facturar → sus servicios desde la fecha de inicio (pago + informativos)."""
    por_rot = defaultdict(list)
    for s in servicios:
        if s.fecha < desde.isoformat() or not s.rotacion:
            continue
        if s.estado == "LISTO PARA ODOO" or (s.estado == "INFORMATIVO" and s.producto_id):
            por_rot[s.rotacion].append(s)
    return {r: sorted(l, key=lambda x: (x.fecha, x.id_servicio)) for r, l in por_rot.items()
            if not solo_con_pago or any(x.estado == "LISTO PARA ODOO" for x in l)}


def enlace(odoo, pedido_id):
    return odoo.enlace(pedido_id) if hasattr(odoo, "enlace") else None


DE_ODOO = ("price_unit", "purchase_price")  # el valor nuevo sale del producto en Odoo, no de la Excel


def _ya_a_mano(s, lineas: list, dias: int = 3) -> bool:
    """¿Hay ya en los pedidos de la rotación una línea del mismo producto a ±dias (p. ej. metida a mano)?"""
    f = dt.date.fromisoformat(s.fecha)
    for pid, fecha in lineas:
        if pid == s.producto_id and (not fecha or abs((dt.date.fromisoformat(fecha) - f).days) <= dias):
            return True
    return False


def clave_linea(product_id, fecha, equipo_id):
    return (int(product_id), str(fecha)[:10], int(equipo_id or 0))


def escribir(odoo, rotaciones: dict, cfg: dict, real: bool, limite_s: float = 20.0, protegidos: set | None = None,
             desde: dt.date = dt.date(2026, 10, 15), esperadas: dict | None = None) -> dict:
    t0 = time.time()
    res = {"pedidos_creados": [], "pedidos_ampliados": [], "lineas_nuevas": 0, "lineas_ya_estaban": 0,
           "lineas_corregidas": [], "lineas_anuladas": [], "cambios_facturados": [], "avisos_confirmados": [],
           "errores": [], "restantes": 0, "modo": "real" if real else "prueba"}
    if not rotaciones:
        return res
    # Contenedores: una sola lectura
    nombres = sorted({r.split("|")[0].replace(" ", "").replace("-", "") for r in rotaciones})
    eq = {e["name"]: e["id"] for e in odoo("tms.equipment", "search_read", [[["name", "in", nombres]]], fields=["name"])}
    # Pedidos ya creados por el automatismo: una sola lectura
    previos = odoo("sale.order", "search_read", [[["origin", "=like", "ARGON|%"], ["state", "!=", "cancel"],
                                                  ["partner_id", "=", cfg["cliente_id"]]]],
                   fields=["name", "origin", "state", "invoice_status", "order_line"], order="id desc")
    lineas_prev = defaultdict(set)
    por_producto = defaultdict(list)  # pedido → [(producto, fecha)], también las líneas metidas a mano
    ultima_fecha = defaultdict(str)  # pedido → fecha de su última línea
    ids_lineas = [i for p in previos for i in p["order_line"]]
    if ids_lineas:
        for l in odoo("sale.order.line", "search_read", [[["id", "in", ids_lineas]]],
                      fields=["order_id", "product_id", "pickup_date", "equipment_id"]):
            if l["product_id"]:
                lineas_prev[l["order_id"][0]].add(clave_linea(l["product_id"][0], l["pickup_date"] or "",
                                                              l["equipment_id"] and l["equipment_id"][0]))
                por_producto[l["order_id"][0]].append((l["product_id"][0], str(l["pickup_date"] or "")[:10]))
                ultima_fecha[l["order_id"][0]] = max(ultima_fecha[l["order_id"][0]], str(l["pickup_date"] or "")[:10])
    pendientes = list(rotaciones.items())
    for n, (rot, servs) in enumerate(pendientes):
        if time.time() - t0 > limite_s:
            res["restantes"] = len(pendientes) - n
            break
        cont, inicio = rot.split("|")
        nombre_eq = cont.replace(" ", "").replace("-", "")
        try:
            if nombre_eq not in eq:
                eq[nombre_eq] = odoo("tms.equipment", "create", [{"name": nombre_eq, "equipment_type": "container"}]) if real else 0
            eid = eq[nombre_eq]
            base = f"ARGON|{cont}|ROT {inicio}"
            de_rot = [p for p in previos if p["origin"] == base or p["origin"].startswith(base + "|")]
            # una línea ya existe si está en cualquier pedido ARGON (mismo producto, fecha y contenedor): así no se
            # duplica aunque cambie dónde se corta el pedido (descarga o bloqueo)
            ya = set().union(*lineas_prev.values()) if lineas_prev else set()
            nuevas = []
            for s in servs:
                if clave_linea(s.producto_id, AO.utc_mediodia(s.fecha), eid) in ya:
                    res["lineas_ya_estaban"] += 1
                    continue
                if getattr(s, "estado", "") != "INFORMATIVO" and _ya_a_mano(s, [x for p in de_rot for x in por_producto[p["id"]]]):
                    # alguien ya metió ese servicio en el pedido de la rotación (mismo producto, ±3 días): no se duplica
                    res["lineas_ya_estaban"] += 1
                    continue
                l = AO.linea_de(s, cfg)
                l.pop("tax_id", None)  # el impuesto lo pone el producto
                l["equipment_id"] = eid or False
                nuevas.append(l)
            if not nuevas:
                continue
            # pedidos de la rotación ya confirmados (revisados por el personal): no se tocan. Lo que la Excel añade con
            # fecha dentro de lo ya confirmado se avisa; lo posterior va a un presupuesto de continuación
            confirmados = [p for p in de_rot if p["state"] not in ("draft", "sent")]
            if confirmados:
                tope = max(ultima_fecha[p["id"]] for p in confirmados)
                dentro = [l for l in nuevas if str(l.get("pickup_date") or "")[:10] <= tope]
                if dentro:
                    pc = max(confirmados, key=lambda p: ultima_fecha[p["id"]])
                    previas = cfg.get("_huellas_previas")
                    for l in dentro:
                        kt = clave_txt(clave_linea(l["product_id"], l.get("pickup_date") or "", eid))
                        if previas is not None and kt in previas:
                            continue  # ya se avisó la primera noche que apareció
                        res["avisos_confirmados"].append({
                            "pedido": pc["name"], "url": enlace(odoo, pc["id"]), "contenedor": cont,
                            "fecha": str(l.get("pickup_date") or "")[:10], "linea": l.get("name", ""),
                            "cambio": "servicio nuevo en la Excel: el pedido ya está confirmado, añadirlo a mano"})
                    nuevas = [l for l in nuevas if l not in dentro]
                    if not nuevas:
                        continue
            abierto = next((p for p in de_rot if p["state"] in ("draft", "sent")), None)
            if abierto:
                if real:
                    odoo("sale.order", "write", [[abierto["id"]], {"order_line": [(0, 0, l) for l in nuevas]}])
                    if cfg.get("confirmar", False):
                        odoo("sale.order", "action_confirm", [[abierto["id"]]])
                res["pedidos_ampliados"].append({"pedido": abierto["name"], "contenedor": cont, "lineas": len(nuevas),
                                                 "url": enlace(odoo, abierto["id"])})
            else:
                sufijo = f"|{len(de_rot) + 1}" if de_rot else ""
                pedido = {"partner_id": cfg["cliente_id"], "company_id": cfg["empresa_id"], "origin": base + sufijo,
                          "client_order_ref": f"{cont} · desde {dt.date.fromisoformat(inicio):%d/%m/%Y} hasta la descarga",
                          "order_line": [(0, 0, l) for l in nuevas]}
                if cfg.get("tipo_pedido_id"):
                    pedido["type_id"] = cfg["tipo_pedido_id"]
                if cfg.get("comercial_id"):
                    pedido["user_id"] = cfg["comercial_id"]  # comercial del pedido: distingue los del proceso de los manuales
                nombre, oid = "(prueba)", None
                if real:
                    oid = odoo("sale.order", "create", [pedido])
                    if cfg.get("confirmar", False):  # por defecto en presupuesto: lo confirma el personal al revisarlo
                        odoo("sale.order", "action_confirm", [[oid]])
                    nombre = odoo("sale.order", "search_read", [[["id", "=", oid]]], fields=["name"])[0]["name"]
                res["pedidos_creados"].append({"pedido": nombre, "contenedor": cont, "lineas": len(nuevas),
                                               "url": enlace(odoo, oid) if oid else None,
                                               "importe": round(sum(l.get("price_unit", 0) * l.get("product_uom_qty", 1)
                                                                    for l in nuevas), 2)})
            res["lineas_nuevas"] += len(nuevas)
        except Exception as e:  # un contenedor con problemas no para a los demás
            res["errores"].append(f"{cont}: {e}")
    if not res["restantes"] and time.time() - t0 <= limite_s:
        try:
            conciliar(odoo, esperadas or rotaciones, previos, eq, cfg, real, res, protegidos or set(), desde, t0, limite_s)
        except Exception as e:
            res["errores"].append(f"Revisión de lo ya pasado a Odoo: {e}")
    res["llamadas_odoo"] = getattr(odoo, "llamadas", 0)
    res["segundos"] = round(time.time() - t0, 1)
    return res


# Campos de la línea que el automatismo mantiene iguales a la Excel (mientras no esté facturada)
CAMPOS = {"name": "descripción", "product_uom_qty": "cantidad", "price_unit": "precio", "purchase_price": "coste",
          "vendor_id": "proveedor", "shipping_origin_id": "origen", "shipping_destination_id": "destino",
          "forecast_unload_date": "fecha de llegada", "analytic_distribution": "analítica",
          "tractor_id": "tractora", "trailer_id": "remolque", "driver_id": "conductor"}
ANULADA = "ANULADA · "
MAX_ANULAR = 5  # más de esto (o del 10 % de las líneas) en una noche: no se anula nada y se avisa


def _norm(campo, v):
    if v in (None, False, ""):
        return None
    if isinstance(v, (list, tuple)):  # many2one de Odoo: [id, nombre]
        return v[0] if v else None
    if campo in ("product_uom_qty", "price_unit", "purchase_price"):
        return round(float(v), 2)
    if campo == "forecast_unload_date":
        return str(v)[:10]
    if campo == "analytic_distribution":
        return {str(k): round(float(x), 2) for k, x in dict(v).items()} or None
    return v


def _txt(campo, v):
    if isinstance(v, (list, tuple)) and v:
        return str(v[1] if len(v) > 1 and v[1] else v[0])
    return "—" if v in (None, False, "") else str(v)


def conciliar(odoo, rotaciones: dict, previos: list, eq: dict, cfg: dict, real: bool, res: dict,
              protegidos: set, desde: dt.date, t0: float | None = None, limite_s: float = 1e9):
    """Los PRESUPUESTOS ya pasados a Odoo se mantienen iguales que la Excel:
    - si una celda pasada cambia (precio, proveedor, destino, conductor…), se corrige la línea;
    - si un servicio ya no está en la Excel, su línea se anula (cantidad 0 y «ANULADA» delante: Odoo no deja borrar
      líneas de un pedido confirmado);
    - los pedidos CONFIRMADOS (revisados por el personal) no se tocan: si cambia en la Excel algo suyo desde la noche
      anterior (cfg["_huellas_previas"], hoja CONTROL), se avisa en el correo para corregirlo a mano.
    Solo toca líneas creadas por el automatismo (no las que se añaden a mano en Odoo) y nunca las de un día en el que a
    ese contenedor le faltan datos (se avisa aparte, en «falta de datos»)."""
    ids = [i for p in previos for i in p["order_line"]]
    if not ids:
        return
    uid = getattr(odoo, "uid", None)
    pedidos = {p["id"]: p for p in previos}
    lineas = odoo("sale.order.line", "search_read", [[["id", "in", ids]]],
                  fields=["order_id", "product_id", "pickup_date", "equipment_id", "qty_invoiced", "create_uid",
                          *CAMPOS])
    # todos los contenedores de las líneas (no solo los de las rotaciones de hoy): para protegerlos y nombrarlos
    eq = dict(eq)
    for l in lineas:
        if l.get("equipment_id"):
            eq.setdefault(l["equipment_id"][1], l["equipment_id"][0])
    # lo que la Excel dice hoy: clave (producto, fecha, contenedor) → valores de la línea
    esperadas = defaultdict(list)
    for rot, servs in rotaciones.items():
        eid = eq.get(rot.split("|")[0].replace(" ", "").replace("-", ""))
        for s in servs:
            v = AO.linea_de(s, cfg)
            esperadas[clave_linea(s.producto_id, AO.utc_mediodia(s.fecha), eid)].append((s, v))
    prot = {(eq.get(c.replace(" ", "").replace("-", "")), f) for c, f in protegidos}
    previas = cfg.get("_huellas_previas")  # None: aún no hay foto de la noche anterior (no se avisa de nada)
    cambios = defaultdict(list)  # pedido → [(1, línea, valores)]
    for l in sorted(lineas, key=lambda x: x["id"]):
        if not l["product_id"] or (uid and l.get("create_uid") and l["create_uid"][0] != uid):
            continue  # línea puesta a mano en Odoo: no se toca
        fecha = str(l["pickup_date"] or "")[:10]
        if fecha < desde.isoformat():
            continue
        eid = l["equipment_id"] and l["equipment_id"][0]
        k = clave_linea(l["product_id"][0], l["pickup_date"] or "", eid)
        ped = pedidos.get(l["order_id"][0], {})
        info = {"pedido": ped.get("name", l["order_id"][1] if len(l["order_id"]) > 1 else ""), "url": enlace(odoo, ped.get("id")) if ped else None,
                "contenedor": next((n for n, i in eq.items() if i == eid), ""), "fecha": fecha,
                "linea": str(l.get("name") or "").replace(ANULADA, "")}
        facturada = float(l.get("qty_invoiced") or 0) > 0
        confirmado = ped.get("state") not in (None, "draft", "sent")
        kt = clave_txt(k)
        if esperadas.get(k):
            s, v = esperadas[k].pop(0)
            nuevo = {c: v.get(c, False) for c in CAMPOS}
            dif = {c: x for c, x in nuevo.items() if _norm(c, l.get(c)) != _norm(c, x)}
            if not dif:
                continue
            # precio y coste los pone Odoo (producto y proveedor); lo demás sale de la Excel
            txt = "; ".join(f"{CAMPOS[c]}{' según Odoo' if c in DE_ODOO else ' en la Excel'}: {_txt(c, l.get(c))} → {_txt(c, x)}"
                            for c, x in dif.items() if c != "name") or "descripción"
            if confirmado:
                # solo si la celda ha cambiado desde anoche: lo que el personal haya ajustado en Odoo no se repite cada día
                if previas is not None and previas.get(kt) != huella(nuevo):
                    res["avisos_confirmados"].append(info | {"cambio": txt})
            elif facturada:
                res["cambios_facturados"].append(info | {"cambio": txt})
            else:
                cambios[l["order_id"][0]].append((1, l["id"], dif))
                res["lineas_corregidas"].append(info | {"cambio": txt})
        else:
            if str(l.get("name") or "").startswith(ANULADA) and not float(l.get("product_uom_qty") or 0):
                continue  # ya anulada otra noche
            if (eid, fecha) in prot:
                continue  # ese día le faltan datos al contenedor: no se anula hasta que se completen
            if confirmado:
                if previas is not None and kt in previas:  # estaba anoche en la Excel y hoy ya no
                    res["avisos_confirmados"].append(info | {"cambio": "ya no está en la Excel (o ha cambiado de producto): "
                                                                       "anularlo a mano si sobra"})
            elif facturada:
                res["cambios_facturados"].append(info | {"cambio": "ya no está en la Excel (o ha cambiado de producto)"})
            else:
                cambios[l["order_id"][0]].append((1, l["id"], {"product_uom_qty": 0, "name": ANULADA + str(l.get("name") or "")}))
                res["lineas_anuladas"].append(info | {"cambio": "ya no está en la Excel (o ha cambiado de producto)"})
    # freno de seguridad: si de golpe hubiera que anular muchas líneas, algo raro pasa (Excel a medio editar, hoja
    # movida…). No se anula nada y se avisa en el correo.
    revisadas = sum(1 for l in lineas if l["product_id"] and str(l["pickup_date"] or "")[:10] >= desde.isoformat())
    if not cfg.get("sin_freno") and len(res["lineas_anuladas"]) > max(MAX_ANULAR, revisadas * 0.1):
        # se avisan en el correo con un botón para relanzar el proceso y aplicarlas cuando se hayan revisado
        res["anulaciones_frenadas"] = res["lineas_anuladas"]
        res["lineas_anuladas"] = []
        cambios = {oid: [c for c in cmds if not str(c[2].get("name", "")).startswith(ANULADA)] for oid, cmds in cambios.items()}
        cambios = {oid: c for oid, c in cambios.items() if c}
    if not real:
        return
    hechos = set()
    for oid, cmds in cambios.items():
        if t0 is not None and time.time() - t0 > limite_s + 8:
            # sin tiempo en esta llamada: lo que falta se corrige en la siguiente (n8n vuelve a llamar) o mañana
            res["restantes"] = max(res.get("restantes") or 0, 1)
            break
        try:
            try:
                odoo("sale.order", "write", [[oid], {"order_line": cmds}])
            except Exception as e:  # pedido bloqueado: se desbloquea, se corrige y se vuelve a bloquear
                if "bloque" not in str(e).lower() and "lock" not in str(e).lower():
                    raise
                odoo("sale.order", "action_unlock", [[oid]])
                odoo("sale.order", "write", [[oid], {"order_line": cmds}])
                odoo("sale.order", "action_lock", [[oid]])
            hechos.add(oid)
        except Exception as e:
            res["errores"].append(f"No se ha podido corregir el pedido {pedidos.get(oid, {}).get('name', oid)}: {e}")
    # en el correo solo lo que de verdad se ha cambiado en esta llamada
    nombres = {pedidos[o]["name"] for o in hechos if o in pedidos}
    res["lineas_corregidas"] = [x for x in res["lineas_corregidas"] if x["pedido"] in nombres]
    res["lineas_anuladas"] = [x for x in res["lineas_anuladas"] if x["pedido"] in nombres]


def clave_txt(k) -> str:
    return "|".join(str(x) for x in k)


def huella(valores: dict) -> str:
    """Resumen corto de los datos de una línea (para saber si la celda ha cambiado desde la noche anterior)."""
    norm = {c: _norm(c, valores.get(c, False)) for c in sorted(CAMPOS)}
    return hashlib.md5(json.dumps(norm, sort_keys=True, default=str).encode()).hexdigest()[:12]


HOJA_CONTROL = "CONTROL ARGON"  # hoja oculta: foto de la Excel de la noche anterior (clave de la línea → huella)
FILAS_CONTROL = 4000


def leer_control(ruta) -> dict | None:
    import openpyxl
    wb = openpyxl.load_workbook(ruta, read_only=True)
    if HOJA_CONTROL not in wb.sheetnames:
        return None
    res = {}
    for fila in wb[HOJA_CONTROL].iter_rows(min_row=2, max_col=2, values_only=True):
        if fila and fila[0]:
            res[str(fila[0])] = str(fila[1] or "")
    return res if res else None


def escrituras_control(ruta, huellas: dict) -> list[dict]:
    """La foto de esta noche para la próxima. Si aún no existe la hoja, se crea (oculta la noche siguiente)."""
    import openpyxl
    wb = openpyxl.load_workbook(ruta, read_only=True)
    if HOJA_CONTROL not in wb.sheetnames:
        return [{"metodo": "POST", "hoja": HOJA_CONTROL, "ruta": "worksheets/add", "cuerpo": {"name": HOJA_CONTROL}}]
    escr = []
    if wb[HOJA_CONTROL].sheet_state == "visible":
        escr.append({"hoja": HOJA_CONTROL, "ruta": f"worksheets('{HOJA_CONTROL}')", "cuerpo": {"visibility": "Hidden"}})
    filas = [["Clave (producto|fecha|contenedor)", "Huella · no tocar: la usa el proceso de las 5:00"]]
    filas += [[k, v] for k, v in sorted(huellas.items())][:FILAS_CONTROL - 1]
    filas += [["", ""]] * (FILAS_CONTROL - len(filas))
    escr.append({"hoja": HOJA_CONTROL, "celda": f"A1:B{FILAS_CONTROL}", "valores": filas})
    return escr


def distribuciones_de_productos(odoo, servicios, cfg: dict) -> dict:
    """producto → analytic_distribution de su modelo de distribución (sin contacto, de la empresa o compartido)."""
    ids = sorted({s.producto_id for s in servicios if s.producto_id})
    if not ids:
        return {}
    modelos = odoo("account.analytic.distribution.model", "search_read",
                   [[["product_id", "in", ids], ["partner_id", "=", False]]],
                   fields=["product_id", "company_id", "analytic_distribution"], order="id")
    res = {}
    for m in modelos:
        if m["company_id"] and m["company_id"][0] != cfg["empresa_id"]:
            continue
        res.setdefault(m["product_id"][0], dict(m["analytic_distribution"] or {}))
    return res


def procesar(ruta_excel: str, cfg: dict, real: bool, odoo=None, desde: dt.date | None = None, limite_s: float = 20.0,
             hoy: dt.date | None = None):
    """Solo lleva a Odoo lo que ya ha pasado (celdas anteriores a hoy); lo demás es planificación."""
    desde = desde or dt.date.fromisoformat(cfg.get("fecha_inicio", "2026-10-15"))
    hoy = hoy or dt.date.today()
    if odoo is None:
        # Variables propias de ARGON: las ODOO_* de Vercel son las de producción de la app de conductores
        faltan = [v for v in ("ARGON_ODOO_URL", "ARGON_ODOO_DB", "ARGON_ODOO_USER", "ARGON_ODOO_PASSWORD") if not os.environ.get(v)]
        if faltan:
            raise RuntimeError("Faltan variables en Vercel: " + ", ".join(faltan) + " (datos del Odoo 18 de pruebas)")
        odoo = Odoo(os.environ["ARGON_ODOO_URL"], os.environ["ARGON_ODOO_DB"], os.environ["ARGON_ODOO_USER"],
                    os.environ["ARGON_ODOO_PASSWORD"], cfg["empresa_id"])
    # 60 días antes: para saber dónde empieza cada rotación. Productos y proveedores desde su referencia en Odoo.
    F.ANALITICA_OPCIONAL = bool(cfg.get("analitica_por_producto"))
    servicios = F.calcular(ruta_excel, desde - dt.timedelta(days=60), completar=lambda t: R.completar(t, odoo), hoy=hoy)
    if cfg.get("analitica_por_producto"):
        cfg = dict(cfg, _dist_producto=distribuciones_de_productos(odoo, servicios, cfg))
    rot = preparar(servicios, desde)
    # días de cada contenedor con algún servicio sin datos: sus líneas de Odoo no se anulan mientras tanto
    # si a una rotación le falta algún dato (tren sin tarifa, destino raro…), no se anula nada de esa rotación hasta
    # que se complete: el cálculo de esos días puede estar a medias
    pendientes_rot = {s.rotacion for s in servicios if s.rotacion and s.fecha >= desde.isoformat()
                      and s.estado not in ("LISTO PARA ODOO", "INFORMATIVO")}
    protegidos = set()
    for r in pendientes_rot:
        de_r = [s for s in servicios if s.rotacion == r]
        d0 = dt.date.fromisoformat(min(s.fecha for s in de_r))
        d1 = dt.date.fromisoformat(max(s.fecha_fin or s.fecha for s in de_r))
        while d0 <= d1:
            protegidos.add((de_r[0].contenedor, d0.isoformat()))
            d0 += dt.timedelta(days=1)
    # para revisar lo ya pasado a Odoo cuenta todo lo que sale de la Excel, también las rotaciones solo informativas
    esperadas = preparar(servicios, desde, solo_con_pago=False)
    try:
        cfg = dict(cfg, _huellas_previas=leer_control(ruta_excel))
    except Exception:
        cfg = dict(cfg, _huellas_previas=None)
    res = escribir(odoo, rot, cfg, real, limite_s, protegidos, desde, esperadas)
    # foto de esta noche (clave → huella) para comparar mañana los pedidos confirmados
    if not res["restantes"]:
        try:
            eqs = {e["name"]: e["id"] for e in odoo("tms.equipment", "search_read", [[["name", "in", sorted(
                {r.split("|")[0].replace(" ", "").replace("-", "") for r in esperadas})]]], fields=["name"])}
            huellas = {}
            for r, servs in esperadas.items():
                eid = eqs.get(r.split("|")[0].replace(" ", "").replace("-", ""))
                for s in servs:
                    v = AO.linea_de(s, cfg)
                    huellas[clave_txt(clave_linea(s.producto_id, AO.utc_mediodia(s.fecha), eid))] = huella(v)
            res["escrituras_control"] = escrituras_control(ruta_excel, huellas)
        except Exception as e:
            res["errores"].append(f"No se ha podido guardar la foto de la Excel (hoja {HOJA_CONTROL}): {e}")
    res["excel"] = F.calcular.excel  # celdas que n8n completa en la Excel y referencias no encontradas
    # bloqueos de más de 7 días que cierran el pedido: recientes o que siguen (para explicarlo en el correo)
    hace7 = (hoy - dt.timedelta(days=7)).isoformat()
    res["bloqueos_largos"] = [{k: t[k] for k in ("contenedor", "inicio", "salida", "dias", "texto")} |
                              {"celda": f"'{F.L.HOJA}'!{t['celda']}"}
                              for tr in F.calcular.bloqueos.values() for t in tr
                              if t["corta"] and t["inicio"] >= desde.isoformat() and (not t["salida"] or t["salida"] >= hace7)]
    res["pendientes_de_datos"] = [{"fecha": s.fecha, "contenedor": s.contenedor, "servicio": s.servicio,
                                   "texto": s.texto, "falta": "; ".join(s.falta),
                                   "celda": f"'{F.L.HOJA}'!{s.celda}" if s.celda else None,
                                   "ir": [{"dato": f, "celda": s.ir.get(f)} for f in s.falta]}
                                  for s in servicios if s.fecha >= desde.isoformat() and s.estado == "FALTAN DATOS"
                                  and "destino del tren (aún no ha llegado)" not in s.falta]  # en camino: ya llegará
    return res
