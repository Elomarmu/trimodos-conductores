"""Servicios facturables a partir de la Excel ARGON.

Convierte los movimientos en servicios (tramo de tren, carretera, trayecto con chasis propio, horas de espera,
carga, descarga…) y les pone producto, precio, proveedor, coste, conductor, tractora y remolque con las tablas
de la propia Excel: PRODUCTOS, TARIFAS, CONDUCTORES y CHASIS.

Uso:  python argon_facturacion.py ARGON.xlsx carpeta_salida [--desde 2026-10-01] [--hasta 2026-10-31]
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter

sys.path.insert(0, str(Path(__file__).parent))
import argon_lector as L  # noqa: E402

LLEGADAS = ("SITUACION", "DISPONIBLE", "CARGA", "CARGA_FALLIDA", "DESCARGA", "TRAYECTO")


@dataclass
class Servicio:
    id_servicio: str
    fecha: str
    fecha_fin: str | None
    contenedor: str
    codigo_corto: str
    servicio: str              # TREN | CARRETERA | TRAYECTO | ESPERA | CARGA | DESCARGA | <código pactado>
    origen: str | None
    destino: str | None
    via: str | None            # «CR A PORT BOU» anotado mientras el tren va en ruta
    expedicion: str | None
    cargado: str
    cantidad: float
    unidad: str
    conductor_codigo: str | None
    chasis: str | None
    texto: str
    # lo que pone la Excel (tablas)
    producto: str | None = None
    producto_id: int | None = None
    se_factura: str | None = None
    precio: float | None = None
    proveedor: str | None = None
    proveedor_id: int | None = None
    coste: float | None = None
    conductor: str | None = None
    conductor_id: int | None = None
    tractora: str | None = None
    tractora_id: int | None = None
    remolque: str | None = None
    remolque_id: int | None = None
    origen_id: int | None = None
    destino_id: int | None = None
    cancelada: bool = False
    forzar: str | None = None         # FACT / NOFACT escrito en la celda
    rotacion: str | None = None       # contenedor + fecha de la carga que abre la rotación
    analitica: dict | None = None     # analytic_distribution de la línea
    reserva: str | None = None        # nº de expedición encontrado en RESERVAS
    estado: str = ""
    falta: list = field(default_factory=list)
    notas: list = field(default_factory=list)
    celda: str | None = None          # celda de la hoja diaria donde está anotado
    ir: dict = field(default_factory=dict)  # dato que falta → celda de la Excel donde rellenarlo («'HOJA'!B5»)
    paradas: list = field(default_factory=list)  # tren: terminales por las que pasa sin «SL» [(sitio, fecha), …]
    sitio_escrito: bool = True  # DESCARGA: False si la celda pone «DESCARGA» sin sitio (por medios del cliente)
    detalle: str | None = None  # «fallida»: CARGA que no se pudo hacer · «descarga»: ESPERA (paralización) en la descarga


# ------------------------------------------------------------------ tablas de la Excel
TRAMOS, CODIGOS = "TRAMOS", "CÓDIGOS"  # hojas de la Excel simplificada
INFO_REF = "SEG"  # producto de seguimiento: en TRAMOS significa «no se cobra» (línea informativa a 0 €)
# servicios que se reconocen por una palabra escrita en la celda (no se cobran salvo que TRAMOS diga otra cosa)
PALABRAS = {"TRASVASE": "TRASVASE, TVASE", "PESAJE": "PESAR"}
ANALITICA_OPCIONAL = False  # lo fija argon_escritor.procesar según ARGON_CONFIG (analitica_por_producto)

def _num(v):
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


def _int(v):
    n = _num(v)
    return int(n) if n is not None else None


def _txt_ref(v) -> str:
    return str(v).strip() if v not in (None, "") else ""


def _filas(wb, hoja, fila_cab=3):
    if hoja not in wb.sheetnames:
        return []
    ws = wb[hoja]
    cab = [str(c.value or "").strip() for c in ws[fila_cab]]
    COLS[hoja] = {n: get_column_letter(i + 1) for i, n in enumerate(cab) if n}
    res, fin = [], fila_cab + 1
    for n, fila in enumerate(ws.iter_rows(min_row=fila_cab + 1, values_only=True), start=fila_cab + 1):
        if not any(v not in (None, "") for v in fila):
            continue
        res.append({**dict(zip(cab, fila)), "_fila": n})
        fin = n + 1
    FIN[hoja] = fin
    return res


COLS: dict = {}  # hoja → {cabecera: letra de columna}
FIN: dict = {}   # hoja → primera fila libre debajo de la tabla


def ref(hoja: str, columna: str, fila=None) -> str:
    """Celda donde rellenar un dato: la fila encontrada o, si no hay, la primera libre de la tabla."""
    letra = COLS.get(hoja, {}).get(columna, "A")
    return f"'{hoja}'!{letra}{fila or FIN.get(hoja, 4)}"


def leer_tablas(ruta) -> dict:
    wb = openpyxl.load_workbook(ruta, data_only=True)
    alias = L.leer_alias(wb)
    ids_ubic, tipos = {}, {}
    ubicaciones = _filas(wb, "UBICACIONES")
    for f in ubicaciones:
        if f.get("Ubicación normalizada"):  # también las que no tienen tipo: así se sabe que el sitio es conocido
            tipos[L.norm(f["Ubicación normalizada"])] = L.norm(f["Tipo"]) if f.get("Tipo") else ""
        if f.get("Ubicación normalizada") and _int(f.get("ID en Odoo")):
            ids_ubic[L.norm(f["Ubicación normalizada"])] = _int(f["ID en Odoo"])
    nueva = TRAMOS in wb.sheetnames  # Excel simplificada (08/12/2026): TRAMOS + CÓDIGOS, precio y coste de Odoo
    productos, tarifas = {}, []
    if nueva:
        for f in _filas(wb, TRAMOS):
            if f.get("Servicio"):
                tarifas.append({**f, "_hoja": TRAMOS, "_s": L.norm(f["Servicio"]), "_o": L.norm(f.get("Origen") or "*"),
                                "_d": L.norm(f.get("Destino") or "*"), "_c": L.norm(f.get("Cargado/Vacío") or "*"),
                                "_k": L.norm(f.get("Código") or "*")})
        for t in tarifas:  # el producto de las líneas informativas es la fila «INFORMATIVO» de TRAMOS
            if t["_s"] == "INFORMATIVO" and "INFORMATIVO" not in productos:
                productos["INFORMATIVO"] = t
        for cod, palabras in PALABRAS.items():  # trasvase, pesaje: por palabra escrita en la celda
            productos[cod] = {"Código": cod, "Palabra en la celda": palabras, "¿Se factura?": "NO"}
        conductores = {L.norm(f["Código"]): f for f in _filas(wb, CODIGOS) if f.get("Código")}
    else:
        for f in _filas(wb, "PRODUCTOS"):
            if f.get("Código"):
                productos[L.norm(f["Código"])] = f
        for f in _filas(wb, "TARIFAS"):
            if f.get("Servicio"):
                tarifas.append({**f, "_s": L.norm(f["Servicio"]), "_o": L.norm(f.get("Origen") or "*"),
                                "_d": L.norm(f.get("Destino") or "*"), "_c": L.norm(f.get("Cargado/Vacío") or "*")})
        conductores = {L.norm(f["Código"]): f for f in _filas(wb, "CONDUCTORES") if f.get("Código")}
    chasis = {str(f["Nº en la Excel"]).strip().lstrip("R"): f for f in _filas(wb, "CHASIS") if f.get("Nº en la Excel")}
    reservas = []
    for f in _filas(wb, "RESERVAS"):
        if f.get("Fecha salida") and f.get("Origen"):
            fs = f["Fecha salida"]
            fs = fs.date() if isinstance(fs, dt.datetime) else fs
            reservas.append({**f, "_fecha": fs if isinstance(fs, dt.date) else None,
                             "_o": alias.get(L.norm(f["Origen"]), L.norm(f["Origen"])),
                             "_d": alias.get(L.norm(f.get("Destino") or ""), L.norm(f.get("Destino") or "")),
                             "_c": L.norm(f.get("Contenedor") or "").replace(" ", "")})
    return {"alias": alias, "ids_ubic": ids_ubic, "tipos": tipos, "ubicaciones": ubicaciones, "productos": productos, "tarifas": tarifas,
            "conductores": conductores, "chasis": chasis, "reservas": reservas, "nueva": nueva}


DIAS_BLOQUEO_CORTA = 7  # bloqueado más de 7 días (taller, embarcado a destino…): se cierra el pedido


def bloqueos(estados, hoy: dt.date | None = None) -> dict:
    """Tramos en que cada contenedor está bloqueado (letra roja: taller, embarcado a destino…), con su duración hasta
    que vuelve a aparecer sin rojo (o hasta hoy si sigue). No cuentan las canceladas («SL CANCELADA»: la salida se
    aplaza, también va en rojo) ni lo marcado FACT."""
    hoy = hoy or dt.date.today()
    por_cont = defaultdict(list)
    for e in estados:
        por_cont[e.contenedor].append(e)
    res = {}
    for cont, lst in por_cont.items():
        lst.sort(key=lambda x: x.fecha)
        tramos, actual = [], None
        for e in lst:
            rojo = e.bloqueado and not e.cancelada and e.forzar != "FACT"
            if rojo and actual is None:
                actual = {"contenedor": cont, "inicio": e.fecha, "fin": e.fecha, "salida": None, "texto": e.texto,
                          "celda": e.celda, "ubicacion": e.ubicacion}
            elif rojo:
                actual["fin"] = e.fecha
            elif actual is not None:
                actual["salida"] = e.fecha
                tramos.append(actual)
                actual = None
        if actual is not None:
            tramos.append(actual)
        for t in tramos:
            hasta = dt.date.fromisoformat(t["salida"]) if t["salida"] else max(hoy, dt.date.fromisoformat(t["fin"]))
            t["dias"] = (hasta - dt.date.fromisoformat(t["inicio"])).days
            t["corta"] = t["dias"] > DIAS_BLOQUEO_CORTA
        if tramos:
            res[cont] = tramos
    return res


def servicios_bloqueo(bloq: dict) -> list[Servicio]:
    """Una línea de seguimiento (informativa) por cada bloqueo: el viaje por carretera al taller no lo hacemos con
    medios propios, pero queda informado en el pedido."""
    res = []
    for cont, tramos in bloq.items():
        for t in tramos:
            res.append(Servicio(
                id_servicio=f"{cont}|{t['inicio']}|BLOQUEO", fecha=t["inicio"], fecha_fin=t["salida"], contenedor=cont,
                codigo_corto="", servicio="BLOQUEO", origen=None, destino=t["ubicacion"], via=None, expedicion=None,
                cargado="", cantidad=1, unidad="servicio", conductor_codigo=None, chasis=None, texto=t["texto"],
                celda=t["celda"]))
    return res


def rotaciones(servicios: list[Servicio], bloqueados: dict | None = None) -> None:
    """Un pedido por contenedor desde la descarga anterior hasta la siguiente descarga (incluida): entra todo lo
    que pasa entre medias (vuelta en vacío, carga, tren cargado y acarreo a la planta de descarga).
    El pedido también se cierra si el contenedor queda bloqueado (letra roja) más de 7 días: lo siguiente va a un
    pedido nuevo. Un bloqueo corto (taller unos días) no rompe el viaje: solo va como línea de seguimiento."""
    bloqueados = bloqueados or {}
    por_cont = defaultdict(list)
    for sv in servicios:
        por_cont[sv.contenedor].append(sv)
    for cont, lst in por_cont.items():
        lst.sort(key=lambda x: (x.fecha, 1 if x.servicio == "DESCARGA" else 0))
        actual, descargado, ultima = f"{cont}|{lst[0].fecha}", None, lst[0].fecha
        rojos = [t["inicio"] for t in bloqueados.get(cont, []) if t["corta"]]
        for sv in lst:
            bloqueado_entre = any(ultima <= b < sv.fecha for b in rojos)
            if (descargado and sv.fecha > descargado) or bloqueado_entre:
                actual, descargado = f"{cont}|{sv.fecha}", None
            sv.rotacion = actual
            ultima = sv.fecha
            if sv.servicio == "DESCARGA":
                descargado = sv.fecha


def cruzar_reservas(servicios: list[Servicio], reservas: list) -> dict:
    """Une cada salida en tren con su reserva (mismo contenedor, misma terminal, ±2 días)."""
    usadas = set()
    for sv in servicios:
        if sv.servicio != "TREN":
            continue
        f = dt.date.fromisoformat(sv.fecha)
        cont = sv.contenedor.replace(" ", "")
        cand = [(abs((r["_fecha"] - f).days), i) for i, r in enumerate(reservas)
                if i not in usadas and r["_fecha"] and abs((r["_fecha"] - f).days) <= 2 and r["_o"] == L.norm(sv.origen or "")
                and (not r["_c"] or r["_c"] in (cont, sv.codigo_corto))]
        if sv.expedicion:
            cand = [c for c in cand if str(reservas[c[1]].get("Nº expedición") or "").strip() == sv.expedicion] or cand
        if not cand:
            continue
        _, i = min(cand)
        usadas.add(i)
        r = reservas[i]
        sv.reserva = str(r.get("Nº expedición") or "").strip() or None
        if not sv.expedicion and sv.reserva:
            sv.expedicion = sv.reserva
            sv.notas.append("nº de expedición tomado de RESERVAS")
        elif sv.expedicion and sv.reserva and sv.expedicion != sv.reserva:
            sv.notas.append(f"la Excel dice {sv.expedicion} y la reserva {sv.reserva}")
        sv._reserva = r
    sin_sl = [r for i, r in enumerate(reservas) if i not in usadas]
    return {"reservas_sin_salida": sin_sl}


# ------------------------------------------------------------------ movimientos → servicios
def construir(movs: list[dict], tipos: dict | None = None) -> list[Servicio]:
    """tipos: UBICACIONES → tipo. El tren sigue por terminales ferroviarias (LLAGOSTA → BOELLA, MADRID → CONSTANTI)
    hasta el primer sitio que no lo es, una carga, una descarga u otra salida: ese es el destino que se factura."""
    tipos = tipos or {}
    es_terminal = lambda u: tipos.get(L.norm(u or "")) in ("TERMINAL FERROVIARIA", "TERMINAL DE PASO")  # noqa: E731
    de_paso = lambda u: tipos.get(L.norm(u or "")) == "TERMINAL DE PASO"  # noqa: E731
    incluidas = set()  # salidas en tren desde una terminal de paso que ya van dentro del tramo anterior
    por_cont = defaultdict(list)
    for m in movs:
        por_cont[m["contenedor"]].append(m)
    res: list[Servicio] = []

    def nuevo(m, servicio, origen, destino, cantidad=1.0, unidad="servicio", fin=None, via=None):
        sid = f"{m['contenedor']}|{m['fecha']}|{servicio}|{origen or ''}|{destino or ''}|{m.get('referencia') or ''}"
        res.append(Servicio(
            id_servicio=sid, fecha=m["fecha"], fecha_fin=fin, contenedor=m["contenedor"], codigo_corto=m["codigo_corto"],
            servicio=servicio, origen=origen, destino=destino, via=via, expedicion=m.get("referencia"),
            cargado={"CARGADO": "Cargado", "VACIO": "Vacío"}.get(m["carga"], ""), cantidad=cantidad, unidad=unidad,
            conductor_codigo=m.get("iniciales"), chasis=m.get("chasis"), texto=m["texto"], celda=m.get("celda"),
            cancelada=bool(m.get("cancelada")), forzar=m.get("forzar")))

    for cont, lst in por_cont.items():
        lst.sort(key=lambda x: x["fecha"])
        ultimo_sitio = None
        fin_tren = ""  # hasta dónde llega el último tramo de tren ya creado
        for i, m in enumerate(lst):
            t = m["tipo"]
            if (m["bloqueado"] and not m.get("cancelada") and m.get("forzar") != "FACT") or t == "FUERA_SERVICIO":
                continue
            # Llegada con hora a otra terminal sin «SL» anotada (p. ej. MORELL → «LEIXOES 20:00»): tren deducido
            if (t == "DISPONIBLE" and ultimo_sitio and m["ubicacion"] and m["ubicacion"] != ultimo_sitio
                    and es_terminal(m["ubicacion"]) and m["fecha"] > fin_tren):
                ant = next((x for x in reversed(lst[:i]) if x["ubicacion"] == ultimo_sitio), m)
                nuevo(ant, "TREN", ultimo_sitio, m["ubicacion"], fin=m["fecha"])
                res[-1].cargado = {"CARGADO": "Cargado", "VACIO": "Vacío"}.get(m["carga"], res[-1].cargado)
                res[-1].notas.append("DEDUCIDO: no hay «SL» en la Excel; llega a otra terminal con hora")
                fin_tren = m["fecha"]
            if m.get("reexpedicion") and m["ubicacion"] and not m["bloqueado"]:
                # coge otro tren en esta terminal: tramo nuevo desde aquí. Si sigue en la misma terminal al día siguiente
                # (varios días «MORROT (REX)») sale desde el último; si luego anotan «SL» desde ahí, el tramo es ese «SL».
                sig = next((x for x in lst[i + 1:] if x["tipo"] != "CIRCULANDO"), None)
                if not (sig and sig["ubicacion"] == m["ubicacion"]):
                    t = "SALIDA_TREN"
            if t == "SALIDA_TREN" and id(m) in incluidas:
                continue
            if t == "SALIDA_TREN":
                origen = m["ubicacion"]
                destino, fin, via, paradas = None, None, [], []
                f0 = dt.date.fromisoformat(m["fecha"])
                for n in lst[i + 1:]:
                    if destino and (dt.date.fromisoformat(n["fecha"]) - f0).days > 12:
                        break  # más de 12 días: ya no es el mismo viaje
                    if n["tipo"] == "CIRCULANDO":
                        via.append(n["texto"])  # «CR A PORT BOU» = circulando a: va en la línea del tren («por …»)
                        continue
                    if n.get("llegada") and n["llegada"] != origen:
                        # «LLAG/ SL LLAGOSTA»: este tren acaba aquí ese día y sale otro (tramo nuevo, otro producto)
                        if destino and destino != n["llegada"]:
                            via.append(destino)
                        destino, fin = n["llegada"], n["fecha"]
                        break
                    if n.get("reexpedicion") and n["ubicacion"] and n["ubicacion"] != origen:
                        destino, fin = n["ubicacion"], n["fecha"]  # «MORROT REEXP»: aquí acaba este tren y sale otro
                        break
                    if n["bloqueado"]:
                        break
                    if n["tipo"] == "SALIDA_TREN" and de_paso(n["ubicacion"]) and (destino is None or destino == n["ubicacion"]
                                                                               or de_paso(destino)):
                        incluidas.add(id(n))  # «SL PORT BOU» en mitad del viaje: sigue siendo el mismo tramo
                        if destino:
                            via.append(destino)
                        destino = None
                        continue
                    if n["tipo"] in ("SITUACION", "DISPONIBLE") and n["ubicacion"] and n["ubicacion"] != origen \
                            and tipos and L.norm(n["ubicacion"]) not in tipos:
                        # sitio que no está en UBICACIONES en mitad del viaje («NARBONE»): es informativo, el tren sigue
                        via.append(n["texto"])
                        continue
                    if n["tipo"] in ("SITUACION", "DISPONIBLE"):
                        if n["ubicacion"] and n["ubicacion"] != origen or destino:
                            if destino and n["ubicacion"] != destino:
                                via.append(destino)
                                paradas.append((destino, fin))
                            destino, fin = n["ubicacion"] or destino, n["fecha"]
                            if not es_terminal(destino) and destino != origen:
                                break
                        continue
                    if destino:
                        break
                    if n["tipo"] in LLEGADAS or (n["tipo"] == "SALIDA_TREN" and n["ubicacion"] != origen):
                        destino, fin = n["ubicacion"] if n["tipo"] != "TRAYECTO" else n["origen"], n["fecha"]
                        break
                nuevo(m, "TREN", origen, destino, fin=fin, via=" · ".join(via) or None)
                res[-1].paradas = [p for p in paradas if p[0] not in (origen, destino)]
                if not res[-1].cargado:
                    # «SL» sin color de letra: va cargado si lo último que hizo fue cargar (y aún no ha descargado)
                    ult = next((x["tipo"] for x in reversed(lst[:i]) if x["tipo"] in ("CARGA", "DESCARGA")), None)
                    res[-1].cargado = "Cargado" if ult == "CARGA" else "Vacío"
                    res[-1].notas.append(f"DEDUCIDO: «SL» sin color; va {res[-1].cargado.lower()} según la rotación")
                if m.get("reexpedicion"):
                    res[-1].notas.append(f"reexpedición en {origen}: sale en otro tren")
                fin_tren = fin or m["fecha"]
            # «CR A …» (circulando a) nunca es un servicio: solo explica por dónde va el tren
            elif t == "TRAYECTO":
                nuevo(m, "TRAYECTO", m["origen"], m["ubicacion"])
            elif t == "CARGA":
                nuevo(m, "CARGA", None, m["ubicacion"])
                if m.get("horas_espera"):
                    nuevo(m, "ESPERA", None, m["ubicacion"], cantidad=m["horas_espera"], unidad="hora")
            elif t == "CARGA_FALLIDA":
                # sombreado amarillo con letra roja: fue a cargar y no pudo. Se factura como si se hubiera hecho (la
                # carga, con su tarifa: el coste del acarreo), pero el contenedor sigue vacío
                nuevo(m, "CARGA", None, m["ubicacion"])
                res[-1].detalle = "fallida"
                res[-1].notas.append("carga fallida: se factura como si se hubiera hecho")
                if m.get("horas_espera"):
                    nuevo(m, "ESPERA", None, m["ubicacion"], cantidad=m["horas_espera"], unidad="hora")
            elif t == "DESCARGA":
                nuevo(m, "DESCARGA", None, m["ubicacion"])
                # «DESCARGA» a secas: el cliente se lleva el contenedor por sus medios y no sabemos dónde descarga
                res[-1].sitio_escrito = not re.fullmatch(r"DESCARGA\W*(\d+\s*H\W*)?", L.norm(m["texto"] or "").replace("\xa0", " ").strip())
                if m.get("horas_espera"):  # «DESCARGA 3H»: paralización de 3 horas en la descarga
                    nuevo(m, "ESPERA", None, m["ubicacion"], cantidad=m["horas_espera"], unidad="hora")
                    res[-1].detalle = "descarga"
            # códigos pactados escritos en la celda (TRASVASE, PESAR…) se añaden en tarificar()
            if t not in ("SALIDA_TREN", "CIRCULANDO") and m["ubicacion"]:
                ultimo_sitio = m["ubicacion"]
            elif t == "CIRCULANDO" and m["ubicacion"]:
                ultimo_sitio = m["ubicacion"]
    return res


def codigos_pactados(movs: list[dict], tablas: dict) -> list[Servicio]:
    """Servicios por palabra clave escrita en la celda (filas de PRODUCTOS con «Palabra en la celda»)."""
    extra = []
    claves = [(L.norm(p["Palabra en la celda"]), cod) for cod, p in tablas["productos"].items()
              if p.get("Palabra en la celda")]
    for m in movs:
        t = L.norm(m["texto"])
        for palabra, cod in claves:
            for pal in [x.strip() for x in palabra.split(",") if x.strip()]:
                if re.search(rf"\b{re.escape(pal)}\b", t):
                    extra.append(Servicio(
                        id_servicio=f"{m['contenedor']}|{m['fecha']}|{cod}|{m['ubicacion'] or ''}", fecha=m["fecha"],
                        fecha_fin=None, contenedor=m["contenedor"], codigo_corto=m["codigo_corto"], servicio=cod,
                        origen=None, destino=m["ubicacion"], via=None, expedicion=m.get("referencia"),
                        cargado="", cantidad=1, unidad="servicio", conductor_codigo=m.get("iniciales"),
                        chasis=m.get("chasis"), texto=m["texto"], celda=m.get("celda")))
                    break
    return extra


def _tarifa(s: Servicio, tarifas: list, fecha: str):
    o, d = L.norm(s.origen or ""), L.norm(s.destino or "")
    mejor, puntos = None, -1
    for t in tarifas:
        if t["_s"] != s.servicio:
            continue
        k = 0
        if t.get("_hoja") == TRAMOS:
            if not (_txt_ref(t.get("Ref. producto")) or _int(t.get("ID producto"))):
                continue  # tramo aún sin producto
            cod = L.norm(s.conductor_codigo or "")
            k = 0 if t["_k"] in ("*", "") else 2 if t["_k"] == cod else -9  # acarreo: según quién lo lleva
        elif all(_num(t.get(k)) is None for k in ("Precio venta €", "Coste €")) and not t.get("Proveedor") \
                and L.norm(t.get("¿Se factura?") or "") != "NO":
            continue  # fila de tramo aún sin rellenar
        desde = t.get("Vigente desde")
        if isinstance(desde, (dt.date, dt.datetime)) and desde.strftime("%Y-%m-%d") > fecha:
            continue
        c = {"Cargado": "CARGADO", "Vacío": "VACIO"}.get(s.cargado, "")
        p = (2 if t["_o"] == o else 0 if t["_o"] == "*" else -9) + (2 if t["_d"] == d else 0 if t["_d"] == "*" else -9) \
            + (1 if t["_c"] == c else 0 if t["_c"] in ("*", "") else -9) + k
        if p >= 0 and p > puntos:
            mejor, puntos = t, p
    return mejor


def _col_ref(hoja, col_ref, col_id):
    """La columna de referencia (la que se rellena a mano) si la tabla ya la tiene; si no, la del ID."""
    return col_ref if col_ref in COLS.get(hoja, {}) else col_id


def donde_rellenar(s: Servicio, falta: list, p_fila, t, cond: dict, tablas: dict) -> dict:
    """Para cada dato que falta, la celda de la Excel donde se rellena (para el enlace del correo)."""
    t_fila = t.get("_fila") if t else None
    hoja_dia = f"'{L.HOJA}'!{s.celda}" if s.celda else None
    ch = tablas["chasis"].get((s.chasis or "").lstrip("R")) or {}
    ir = {}
    for f in falta:
        if f == "pactar si se factura":
            ir[f] = ref("PRODUCTOS", "¿Se factura?", p_fila)
        elif f == "producto":
            # el tren lleva un producto por tramo: se rellena en TARIFAS (la fila del tramo o una nueva)
            h = "TARIFAS" if (t_fila or s.servicio == "TREN") else "PRODUCTOS"
            ir[f] = ref(h, _col_ref(h, "Ref. producto", "ID producto"), t_fila if h == "TARIFAS" else p_fila)
        elif f == "cuenta analítica":
            ir[f] = ref("TARIFAS", "Cuenta analítica (ID)", t_fila) if t_fila else ref("PRODUCTOS", "Cuenta analítica (ID)", p_fila)
        elif f == "precio":
            ir[f] = ref("TARIFAS", "Precio venta €", t_fila)
        elif f == "coste":
            ir[f] = ref("TARIFAS", "Coste €", t_fila)
        elif f == "proveedor":
            ir[f] = ref("TARIFAS", _col_ref("TARIFAS", "Ref./NIF proveedor", "ID proveedor"), t_fila)
        elif f.startswith("ficha de proveedor"):
            ir[f] = ref("CONDUCTORES", _col_ref("CONDUCTORES", "Ref./NIF proveedor", "ID proveedor"), cond.get("_fila"))
        elif f.startswith("conductor "):
            ir[f] = ref("CONDUCTORES", "ID conductor en Odoo" if cond else "Código", cond.get("_fila"))
        elif f.startswith("chasis "):
            ir[f] = ref("CHASIS", "ID remolque en Odoo" if ch else "Nº en la Excel", ch.get("_fila"))
        elif f == "crear en Odoo el producto informativo":
            ir[f] = ref("PRODUCTOS", "ID producto", tablas["productos"].get("INFORMATIVO", {}).get("_fila"))
        elif hoja_dia:  # destino del tren, confirmar la salida, código de conductor…: en la propia celda del día
            ir[f] = hoja_dia
    return ir


def partir_trenes(servicios: list[Servicio], tablas: dict) -> list[Servicio]:
    """Un tren que sigue de una terminal a otra sin «SL» (AMBERES → LLAGOSTA → BOELLA) es un solo tramo. Si ese
    tramo no tiene tarifa pero sí la tienen las dos partes (AMBERES → LA LLAGOSTA y LA LLAGOSTA → LA BOELLA), se
    factura en dos líneas, cada una con su producto, como se ha hecho siempre en Odoo."""
    from dataclasses import replace
    nuevos = []
    for s in servicios:
        if s.servicio != "TREN" or not s.paradas or not s.destino or _tarifa(s, tablas["tarifas"], s.fecha):
            continue
        for sitio, fecha in s.paradas:
            a = replace(s, destino=sitio, fecha_fin=fecha)
            b = replace(s, origen=sitio, fecha=fecha or s.fecha, notas=list(s.notas), falta=[], ir={}, paradas=[], via=None,
                        expedicion=None, reserva=None,
                        id_servicio=f"{s.contenedor}|{fecha or s.fecha}|TREN|{sitio}|{s.destino}|")
            if _tarifa(a, tablas["tarifas"], a.fecha) and _tarifa(b, tablas["tarifas"], b.fecha):
                fin = s.fecha_fin
                s.destino, s.fecha_fin, s.paradas = sitio, fecha, []
                s.via = None
                s.notas.append(f"tren partido en {sitio}: sigue en otro tramo hasta {b.destino}")
                b.fecha_fin = fin
                b.notas.append(f"sigue desde {sitio} sin «SL» (tramo partido del tren de {s.origen})")
                nuevos.append(b)
                break
    servicios.extend(nuevos)
    return servicios


def _tarifa_paso(s: Servicio, tablas: dict):
    """Sale desde una terminal de paso (SL ZGZA → LEIXOES): vale la tarifa del mismo destino si solo hay una."""
    if s.servicio != "TREN" or tablas["tipos"].get(L.norm(s.origen or "")) != "TERMINAL DE PASO":
        return None
    c = {"Cargado": "CARGADO", "Vacío": "VACIO"}.get(s.cargado, "")
    cand = [x for x in tablas["tarifas"] if x["_s"] == "TREN" and x["_d"] == L.norm(s.destino or "")
            and x["_c"] in (c, "*", "") and (x.get("ID producto") or _txt_ref(x.get("Ref. producto")))]
    if cand and len({x.get("ID producto") or _txt_ref(x.get("Ref. producto")) for x in cand}) == 1:
        s.notas.append(f"tarifa de {cand[0].get('Origen')} → {s.destino}: sale desde una terminal de paso")
        return cand[0]
    return None


def _motivo_informativo(s: Servicio, cond: dict) -> str | None:
    """Por qué un servicio va como línea informativa (a 0 €), o None si se cobra."""
    if s.servicio == "BLOQUEO":
        return f"bloqueado ({s.texto})"
    if s.forzar == "NOFACT":
        return "marcado NOFACT en la celda"
    if s.forzar == "FACT":
        s.se_factura = "SÍ"
        if s.cancelada:
            s.notas.append("cancelada pero se factura (FACT)")
        return None
    if s.cancelada:
        return "cancelada"
    if s.servicio == "CARRETERA":
        return "la hace CVA y la cobra a Carburos"
    if s.servicio == "DESCARGA":
        return "descarga por medios del cliente"  # siempre línea de seguimiento: la descarga no la hacemos nosotros
    if L.norm(cond.get("Tipo") or "").startswith("INFORMATIVO"):
        return f"lo lleva {cond.get('Nombre') or cond.get('Nombre en Odoo') or s.conductor_codigo} y no lo facturamos nosotros"
    if s.se_factura == "NO":
        return "no se factura"
    return None


def _informativo(s: Servicio, motivo: str, tablas: dict) -> None:
    info = tablas["productos"].get("INFORMATIVO", {})
    s.producto, s.producto_id = info.get("Producto en Odoo"), _int(info.get("ID producto"))
    s.precio, s.coste, s.proveedor, s.proveedor_id = 0.0, 0.0, None, None
    s.conductor = s.conductor_id = s.tractora = s.tractora_id = None
    s.cantidad, s.unidad = 1.0, "servicio"
    s.notas.append(f"Informativo: {motivo}")
    s.falta = [] if s.producto_id else ["crear en Odoo el producto informativo"]
    s.ir = {f: ref(TRAMOS if tablas.get("nueva") else "PRODUCTOS", "Ref. producto", info.get("_fila")) for f in s.falta}
    s.estado = "INFORMATIVO"


def _tarificar_nueva(s: Servicio, tablas: dict) -> None:
    """Excel simplificada: TRAMOS dice el producto (y el proveedor del tren), el código de la celda dice quién lo lleva
    (CÓDIGOS) y Odoo manda en el precio de venta (el del producto) y en el coste (el del proveedor en el producto)."""
    precios, costes = tablas.get("precios") or {}, tablas.get("costes") or {}
    t = _tarifa(s, tablas["tarifas"], s.fecha) or _tarifa_paso(s, tablas)
    info_id = _int((tablas["productos"].get("INFORMATIVO") or {}).get("ID producto"))
    s.producto, s.producto_id = (t.get("Producto en Odoo"), _int(t.get("ID producto"))) if t else (None, None)
    es_seg = bool(t) and ((info_id and s.producto_id == info_id) or L.norm(_txt_ref(t.get("Ref. producto"))) == INFO_REF)
    s.se_factura = "NO" if es_seg or (not t and s.servicio in PALABRAS) else "SÍ"
    s.proveedor, s.proveedor_id = (t.get("Proveedor en Odoo"), _int(t.get("ID proveedor"))) if t else (None, None)
    if t and _num(t.get("Km")):
        s.cantidad, s.unidad = _num(t["Km"]), "km"
    cod = L.norm(s.conductor_codigo or "")
    c = tablas["conductores"].get(cod) if cod else None
    tipo = L.norm((c or {}).get("Tipo") or "")
    propio = bool(c) and (tipo.startswith("CONDUCTOR") or tipo == "PROPIO")
    if c and propio:
        # conductor propio: va el conductor (y su tractora), sin proveedor y coste 0
        s.conductor = c.get("Nombre en Odoo") or c.get("Nombre") or cod
        s.conductor_id = _int(c.get("ID conductor en Odoo")) or _int(c.get("ID proveedor"))
        s.tractora, s.tractora_id = c.get("Tractora habitual"), _int(c.get("ID tractora"))
        s.proveedor = s.proveedor_id = None
    elif c and not tipo.startswith("INFORMATIVO"):
        # proveedor escrito en la celda (GENT CL, acarreo de una empresa): manda sobre el del tramo
        s.proveedor, s.proveedor_id = c.get("Nombre en Odoo") or cod, _int(c.get("ID proveedor"))
        if s.servicio == "TRAYECTO":
            s.conductor = s.proveedor
    if s.chasis:
        ch = tablas["chasis"].get(s.chasis.lstrip("R"))
        if ch:
            s.remolque, s.remolque_id = ch.get("Matrícula"), _int(ch.get("ID remolque en Odoo"))
    s.origen_id = tablas["ids_ubic"].get(L.norm(s.origen or ""))
    s.destino_id = tablas["ids_ubic"].get(L.norm(s.destino or ""))
    s.precio = precios.get(s.producto_id) if s.producto_id else None
    s.coste = 0.0 if propio else costes.get((s.producto_id, s.proveedor_id)) if s.producto_id and s.proveedor_id else None
    s.analitica = None  # la pone Odoo: modelo de distribución del producto (+ LAR)

    motivo = _motivo_informativo(s, c or {})
    if motivo:
        _informativo(s, motivo, tablas)
        return
    falta = []
    if not t:
        falta.append("tramo en TRAMOS")
    elif not s.producto_id:
        falta.append("producto")
    if s.producto_id and not s.precio:
        falta.append("precio de venta en Odoo")
    if s.servicio == "TREN" and not s.destino:
        falta.append("destino del tren (aún no ha llegado)")
    if s.servicio == "TRAYECTO":
        if not cod:
            falta.append("código de conductor o proveedor")
        elif not c:
            falta.append(f"código {cod} en CÓDIGOS")
        elif propio and not s.conductor_id:
            falta.append(f"conductor {cod} en Odoo")
        if s.chasis and not s.remolque_id:
            falta.append(f"chasis {s.chasis} en CHASIS")
    elif cod and not c and s.servicio in ("CARGA", "ESPERA"):
        falta.append(f"código {cod} en CÓDIGOS")
    if not propio and not s.proveedor_id and "tramo en TRAMOS" not in falta and \
            not (s.servicio == "TRAYECTO" and not c):
        falta.append(f"proveedor de {cod} en CÓDIGOS" if c else "proveedor")
    if s.proveedor_id and s.producto_id and s.coste is None:
        falta.append("coste del proveedor en Odoo")
    if any(n.startswith("DEDUCIDO") for n in s.notas):
        falta.append("confirmar la salida en tren (no está anotada)")
    s.falta = falta
    s.ir = _donde_nueva(s, falta, t, c, tablas)
    s.estado = "LISTO PARA ODOO" if not falta else "FALTAN DATOS"


def _donde_nueva(s: Servicio, falta: list, t, c, tablas: dict) -> dict:
    """Dónde se arregla cada dato que falta: la fila de TRAMOS o CÓDIGOS, el producto en Odoo o la celda del día."""
    base = tablas.get("odoo_url") or ""
    hoja_dia = f"'{L.HOJA}'!{s.celda}" if s.celda else None
    t_fila, c_fila = (t or {}).get("_fila"), (c or {}).get("_fila")
    ch = tablas["chasis"].get((s.chasis or "").lstrip("R")) or {}
    ir = {}
    for f in falta:
        if f in ("precio de venta en Odoo", "coste del proveedor en Odoo") and base and s.producto_id:
            ir[f] = f"{base}/odoo/product.product/{s.producto_id}"  # se arregla en Odoo: precio o proveedor del producto
        elif f in ("tramo en TRAMOS", "producto"):
            ir[f] = ref(TRAMOS, "Ref. producto", t_fila)
        elif f == "proveedor":
            ir[f] = ref(TRAMOS, "Ref./NIF proveedor", t_fila)
        elif f.startswith("proveedor de ") or f.startswith("conductor "):
            ir[f] = ref(CODIGOS, "Ref./NIF en Odoo", c_fila)
        elif f.startswith("código "):
            ir[f] = ref(CODIGOS, "Código", None)
        elif f.startswith("chasis "):
            ir[f] = ref("CHASIS", "ID remolque en Odoo" if ch else "Nº en la Excel", ch.get("_fila"))
        elif hoja_dia:
            ir[f] = hoja_dia
    return ir


def tarificar(servicios: list[Servicio], tablas: dict) -> list[Servicio]:
    for s in servicios:
        if tablas.get("nueva"):
            _tarificar_nueva(s, tablas)
            continue
        p = tablas["productos"].get(s.servicio, {})
        s.producto = p.get("Producto en Odoo")
        s.producto_id = _int(p.get("ID producto"))
        s.se_factura = (p.get("¿Se factura?") or "PENDIENTE").upper()
        s.precio, s.coste = _num(p.get("Precio por defecto €")), _num(p.get("Coste por defecto €"))
        s.proveedor, s.proveedor_id = p.get("Proveedor por defecto"), _int(p.get("ID proveedor"))
        t = _tarifa(s, tablas["tarifas"], s.fecha)
        p_fila = p.get("_fila")
        if not t and s.servicio == "TREN" and tablas["tipos"].get(L.norm(s.origen or "")) == "TERMINAL DE PASO":
            # sale desde una terminal de paso (SL ZGZA → LEIXOES): vale la tarifa del mismo destino si solo hay una
            c = {"Cargado": "CARGADO", "Vacío": "VACIO"}.get(s.cargado, "")
            cand = [x for x in tablas["tarifas"] if x["_s"] == "TREN" and x["_d"] == L.norm(s.destino or "")
                    and x["_c"] in (c, "*", "") and x.get("ID producto")]
            if cand and len({x.get("ID producto") for x in cand}) == 1:
                t = cand[0]
                s.notas.append(f"tarifa de {cand[0].get('Origen')} → {s.destino}: sale desde una terminal de paso")
        if t and L.norm(t.get("¿Se factura?") or "") == "NO":
            s.se_factura = "NO"
        if t:
            s.precio = _num(t.get("Precio venta €")) if _num(t.get("Precio venta €")) is not None else s.precio
            s.coste = _num(t.get("Coste €")) if _num(t.get("Coste €")) is not None else s.coste
            s.proveedor = t.get("Proveedor") or s.proveedor
            s.proveedor_id = _int(t.get("ID proveedor")) or s.proveedor_id
            if t.get("Producto en Odoo"):
                s.producto, s.producto_id = t["Producto en Odoo"], _int(t.get("ID producto")) or s.producto_id
            if _num(t.get("Km")):
                s.cantidad, s.unidad = _num(t["Km"]), "km"
            if t.get("Cuenta analítica (ID)"):
                p = {**p, "Cuenta analítica (ID)": t["Cuenta analítica (ID)"]}
        r = getattr(s, "_reserva", None)
        if r:  # lo reservado manda sobre la tarifa: proveedor y coste reales
            s.proveedor = r.get("Proveedor") or s.proveedor
            s.proveedor_id = _int(r.get("ID proveedor")) or s.proveedor_id
            s.coste = _num(r.get("Coste €")) if _num(r.get("Coste €")) is not None else s.coste
        cuenta = p.get("Cuenta analítica (ID)")
        cuenta = str(int(cuenta)) if isinstance(cuenta, float) else str(cuenta or "").replace(" ", "").replace("+", ",")
        s.analitica = {cuenta: 100} if cuenta and cuenta.replace(",", "").isdigit() else None
        externo = False
        if s.conductor_codigo:
            c = tablas["conductores"].get(L.norm(s.conductor_codigo))
            if c and L.norm(c.get("Tipo") or "") == "EMPRESA EXTERNA":
                externo = True  # p. ej. CVA: se lo lleva otra empresa; sin conductor, va como proveedor
                s.conductor = c.get("Nombre") or s.conductor_codigo
                s.proveedor = c.get("Nombre") or s.proveedor
                s.proveedor_id = _int(c.get("ID proveedor")) or s.proveedor_id
                if s.unidad == "km" and _num(c.get("Coste por km €")) is not None:
                    s.coste = _num(c.get("Coste por km €"))
            elif c:
                s.conductor, s.conductor_id = c.get("Nombre"), _int(c.get("ID conductor en Odoo"))
                s.tractora, s.tractora_id = c.get("Tractora habitual"), _int(c.get("ID tractora"))
        if s.chasis:
            ch = tablas["chasis"].get(s.chasis.lstrip("R"))
            if ch:
                s.remolque, s.remolque_id = ch.get("Matrícula"), _int(ch.get("ID remolque en Odoo"))
        s.origen_id = tablas["ids_ubic"].get(L.norm(s.origen or ""))
        s.destino_id = tablas["ids_ubic"].get(L.norm(s.destino or ""))

        falta = []
        cond = tablas["conductores"].get(L.norm(s.conductor_codigo or "")) or {}
        motivo = None
        if s.servicio == "BLOQUEO":
            motivo = f"bloqueado ({s.texto})"
        elif s.forzar == "NOFACT":
            motivo = "marcado NOFACT en la celda"
        elif s.forzar == "FACT":
            s.se_factura = "SÍ"
            if s.cancelada:
                s.notas.append("cancelada pero se factura (FACT)")
        elif s.cancelada:
            motivo = "cancelada"
        elif s.servicio == "CARRETERA":
            motivo = "la hace CVA y la cobra a Carburos"
        elif s.servicio == "DESCARGA":
            motivo = "descarga por medios del cliente"  # siempre línea de seguimiento: la descarga no la hacemos nosotros
        elif L.norm(cond.get("Tipo") or "").startswith("INFORMATIVO"):
            motivo = f"lo lleva {cond.get('Nombre') or s.conductor_codigo} y no lo facturamos nosotros"
        elif s.se_factura == "NO":
            motivo = "no se factura"
        if motivo:
            info = tablas["productos"].get("INFORMATIVO", {})
            s.producto, s.producto_id = info.get("Producto en Odoo"), _int(info.get("ID producto"))
            s.precio, s.coste, s.proveedor, s.proveedor_id = 0.0, 0.0, None, None
            s.conductor = s.conductor_id = s.tractora = s.tractora_id = None
            s.cantidad, s.unidad = 1.0, "servicio"
            s.notas.append(f"Informativo: {motivo}")
            s.falta = [] if s.producto_id else ["crear en Odoo el producto informativo"]
            s.estado = "INFORMATIVO"
            continue
        if s.se_factura != "SÍ" and s.se_factura != "SI":
            falta.append("pactar si se factura")
        if not s.producto_id:
            falta.append("producto")
        if not s.analitica and not ANALITICA_OPCIONAL:   # opcional si la analítica la pone el producto en Odoo
            falta.append("cuenta analítica")
        if s.precio is None:
            falta.append("precio")
        if s.servicio == "TREN":
            if not s.destino:
                falta.append("destino del tren (aún no ha llegado)")
            if not s.expedicion:
                s.notas.append("sin nº de expedición (no impide facturar; sí cuadrar la factura del proveedor)")
            if not s.proveedor_id:
                falta.append("proveedor")
            if s.coste is None:
                falta.append("coste")
        if s.servicio in ("CARRETERA",) and (not s.proveedor_id and not s.conductor_id):
            falta.append("proveedor o conductor")
        if s.servicio == "TRAYECTO" and externo:
            if not s.proveedor_id:
                falta.append(f"ficha de proveedor de {s.conductor_codigo} en CONDUCTORES")
        elif s.servicio == "TRAYECTO":
            if s.conductor_codigo and not s.conductor_id:
                falta.append(f"conductor {s.conductor_codigo} en CONDUCTORES")
            if not s.conductor_codigo:
                falta.append("código de conductor")
            if s.chasis and not s.remolque_id:
                falta.append(f"chasis {s.chasis} en CHASIS")
        if any(n.startswith("DEDUCIDO") for n in s.notas):
            falta.append("confirmar la salida en tren (no está anotada)")
        s.falta = falta
        s.ir = donde_rellenar(s, falta, p_fila, t, cond, tablas)
        s.estado = "LISTO PARA ODOO" if not falta else "FALTAN DATOS"
    return servicios


def calcular(ruta, desde=None, hasta=None, completar=None, hoy: dt.date | None = None):
    """completar(tablas): opcional, completa productos y proveedores desde su referencia en Odoo antes de tarificar.
    hoy: solo cuenta lo que ya ha pasado (celdas de antes de hoy). Lo de hoy y lo siguiente es planificación de los
    operadores de tráfico: no se lleva a Odoo. Un tren que ya salió pero aún no ha llegado espera a la llegada."""
    conts, estados = L.leer(ruta)
    if hoy:
        estados = [e for e in estados if e.fecha < hoy.isoformat()]
    movs = L.movimientos(estados)
    tablas = leer_tablas(ruta)
    calcular.excel = completar(tablas) if completar else {"escrituras": [], "avisos": []}
    servs = construir(movs, tablas["tipos"]) + codigos_pactados(movs, tablas)
    bloq = bloqueos(estados, hoy)
    servs += servicios_bloqueo(bloq)
    rotaciones(servs, bloq)                 # antes de filtrar fechas: la rotación puede empezar antes
    calcular.bloqueos = bloq
    cruce = cruzar_reservas(servs, tablas["reservas"])
    if desde:
        servs = [s for s in servs if s.fecha >= desde.isoformat()]
    if hasta:
        servs = [s for s in servs if s.fecha <= hasta.isoformat()]
    servs.sort(key=lambda s: (s.fecha, s.contenedor, s.servicio))
    partir_trenes(servs, tablas)
    servs.sort(key=lambda s: (s.fecha, s.contenedor, s.servicio))
    tarificar(servs, tablas)
    calcular.cruce = cruce
    return servs


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 1
    ruta, salida = Path(argv[1]), Path(argv[2])
    desde = dt.date.fromisoformat(argv[argv.index("--desde") + 1]) if "--desde" in argv else None
    hasta = dt.date.fromisoformat(argv[argv.index("--hasta") + 1]) if "--hasta" in argv else None
    salida.mkdir(parents=True, exist_ok=True)
    servs = calcular(ruta, desde, hasta)
    filas = [asdict(s) for s in servs]
    for f in filas:
        f.pop("_reserva", None)
    (salida / "servicios.json").write_text(json.dumps(filas, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    L._csv(salida / "servicios.csv", filas)
    resumen = defaultdict(lambda: defaultdict(int))
    for s in servs:
        resumen[s.servicio][s.estado] += 1
    print(json.dumps({k: dict(v) for k, v in resumen.items()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
