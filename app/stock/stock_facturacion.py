"""Base de la futura facturación del almacén de Burriana en Odoo (todavía NO se envía nada a Odoo).

Cada palet verificado en una entrada y cada palet cargado en una salida es un movimiento. De ahí salen las tres cosas que se
facturarán al cliente: manipulación de entrada, manipulación de salida y estocaje (palets × días en el almacén).
Cuando llegue el momento, `lineas_facturables` es lo que se convierte en líneas de pedido/factura de Odoo (cliente →
`odoo_partner_id` de su ficha en `config/clientes`; concepto → producto de servicio). Las tarifas viven fuera de este
módulo (por cliente: {"entrada_palet": €, "salida_palet": €, "estocaje_palet_dia": €}); sin tarifa, el importe queda vacío.
"""
from __future__ import annotations

import datetime as dt

from . import stock_reglas as R


def movimientos(entradas: list[dict], salidas: list[dict], controles: list[dict] | None = None) -> list[dict]:
    """Una fila por palet: {fecha, tipo «ENTRADA»|«SALIDA», cliente, ref, lote, sscc, palet_id, kg, documento, inventario}.
    `inventario` marca las entradas manuales de inventario y las bajas de un control: cuentan para el estocaje, no son manipulación."""
    res = []
    for e in entradas:
        if e["estado"] != R.ENTRADA_CERRADA:
            continue
        for p in R.activos(e):
            if p["estado"] == "ok" or p.get("aceptado"):
                res.append({"fecha": R.fecha_entrada(e), "tipo": "ENTRADA", "cliente": e["cliente"]["codigo"], "ref": p["ref"], "lote": p["lote"],
                            "sscc": p["sscc"], "palet_id": p["id"], "kg": p["kg"], "documento": e["id"], "inventario": e.get("tipo") == "inventario"})
    for s in salidas:
        if s["estado"] != R.SALIDA_CARGADA:
            continue
        for p in R.palets_salida(s):
            res.append({"fecha": R.fecha_salida(s), "tipo": "SALIDA", "cliente": s["cliente"]["codigo"], "ref": p["ref"], "lote": p["lote"],
                        "sscc": p["sscc"], "palet_id": p["palet_id"], "kg": p["kg"], "documento": s["id"], "inventario": False})
    por_id = {p["id"]: (e, p) for e in entradas for p in R.activos(e)}
    for c in controles or []:   # palets dados de baja en un control de inventario: dejan de contar para el estocaje
        if c.get("estado") != R.CONTROL_CERRADO:
            continue
        for pid in c.get("bajas") or []:
            if pid in por_id:
                e, p = por_id[pid]
                res.append({"fecha": (c.get("cerrado") or c["creada"])[:10], "tipo": "SALIDA", "cliente": e["cliente"]["codigo"], "ref": p["ref"], "lote": p["lote"],
                            "sscc": p["sscc"], "palet_id": pid, "kg": p["kg"], "documento": c["id"], "inventario": True})
    return sorted(res, key=lambda m: (m["fecha"], m["tipo"] != "ENTRADA", m["documento"], m["palet_id"] or ""))


def estocaje(entradas: list[dict], salidas: list[dict], desde: str, hasta: str, controles: list[dict] | None = None) -> dict[str, int]:
    """Palets-día por cliente entre dos fechas (ambas incluidas). Un palet cuenta desde el día de su entrada hasta el
    día de su salida, ambos incluidos (entrar y salir el mismo día = 1 día)."""
    mov = movimientos(entradas, salidas, controles)
    entra = {m["palet_id"]: m for m in mov if m["tipo"] == "ENTRADA"}
    sale = {m["palet_id"]: m for m in mov if m["tipo"] == "SALIDA"}
    ini, fin = dt.date.fromisoformat(desde), dt.date.fromisoformat(hasta)
    res: dict[str, int] = {}
    for pid, m in entra.items():
        a = max(ini, dt.date.fromisoformat(m["fecha"]))
        s = sale.get(pid)
        b = min(fin, dt.date.fromisoformat(s["fecha"])) if s else fin
        if b >= a:
            res[m["cliente"]] = res.get(m["cliente"], 0) + (b - a).days + 1
    return res


