"""Pedido de venta del mes en Odoo con lo que factura el almacén de Burriana (decisiones del usuario, 15/12/2026).

- Un pedido por cliente y mes (STINSA, tipo de venta ALMACEN), en borrador: la oficina lo revisa, confirma y factura.
- Por cada albarán de entrada: «DESCARGA ALBARAN <nº>» (palets × tarifa de manipulación) y «ESTOCAJE ALBARAN <nº> dd/mm-dd/mm nP»
  (cantidad = palets·día, precio = tarifa de almacenaje). El estocaje va siempre por albarán de entrada, también el de palets
  que entraron otros meses o que han salido este mes (hasta el día de salida, incluido).
- Por cada salida: «CARGA ALBARAN <pedido del cliente>» con el mismo producto de manipulación (palets × tarifa).
- La app recuerda qué líneas creó (config/odoo_pedidos) y al repetir el envío las actualiza; no toca las líneas puestas a mano.
  Si el pedido ya no está en borrador, no se modifica.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from . import stock_facturacion as F
from . import stock_reglas as R

MADRID = ZoneInfo("Europe/Madrid")
EMPRESA_ID = 1                    # STINSA
TIPO_VENTA_ALMACEN = 42           # sale.order.type «ALMACEN»
COMERCIAL_ID = 29                 # Noelia Barrachina Roca (la que lleva los pedidos de almacén)
PRODUCTO_MANIPULACION = 3098      # MANIPULACION ALMACEN NAVE BURRIANA
PRODUCTO_ESTOCAJE = 3102          # ESTOCAJE NAVE BURRIANA
ANALITICA = {"95671": 100}        # Almacén Burriana (ST-AL-BUR)
EDITABLE = ("draft", "sent")

# Datos de Odoo, productos y tarifas de los clientes que ya se facturan (la ficha del cliente en la app puede cambiar el
# cliente de Odoo y las tarifas). Todo se cuenta por palet (decisión 15/12/2026, también Aliplast aunque allí se hable de bobinas).
DATOS_CLIENTES = {
    "RAMINATRANS": {"odoo_partner_id": 9256, "tarifas": {"entrada_palet": 2.0, "salida_palet": 2.0, "estocaje_palet_dia": 0.20},
                    "productos": {"manipulacion": PRODUCTO_MANIPULACION, "estocaje": PRODUCTO_ESTOCAJE}},
    "ALIPLAST": {"odoo_partner_id": 19005, "tarifas": {"entrada_palet": 2.40, "salida_palet": 2.40, "estocaje_palet_dia": 0.12},
                 "productos": {"manipulacion": 2362, "estocaje": 1682}},   # MANIPULACION BOBINAS PLASTICO · ALMACENAJE DIA BURRIANA
}


def productos_cliente(c: dict) -> dict:
    """Productos de Odoo de las líneas del cliente (por defecto, los de la nave de Burriana)."""
    return {"manipulacion": PRODUCTO_MANIPULACION, "estocaje": PRODUCTO_ESTOCAJE, **((DATOS_CLIENTES.get(c["codigo"]) or {}).get("productos") or {})}


class ErrorOdoo(Exception):
    """Mensaje claro para la oficina."""


def datos_cliente(c: dict) -> tuple[int | None, dict]:
    base = DATOS_CLIENTES.get(c["codigo"]) or {}
    return c.get("odoo_partner_id") or base.get("odoo_partner_id"), {**(base.get("tarifas") or {}), **(c.get("tarifas") or {})}


def _utc(fecha: str) -> str:
    """Día (AAAA-MM-DD) a las 00:00 de Madrid, en UTC como lo guarda Odoo."""
    d = dt.datetime.fromisoformat(fecha).replace(tzinfo=MADRID)
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _ddmm(fecha: str) -> str:
    return f"{fecha[8:10]}/{fecha[5:7]}"


def lineas_mes(entradas: list[dict], salidas: list[dict], cliente: str, mes: str, hoy: dt.date, tarifas: dict,
               controles: list[dict] | None = None, productos: dict | None = None) -> list[dict]:
    """Líneas del pedido del mes: [{clave, name, product_id, product_uom_qty, price_unit, fecha}] en el orden en que van."""
    manip = (productos or {}).get("manipulacion", PRODUCTO_MANIPULACION)
    estoc = (productos or {}).get("estocaje", PRODUCTO_ESTOCAJE)
    _, detalle = F.facturacion_mensual(entradas, salidas, hoy, controles)
    detalle = [f for f in detalle if f["mes"] == mes and f["cliente"] == cliente]
    ent = {e["id"]: e for e in entradas}
    sal = {s["id"]: s for s in salidas}
    res = []
    for f in detalle:
        if f["clave"] == "entrada_palet":
            num = ent[f["documento"]]["albaran"].get("numero") or f["documento"]
            res.append({"clave": f"D|{f['documento']}", "name": f"DESCARGA ALBARAN {num}", "product_id": manip,
                        "product_uom_qty": f["cantidad"], "price_unit": tarifas.get("entrada_palet"), "fecha": f["fecha"],
                        "orden": (R.fecha_entrada(ent[f["documento"]]), f["documento"], 0)})
        elif f["clave"] == "salida_palet":
            s = sal.get(f["documento"])
            ref = (s or {}).get("referencia") or f["documento"]
            res.append({"clave": f"C|{f['documento']}", "name": f"CARGA ALBARAN {ref}", "product_id": manip,
                        "product_uom_qty": f["cantidad"], "price_unit": tarifas.get("salida_palet"), "fecha": f["fecha"],
                        "orden": (f["fecha"], f["documento"], 2)})
    estocaje: dict[str, dict] = {}
    for f in (x for x in detalle if x["clave"] == "estocaje_palet_dia"):
        g = estocaje.setdefault(f["documento"], {"palets": set(), "dias": 0, "desde": f["desde"], "hasta": f["hasta"]})
        g["palets"].add(f["palet"])
        g["dias"] += f["cantidad"]
        g["desde"], g["hasta"] = min(g["desde"], f["desde"]), max(g["hasta"], f["hasta"])
    for doc, g in estocaje.items():
        e = ent.get(doc) or {}
        nombre = "INVENTARIO " + _ddmm(R.fecha_entrada(e)) if e.get("tipo") == "inventario" else (e.get("albaran") or {}).get("numero") or doc
        res.append({"clave": f"E|{doc}", "name": f"ESTOCAJE ALBARAN {nombre} {_ddmm(g['desde'])}-{_ddmm(g['hasta'])} {len(g['palets'])}P",
                    "product_id": estoc, "product_uom_qty": g["dias"], "price_unit": tarifas.get("estocaje_palet_dia"),
                    "fecha": g["hasta"], "orden": (R.fecha_entrada(e) if e else g["desde"], doc, 1)})
    res.sort(key=lambda l: l["orden"])
    for l in res:
        del l["orden"]
    return res


def enviar_mes(odoo, guardado: dict, cliente: dict, mes: str, lineas: list[dict]) -> tuple[dict, list[str]]:
    """Crea o actualiza el pedido del mes. `guardado` = lo que la app recuerda de ese pedido ({pedido_id, lineas: {clave: id}}).
    Devuelve (nuevo `guardado`, avisos)."""
    partner, tarifas = datos_cliente(cliente)
    if not partner:
        raise ErrorOdoo(f"{cliente['nombre']} no tiene su cliente de Odoo en la ficha (Clientes del almacén).")
    falta = sorted({l["name"].split(" ")[0] for l in lineas if l["price_unit"] is None})
    if falta:
        raise ErrorOdoo(f"{cliente['nombre']} no tiene tarifa para: {', '.join(falta).lower()} (Clientes del almacén).")
    if not lineas:
        raise ErrorOdoo("No hay nada que facturar ese mes.")
    avisos = []
    pid = guardado.get("pedido_id")
    if pid:
        p = odoo("sale.order", "search_read", [[["id", "=", pid]]], fields=["name", "state"], limit=1)
        if not p:
            pid, guardado = None, {}
        elif p[0]["state"] not in EDITABLE:
            raise ErrorOdoo(f"El pedido {p[0]['name']} ya está confirmado: la app no lo cambia. Si hay que corregirlo, hazlo en Odoo.")
    a, m = mes.split("-")
    if not pid:
        pid = odoo("sale.order", "create", [{"partner_id": partner, "partner_invoice_id": partner, "partner_shipping_id": partner,
                                             "company_id": EMPRESA_ID, "type_id": TIPO_VENTA_ALMACEN, "user_id": COMERCIAL_ID,
                                             "client_order_ref": f"ALMACEN BURRIANA {F.MESES[int(m) - 1].upper()} {a}"}])
    # otros pedidos de almacén del mismo cliente en borrador (hechos a mano): que no se facture dos veces
    ini = f"{mes}-01 00:00:00"
    otros = odoo("sale.order", "search_read", [[["partner_id", "=", partner], ["type_id", "=", TIPO_VENTA_ALMACEN], ["state", "in", list(EDITABLE)],
                                                 ["id", "!=", pid], ["date_order", ">=", ini]]], fields=["name", "client_order_ref"])
    for o in otros:
        avisos.append(f"Hay otro pedido de almacén en borrador, {o['name']} «{o.get('client_order_ref') or ''}»: revisa que no se facture dos veces.")

    previas = dict(guardado.get("lineas") or {})
    existentes = {l["id"] for l in odoo("sale.order.line", "search_read", [[["order_id", "=", pid]]], fields=["id"])}
    cmds, nuevas = [], []
    for l in lineas:
        vals = {"name": l["name"], "product_id": l["product_id"], "product_uom_qty": l["product_uom_qty"], "price_unit": l["price_unit"],
                "pickup_date": _utc(l["fecha"]), "analytic_distribution": ANALITICA}
        lid = previas.pop(l["clave"], None)
        if lid in existentes:
            cmds.append((1, lid, vals))
        else:
            cmds.append((0, 0, vals))
            nuevas.append(l["clave"])
    cmds += [(2, lid, 0) for lid in previas.values() if lid in existentes]   # líneas de la app que ya no tocan (p. ej. fecha cambiada)
    odoo("sale.order", "write", [[pid], {"order_line": cmds}])
    despues = odoo("sale.order.line", "search_read", [[["order_id", "=", pid]]], fields=["id"], order="id")
    ids_nuevos = [l["id"] for l in despues if l["id"] not in existentes]
    mapa = {k: v for k, v in (guardado.get("lineas") or {}).items() if k in {l["clave"] for l in lineas} and v in existentes}
    mapa.update(zip(nuevas, ids_nuevos))
    p = odoo("sale.order", "search_read", [[["id", "=", pid]]], fields=["name", "amount_untaxed"], limit=1)[0]
    return {"pedido_id": pid, "pedido": p["name"], "importe": p["amount_untaxed"], "lineas": mapa}, avisos