def lineas_facturables(entradas: list[dict], salidas: list[dict], desde: str, hasta: str, tarifas: dict[str, dict] | None = None,
                       controles: list[dict] | None = None) -> list[dict]:
    """[{cliente, concepto, cantidad, unidad, precio, importe}] del periodo (el importe es None si el cliente no tiene tarifa)."""
    tarifas = tarifas or {}
    cuentas: dict[tuple[str, str], int] = {}
    for m in movimientos(entradas, salidas, controles):
        if desde <= m["fecha"] <= hasta and not m["inventario"]:
            clave = (m["cliente"], "entrada_palet" if m["tipo"] == "ENTRADA" else "salida_palet")
            cuentas[clave] = cuentas.get(clave, 0) + 1
    for cli, dias in estocaje(entradas, salidas, desde, hasta, controles).items():
        cuentas[(cli, "estocaje_palet_dia")] = dias
    nombres = {"entrada_palet": ("Manipulación de entrada", "palet"), "salida_palet": ("Manipulación de salida", "palet"),
               "estocaje_palet_dia": ("Estocaje", "palet·día")}
    res = []
    for (cli, concepto), cantidad in sorted(cuentas.items()):
        precio = (tarifas.get(cli) or {}).get(concepto)
        res.append({"cliente": cli, "concepto": nombres[concepto][0], "clave": concepto, "cantidad": cantidad, "unidad": nombres[concepto][1],
                    "precio": precio, "importe": round(cantidad * precio, 2) if precio is not None else None})
    return res


# ---- facturación mensual (hoja FACTURACIÓN del libro de control) --------------------------------------------------------
# Se factura a fin de mes:
#   · Manipulación: cada palet que entra (descarga) y cada palet que sale (carga), en el mes del movimiento.
#   · Almacenaje: días naturales de cada palet dentro del mes. Desde el día de entrada (o el 1 si ya estaba) hasta fin de mes,
#     o hasta su salida si sale ese mes. Cuentan el día de entrada y el de salida (entrar y salir el mismo día = 1 día); un
#     palet que cruza de mes no se cobra dos veces el mismo día porque cada mes cuenta solo sus días. Decisión 15/12/2026.
#     Las entradas manuales de inventario y las bajas de un control no son manipulación.

CONCEPTOS = {"entrada_palet": ("Manipulación entrada (descarga)", "palet"), "salida_palet": ("Manipulación salida (carga)", "palet"),
             "estocaje_palet_dia": ("Almacenaje", "palet·día")}
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def _mes(d: dt.date) -> str:
    return f"{d.year}-{d.month:02d}"


def _fin_mes(d: dt.date) -> dt.date:
    sig = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return sig - dt.timedelta(days=1)


def nombre_mes(mes: str) -> str:
    a, m = mes.split("-")
    return f"{MESES[int(m) - 1].capitalize()} {a}"


def facturacion_mensual(entradas: list[dict], salidas: list[dict], hoy: dt.date, controles: list[dict] | None = None,
                        tarifas: dict[str, dict] | None = None) -> tuple[list[dict], list[dict]]:
    """(resumen, detalle) de lo que hay que facturar cada mes, hasta hoy.
    resumen: [{mes, cliente, concepto, clave, cantidad, unidad, precio, importe, provisional}] (una línea por mes, cliente y concepto).
    detalle: [{mes, cliente, concepto, clave, documento, fecha, palet, ref, lote, desde, hasta, motivo, cantidad}]
      (manipulación: una fila por documento con sus palets; almacenaje: una fila por palet y mes)."""
    tarifas = tarifas or {}
    mov = movimientos(entradas, salidas, controles)
    detalle: list[dict] = []
    manip: dict[tuple, dict] = {}
    for m in mov:
        if m["inventario"] or m["fecha"] > hoy.isoformat():
            continue
        clave = "entrada_palet" if m["tipo"] == "ENTRADA" else "salida_palet"
        k = (m["fecha"][:7], m["cliente"], clave, m["documento"])
        f = manip.setdefault(k, {"mes": k[0], "cliente": m["cliente"], "concepto": CONCEPTOS[clave][0], "clave": clave, "documento": m["documento"],
                                 "fecha": m["fecha"], "palet": "", "ref": "", "lote": "", "desde": "", "hasta": "", "motivo": "", "cantidad": 0})
        f["cantidad"] += 1
        f["fecha"] = min(f["fecha"], m["fecha"])
    detalle += manip.values()

    sale = {m["palet_id"]: m for m in mov if m["tipo"] == "SALIDA"}
    for m in (x for x in mov if x["tipo"] == "ENTRADA"):
        entra = dt.date.fromisoformat(m["fecha"])
        s = sale.get(m["palet_id"])
        ultimo = dt.date.fromisoformat(s["fecha"]) if s else hoy   # último día que cuenta (el de salida también)
        ultimo = min(ultimo, hoy)
        d = entra.replace(day=1)
        while d <= ultimo:
            ini, fin = max(entra, d), min(_fin_mes(d), ultimo)
            if fin >= ini:
                sale_este_mes = bool(s) and fin == ultimo and _mes(dt.date.fromisoformat(s["fecha"])) == _mes(d)
                if sale_este_mes:
                    motivo = f"salida {s['documento']} el {dt.date.fromisoformat(s['fecha']):%d/%m/%Y}"
                elif fin == _fin_mes(d):
                    motivo = "en el almacén a fin de mes"
                else:
                    motivo = f"mes en curso: contado hasta hoy ({hoy:%d/%m/%Y})"
                detalle.append({"mes": _mes(d), "cliente": m["cliente"], "concepto": CONCEPTOS["estocaje_palet_dia"][0], "clave": "estocaje_palet_dia",
                                "documento": m["documento"], "fecha": m["fecha"], "palet": m["palet_id"], "ref": m["ref"], "lote": m["lote"],
                                "desde": ini.isoformat(), "hasta": fin.isoformat(), "motivo": motivo, "cantidad": (fin - ini).days + 1,
                                # documento al que se carga este almacenaje: la salida si el palet sale ese mes; si no, su entrada
                                "factura_en": s["documento"] if sale_este_mes else m["documento"]})
            d = _fin_mes(d) + dt.timedelta(days=1)

    orden = list(CONCEPTOS)
    detalle.sort(key=lambda f: (f["mes"], f["cliente"], orden.index(f["clave"]), f["fecha"], f["documento"], f["palet"]))
    en_curso = _mes(hoy)
    resumen: dict[tuple, dict] = {}
    for f in detalle:
        r = resumen.setdefault((f["mes"], f["cliente"], f["clave"]), {"mes": f["mes"], "cliente": f["cliente"], "concepto": f["concepto"], "clave": f["clave"],
                               "cantidad": 0, "unidad": CONCEPTOS[f["clave"]][1], "provisional": f["mes"] == en_curso and hoy != _fin_mes(hoy)})
        r["cantidad"] += f["cantidad"]
    res = []
    for r in resumen.values():
        precio = (tarifas.get(r["cliente"]) or {}).get(r["clave"])
        res.append(dict(r, precio=precio, importe=round(r["cantidad"] * precio, 2) if precio is not None else None))
    return res, detalle


def por_documento(entradas: list[dict], salidas: list[dict], hoy: dt.date, controles: list[dict] | None = None) -> list[dict]:
    """Lo que factura cada albarán de entrada o de salida en cada mes (sin palets sueltos):
      · Salida: palets cargados (movimiento) y el almacenaje de esos palets en el mes, hasta el día de salida incluido
        (desde el día 1, o desde su entrada si entraron ese mes).
      · Entrada: palets descargados (movimiento, en su mes) y el almacenaje de sus palets que siguen en la nave a fin de mes
        (o hasta hoy en el mes en curso). Una entrada de meses anteriores con palets en la nave sale cada mes solo con almacenaje.
    [{mes, cliente, documento, tipo, referencia, fecha, movimientos, palets_estocaje, dias, provisional}]"""
    _, detalle = facturacion_mensual(entradas, salidas, hoy, controles)
    info = {e["id"]: ("Inventario" if e.get("tipo") == "inventario" else "Entrada", e["albaran"].get("numero") or "", R.fecha_entrada(e)) for e in entradas}
    info |= {x["id"]: ("Salida", x.get("referencia") or "", R.fecha_salida(x)) for x in salidas}
    info |= {c["id"]: ("Control inventario", "", (c.get("cerrado") or c.get("creada") or "")[:10]) for c in controles or []}
    filas: dict[tuple[str, str], dict] = {}

    def fila(mes, cliente, doc):
        tipo, ref, fecha = info.get(doc, ("", "", ""))
        return filas.setdefault((mes, doc), {"mes": mes, "cliente": cliente, "documento": doc, "tipo": tipo, "referencia": ref, "fecha": fecha,
                                             "movimientos": 0, "palets_estocaje": 0, "dias": 0, "provisional": mes == _mes(hoy) and hoy != _fin_mes(hoy)})
    for f in detalle:
        if f["clave"] == "estocaje_palet_dia":
            r = fila(f["mes"], f["cliente"], f["factura_en"])
            r["palets_estocaje"] += 1
            r["dias"] += f["cantidad"]
        else:
            fila(f["mes"], f["cliente"], f["documento"])["movimientos"] += f["cantidad"]
    return sorted(filas.values(), key=lambda r: (r["mes"], r["cliente"], r["fecha"], r["documento"]))


# ---- marcado de «facturado» (se guarda en la app, documento config/facturado; la Excel solo lo muestra) ------------------
# Cada línea a facturar es un albarán de entrada o salida en un mes: clave «AAAA-MM|documento».
# Hoy se marca a mano desde la app; cuando se pasen los pedidos a Odoo, se marcará solo con el pedido creado.

def clave(mes: str, documento: str) -> str:
    return f"{mes}|{documento}"


# Meses que se facturaron a mano en Odoo antes de pasar pedidos desde la app: cuentan como facturados y no se pueden pasar.
# Aliplast: noviembre de 2026 lo mete Noelia a mano (el inventario se hizo a mano); desde diciembre, con la app (15/12/2026).
FACTURADO_A_MANO = {("ALIPLAST", "2026-11"): "Facturado a mano en Odoo"}


def a_mano(cliente: str, mes: str) -> str:
    """Texto si ese mes de ese cliente se factura a mano (fuera de la app); «» si no."""
    return FACTURADO_A_MANO.get((cliente, mes), "")


def con_facturado(filas: list[dict], facturado: dict[str, dict]) -> list[dict]:
    """Añade a cada fila de `por_documento` su clave y si está facturada ({facturado, fecha_facturado, referencia_factura})."""
    res = []
    for r in filas:
        k = clave(r["mes"], r["documento"])
        f = facturado.get(k) or ({"referencia": a_mano(r["cliente"], r["mes"])} if a_mano(r["cliente"], r["mes"]) else {})
        res.append(dict(r, clave=k, facturado=bool(f), fecha_facturado=f.get("fecha", ""), referencia_factura=f.get("referencia", "")))
    return res


def estado_resumen(filas: list[dict]) -> dict[tuple[str, str], str]:
    """«Sí», «No» o «Parcial (x de y)» por (mes, cliente), a partir de las filas por albarán con `facturado`."""
    grupos: dict[tuple[str, str], list[bool]] = {}
    for r in filas:
        grupos.setdefault((r["mes"], r["cliente"]), []).append(r["facturado"])
    return {k: "Sí" if all(v) else "No" if not any(v) else f"Parcial ({sum(v)} de {len(v)} albaranes)" for k, v in grupos.items()}
