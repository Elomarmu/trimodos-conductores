"""Lector de la Excel ARGON (seguimiento de contenedores de argón de Carburos).

Convierte la rejilla día × contenedor (texto + colores) en datos estructurados:
  - estado diario: una fila por día y contenedor con algo escrito
  - movimientos:   solo los cambios (lo que se enviaría a Odoo)

Uso:  python argon_lector.py ARGON.xlsx carpeta_salida [--desde 2026-10-01] [--hasta 2026-12-31]
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import re
import sys
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

import openpyxl

HOJA = "ARGON-DIA A DIA"
FILA_PREFIJO, FILA_NUMERO, FILA_TAMANO, FILA_CAPAC, FILA_BOMBA, FILA_OBS = 2, 3, 4, 5, 6, 7
PRIMERA_FILA_DIA = 8
COL_OBS_TXT = "OBS"  # columna de observaciones diarias (AH)

# Colores que usa el equipo (valores reales encontrados en la Excel)
VERDE_CARGADO = {"FF006600", "FF00B050", "FF008000"}
ROJO_BLOQUEO = {"FFFF0000", "FFEE0000", "FFC00000"}
AMARILLO_CARGA = {"FFFFFF00"}
NARANJA_DESCARGA = {"FFFF9900", "FFFFC000", "FFED7D31"}
FUERA_SERVICIO = ("OFF HIRED", "OUT OF TRAFFIC", "OUT")

RE_HORA = re.compile(r"\b(\d{1,2})[:.](\d{2})\b")
RE_REF = re.compile(r"\b(\d{6})\b")            # nº de expedición / reserva de tren (p. ej. 914616)
RE_CHASIS = re.compile(r"^(?:R)?(\d{4})(?:[A-Z]{3})?\b")  # 4154 PK ALG, R4154BBZ ...
RE_DURACION = re.compile(r"\b(\d+)\s*H\b")      # GENT W 2h -> horas de paralización en la carga o descarga
RE_ADR = re.compile(r"^ADR\b")                   # «ADR 21/09»: próxima revisión ADR (en rojo, pero no bloquea)
RE_SOLO_CHASIS = re.compile(r"^R?(\d{4,5})(?:[A-Z]{3})?$")  # solo el remolque: el contenedor está encima
# «X -- Y» o «X - Y»: dos informaciones en la misma celda
RE_DOBLE = re.compile(r"\s*--+\s*|\s+-\s+")


def sin_acentos(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")


def norm(t) -> str:
    return re.sub(r"\s+", " ", sin_acentos(str(t)).upper()).strip()


@dataclass
class Contenedor:
    columna: str
    codigo_corto: str
    prefijo: str
    numero: str
    matricula: str
    tamano: str | None
    capacidad_tm: str | None
    bomba: str | None
    observaciones: str | None


@dataclass
class Estado:
    fecha: str
    contenedor: str
    codigo_corto: str
    texto: str
    tipo: str                 # SITUACION | TRAYECTO | DISPONIBLE | SALIDA_TREN | CIRCULANDO | CARGA | CARGA_FALLIDA | DESCARGA | FUERA_SERVICIO
    ubicacion: str | None
    hora: str | None
    referencia: str | None
    chasis: str | None
    origen: str | None        # trayectos con chasis propio: «NEG-PK ALG»
    iniciales: str | None     # código del conductor que lleva el contenedor («JE», «MG»…)
    horas_espera: int | None  # «GENT W 2h»: horas de espera adicionales a facturar
    carga: str                # CARGADO | VACIO | SIN_COLOR
    bloqueado: bool
    comentario: str | None
    celda: str
    avisos: list = field(default_factory=list)
    cancelada: bool = False   # «ROZ CL CANCELADA»
    forzar: str | None = None  # «FACT» = facturar aunque esté cancelada o en rojo · «NOFACT» = no facturar
    llegada: str | None = None  # «LLAG/ SL LLAGOSTA»: llega a LA LLAGOSTA y ese mismo día sale en otro tren
    reexpedicion: bool = False  # «MORROT REX» / «(REX)» / «-REX» / «REEXP»: en esa terminal coge otro tren (tramo nuevo)
    info: list = field(default_factory=list)  # lo informativo de la celda que no cuenta («ADR 21/09»)


def _gris(rgb: str | None) -> bool:
    """Sombreado gris = sábado, domingo o festivo: no significa nada para el proceso."""
    if not rgb:
        return False
    r, g, b = (int(rgb[i:i + 2], 16) for i in (2, 4, 6))
    return max(r, g, b) - min(r, g, b) <= 0x10 and max(r, g, b) < 0xF8


def separar_info(texto: str) -> tuple[str, list]:
    """Quita de la celda lo que es solo informativo:
    · «???»: indicación para los planificadores, no aporta nada.
    · «ADR 21/09»: fecha de la próxima revisión ADR (va en rojo, pero el contenedor no está bloqueado).
    Las indicaciones separadas por guion («MORELL -- ADR 21/09») son dos informaciones: se mira cada una por separado.
    Devuelve (texto que cuenta, informaciones quitadas)."""
    t = re.sub(r"\?+", " ", str(texto).replace("\xa0", " "))
    partes = [x.strip() for x in RE_DOBLE.split(t)]
    info = [x for x in partes if RE_ADR.match(norm(x))]
    quedan = [x for x in partes if x and x not in info]
    return " - ".join(quedan).strip(), info


def color_rgb(color, tema: dict) -> str | None:
    """Devuelve el color como ARGB aproximado (resuelve colores de tema con su tinte)."""
    if color is None:
        return None
    if color.type == "rgb" and color.rgb and color.rgb != "00000000":
        return str(color.rgb).upper()
    if color.type == "theme" and color.theme is not None:
        base = tema.get(color.theme)
        if not base:
            return None
        r, g, b = (int(base[i:i + 2], 16) for i in (0, 2, 4))
        t = color.tint or 0
        f = (lambda x: x * (1 + t)) if t < 0 else (lambda x: x + (255 - x) * t)
        return "FF%02X%02X%02X" % tuple(round(f(x)) for x in (r, g, b))
    return None


def es_marron(rgb: str | None) -> bool:
    # marrón = tema «accent2» oscurecido (ED7D31 al -50 % → 773F19) u otros marrones parecidos
    if not rgb:
        return False
    r, g, b = (int(rgb[i:i + 2], 16) for i in (2, 4, 6))
    return r > g > b and r < 0xC0 and r - b > 0x30


def es_verde(rgb: str | None) -> bool:
    """Letra verde = cargado. Cualquier tono de verde (oscuro, claro, el del tema de Excel…), no solo los tres
    habituales: en los días sombreados (sábados, domingos y festivos) a veces se escribe con otro verde."""
    if not rgb:
        return False
    if rgb in VERDE_CARGADO:
        return True
    r, g, b = (int(rgb[i:i + 2], 16) for i in (2, 4, 6))
    return g >= 0x60 and g - r >= 0x28 and g - b >= 0x20


def _rojizo(rgb: str | None) -> bool:
    if not rgb:
        return False
    r, g, b = (int(rgb[i:i + 2], 16) for i in (2, 4, 6))
    return r >= 0xB0 and g < 0x40 and b < 0x40


def leer_tema(wb) -> dict:
    orden = ["lt1", "dk1", "lt2", "dk2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6"]
    xml = wb.loaded_theme.decode("utf-8") if wb.loaded_theme else ""
    res = {}
    for i, n in enumerate(orden):
        m = re.search(rf"<a:{n}>.*?(?:srgbClr val=\"|lastClr=\")([0-9A-Fa-f]{{6}})", xml, re.S)
        if m:
            res[i] = m.group(1).upper()
    return res


def leer_alias(wb) -> dict:
    """Tabla UBICACIONES de la propia Excel (texto que se escribe → ubicación normalizada)."""
    alias = {}
    if "UBICACIONES" in wb.sheetnames:
        ws = wb["UBICACIONES"]
        for fila in ws.iter_rows(min_row=4, values_only=True):
            if fila[0] and fila[1]:
                alias[norm(fila[0])] = norm(fila[1])
    return alias


RE_CHASIS_PREF = re.compile(r"^R?(\d{4,5})(?:[A-Z]{3})?\s+")
RE_INICIALES = re.compile(r"\s+([A-Z]{1,3})$")


RE_NOFACT = re.compile(r"\bNO ?FACT\b")
RE_FACT = re.compile(r"\bFACT\b")
RE_CANCEL = re.compile(r"\b(CANCELAD[OA]|ANULAD[OA])\b")
# Reexpedición (coge otro tren en esa terminal): REX, (REX), -REX, REEX, REEXP… Al normalizar se escribe «REX».
RE_REEX = re.compile(r"(?<![A-Z])RE?EXP?(?![A-Z])")
# «LLAG/ SL LLAGOSTA», «MORROT/SL MORROT 944944», «MORROT/SL 927108»: llega a un sitio y el mismo día sale en tren
RE_LLEGA_SALE = re.compile(r"^(.+?)\s*[/\-\u2013]\s*(SL\b.*)$")  # «LLAG/ SL LLAGOSTA», «GENT MBA - SL AMBERES»


def llega_y_sale(texto: str, alias: dict) -> tuple[str | None, str]:
    """(sitio de llegada, texto de la salida «SL …» con su terminal) o (None, texto tal cual)."""
    m = RE_LLEGA_SALE.match(norm(texto))
    if not m:
        return None, texto
    salida = m.group(2).strip()
    if m.group(1).strip() == "LL":
        # «LL-SL MORROT»: ese día llega en tren a MORROT y sale en tren de MORROT
        return ubicacion_de(salida, alias)[0], salida
    llegada = ubicacion_de(m.group(1), alias)[0]
    if llegada and not re.sub(r"^SL\s*", "", RE_REF.sub("", salida)).strip():
        salida = re.sub(r"^SL", f"SL {m.group(1).strip()}", salida, count=1)  # «MORROT/SL 927108» → sale de MORROT
    return llegada, salida


def _codigo_llegada(texto: str, alias: dict) -> str | None:
    """«GENT CL-SL AMBERES»: el código que va pegado al sitio de llegada (CL = quién hace la carga)."""
    m = RE_LLEGA_SALE.match(norm(texto))
    return ubicacion_de(m.group(1), alias)[2] if m else None


def marcas(texto: str) -> tuple[bool, str | None]:
    """Códigos de facturación escritos en la celda: CANCELADA, FACT (facturar) y NOFACT (no facturar)."""
    t = norm(texto)
    forzar = "NOFACT" if RE_NOFACT.search(t) else "FACT" if RE_FACT.search(t) else None
    return bool(RE_CANCEL.search(t)), forzar


def _limpia(t: str) -> str:
    t = RE_NOFACT.sub("", t)
    t = RE_FACT.sub("", t)
    t = RE_CANCEL.sub("", t)
    t = RE_REEX.sub("", t)
    t = RE_HORA.sub("", t)
    t = RE_REF.sub("", t)
    t = RE_DURACION.sub("", t)
    t = re.sub(r"^(SL|CR|LL)\s+(A\s+)?", "", t)   # LL = llegada
    t = re.sub(r"\(.*?\)|\*", "", t)
    t = re.sub(r"^(DESCARGA|CARGA)\b\s*", "", t)
    return re.sub(r"\s+", " ", t).strip(" -/")


def _sitio(t: str, alias: dict) -> tuple[str, str | None]:
    """Sitio normalizado y, si sobra al final, iniciales de 1-3 letras (p. ej. conductor JE)."""
    t = t.strip(" -/")
    if t in alias:
        return alias[t], None
    m = RE_INICIALES.search(t)
    if m and t[:m.start()].strip() in alias:
        return alias[t[:m.start()].strip()], m.group(1)
    return t, None


def ubicacion_de(texto: str, alias: dict) -> tuple[str | None, str | None, str | None]:
    """Devuelve (ubicación, origen, iniciales).
    «4154 PK ALG» → PK ALGECIRAS (chasis aparte); «4154 NEG-PK ALG JE» → trayecto LA NEGRILLA → PK ALGECIRAS."""
    t = _limpia(texto)
    t = RE_CHASIS_PREF.sub("", t)
    if not t:
        return None, None, None
    if t in alias:
        return alias[t], None, None
    if "-" in t:
        a, b = [x.strip() for x in t.split("-", 1)]
        oa, _ = _sitio(a, alias)
        db, ini = _sitio(b, alias)
        if oa in alias.values() and db in alias.values():
            return db, oa, ini
    u, ini = _sitio(t, alias)
    return u, None, ini


def contenedores(ws) -> list[Contenedor]:
    res = []
    for c in range(2, ws.max_column + 1):
        pref, num = ws.cell(FILA_PREFIJO, c).value, ws.cell(FILA_NUMERO, c).value
        if not pref or not num or norm(num) in ("D", "OBS"):
            continue
        p = norm(pref)
        m = re.match(r"([A-Z]{4})\s*\(?\s*(\d+)?\s*\)?", p)
        prefijo = m.group(1) if m else p[:4]
        corto = m.group(2) if m and m.group(2) else ""
        numero = norm(num)
        res.append(Contenedor(
            columna=openpyxl.utils.get_column_letter(c), codigo_corto=corto, prefijo=prefijo,
            numero=numero, matricula=f"{prefijo} {numero}",
            tamano=str(ws.cell(FILA_TAMANO, c).value or "") or None,
            capacidad_tm=str(ws.cell(FILA_CAPAC, c).value or "") or None,
            bomba=str(ws.cell(FILA_BOMBA, c).value or "") or None,
            observaciones=str(ws.cell(FILA_OBS, c).value or "") or None))
    return res


def fechas(ws) -> dict[int, dt.date]:
    """Fecha de cada fila. Usa la fecha real si la hay; si no (Excel antigua con días sueltos)
    cuenta días seguidos desde la primera fecha completa."""
    res, base = {}, None
    for r in range(PRIMERA_FILA_DIA, ws.max_row + 1):
        v = ws.cell(r, 1).value
        if v is None:
            continue
        if base is None:
            if not isinstance(v, (dt.datetime, dt.date)):
                continue
            base = (v.date() if isinstance(v, dt.datetime) else v, r)
        res[r] = base[0] + dt.timedelta(days=r - base[1])
        if isinstance(v, (dt.datetime, dt.date)):
            real = v.date() if isinstance(v, dt.datetime) else v
            if real != res[r] and real.replace(year=res[r].year) == res[r]:
                pass  # año mal escrito en la Excel (p. ej. 1-ene-2024 en vez de 2025): se corrige
    return res


def interpretar(texto: str, celda, tema, alias) -> tuple[str, str | None, str | None, str | None, str | None, str, bool, list]:
    t = norm(texto)
    avisos = []
    relleno = celda.fill.fgColor if celda.fill and celda.fill.fill_type == "solid" else None
    fondo = color_rgb(relleno, tema) if relleno is not None else None
    letra = color_rgb(celda.font.color, tema) if celda.font else None

    if t.startswith(FUERA_SERVICIO):
        tipo = "FUERA_SERVICIO"
    elif t.startswith("SL ") or t == "SL":
        tipo = "SALIDA_TREN"
    elif t.startswith("CR ") or t.startswith("CR-"):
        tipo = "CIRCULANDO"  # «CR A PORT BOU» = circulando a: el tren pasa por ahí, no es un servicio
    elif fondo in AMARILLO_CARGA or re.match(r"CARGA\b", t):
        tipo = "CARGA"   # «CARGA» a secas: carga pero no se sabe dónde
    elif fondo in NARANJA_DESCARGA or t.startswith("DESCARGA"):
        tipo = "DESCARGA"
    elif RE_HORA.search(t):
        tipo = "DISPONIBLE"
    else:
        tipo = "SITUACION"
    if RE_SOLO_CHASIS.match(t):
        ubic, origen, ini = None, None, None   # solo el remolque: el contenedor está encima (el color dice cómo va)
    else:
        ubic, origen, ini = (None, None, None) if tipo == "FUERA_SERVICIO" else ubicacion_de(t, alias)
    if origen and tipo == "SITUACION":
        tipo = "TRAYECTO"

    hora = None
    if (m := RE_HORA.search(t)):
        hora = f"{int(m.group(1)):02d}:{m.group(2)}"
    ref = (m.group(1) if (m := RE_REF.search(t)) else None)
    chasis = (m.group(1) if (m := RE_CHASIS_PREF.match(t) or RE_SOLO_CHASIS.match(t)) else None)

    if es_verde(letra):
        carga = "CARGADO"
    elif es_marron(letra):
        carga = "VACIO"
    else:
        carga = "SIN_COLOR"
    bloqueado = letra in ROJO_BLOQUEO or _rojizo(letra)   # letra roja (negrita o no) = bloqueado
    if bloqueado and fondo in AMARILLO_CARGA and tipo == "CARGA":
        # sombreado amarillo con letra roja = carga fallida: fue a cargar y no pudo (no es un bloqueo)
        tipo, bloqueado, carga = "CARGA_FALLIDA", False, "VACIO"
    if bloqueado:
        carga = "SIN_COLOR"
    if tipo == "CARGA" and carga == "VACIO":
        avisos.append("Carga marcada con letra de vacío")
    if fondo and fondo not in AMARILLO_CARGA | NARANJA_DESCARGA and not _gris(fondo) and fondo != "FFFFFFFF":
        avisos.append(f"Fondo no reconocido {fondo}")
    return tipo, ubic, hora, ref, chasis, origen, ini, carga, bloqueado, avisos


def leer(ruta: str | Path, desde: dt.date | None = None, hasta: dt.date | None = None):
    wb = openpyxl.load_workbook(ruta)
    ws = wb[HOJA]
    tema, alias = leer_tema(wb), leer_alias(wb)
    conts = contenedores(ws)
    conocidas = set(alias.values())
    dias = fechas(ws)
    estados: list[Estado] = []
    for r, f in dias.items():
        if (desde and f < desde) or (hasta and f > hasta):
            continue
        for k in conts:
            celda = ws[f"{k.columna}{r}"]
            if celda.value is None or not str(celda.value).strip():
                continue
            valor, info = separar_info(celda.value)
            if not valor:
                continue  # solo «ADR …» o «???»: informativo; sigue valiendo la situación anterior
            llegada, texto_int = llega_y_sale(valor, alias)
            tipo, ubic, hora, ref, chasis, origen, ini, carga, bloq, avisos = interpretar(texto_int, celda, tema, alias)
            if info and bloq:
                bloq = False  # el rojo es por la fecha ADR, no un bloqueo
            if llegada and interpretar(valor, celda, tema, alias)[0] != "SALIDA_TREN" and \
                    (relleno := (celda.fill.fgColor if celda.fill and celda.fill.fill_type == "solid" else None)) is not None \
                    and color_rgb(relleno, tema) in AMARILLO_CARGA:
                # «GENT MBA - SL AMBERES» en una celda de carga: carga en GENT MBA y ese mismo día sale en tren de
                # AMBERES, cargado (aunque la letra no esté en verde)
                estados.append(Estado(
                    fecha=f.isoformat(), contenedor=k.matricula, codigo_corto=k.codigo_corto,
                    texto=str(celda.value).strip(), tipo="CARGA", ubicacion=llegada, hora=None, referencia=None,
                    chasis=None, origen=None, iniciales=_codigo_llegada(valor, alias), horas_espera=None, carga="CARGADO",
                    bloqueado=False,
                    cancelada=marcas(celda.value)[0], forzar=marcas(celda.value)[1], comentario=None,
                    celda=celda.coordinate, avisos=[], reexpedicion=False, llegada=None))
                llegada, carga = None, "CARGADO"
            if llegada and llegada not in conocidas and ubic and llegada.replace(" ", "") in ubic.replace(" ", ""):
                llegada = ubic  # «LLAG/ SL LLAGOSTA»: LLAG es la abreviatura de la misma terminal de salida
            if ubic and alias and ubic not in conocidas and not bloq:  # en rojo el texto es el motivo, no un sitio
                avisos.append("Sitio no está en UBICACIONES")
            estados.append(Estado(
                fecha=f.isoformat(), contenedor=k.matricula, codigo_corto=k.codigo_corto,
                texto=str(celda.value).strip(), tipo=tipo, ubicacion=ubic, hora=hora, referencia=ref,
                chasis=chasis, origen=origen, iniciales=ini,
                horas_espera=(int(m.group(1)) if tipo in ("CARGA", "CARGA_FALLIDA", "DESCARGA")
                              and (m := RE_DURACION.search(norm(valor))) else None),
                carga=carga, bloqueado=bloq, cancelada=marcas(celda.value)[0], forzar=marcas(celda.value)[1],
                comentario=(celda.comment.text.split(":", 1)[-1].strip() if celda.comment else None),
                celda=celda.coordinate, avisos=avisos,
                reexpedicion=bool(RE_REEX.search(norm(valor))), llegada=llegada, info=info))
    return conts, estados


def movimientos(estados: list[Estado]) -> list[dict]:
    """Un movimiento cada vez que cambia algo relevante del contenedor respecto al día anterior anotado."""
    ultimo: dict[str, tuple] = {}
    res = []
    ubic_previa: dict[str, str | None] = {}
    for e in sorted(estados, key=lambda x: (x.contenedor, x.fecha)):
        if not e.ubicacion and e.tipo == "DESCARGA":
            e.ubicacion = ubic_previa.get(e.contenedor)  # «DESCARGA» a secas = donde estaba
        if e.tipo not in ("SALIDA_TREN", "CIRCULANDO", "TRAYECTO") and e.ubicacion:
            ubic_previa[e.contenedor] = e.ubicacion
        elif e.tipo in ("CIRCULANDO", "TRAYECTO") and e.ubicacion:
            ubic_previa[e.contenedor] = e.ubicacion
        clave = (e.tipo, e.ubicacion, e.origen, e.hora, e.referencia, e.carga, e.bloqueado, e.horas_espera, e.iniciales,
                 e.cancelada, e.forzar)
        anterior = ultimo.get(e.contenedor)
        if anterior is None or anterior[0] != clave:
            d = asdict(e)
            d["situacion_anterior"] = anterior[1] if anterior else None
            d["id_evento"] = f"{e.contenedor}|{e.fecha}|{e.tipo}|{e.ubicacion}|{e.referencia or ''}"
            res.append(d)
        ultimo[e.contenedor] = (clave, e.ubicacion)
    return res


def _csv(ruta: Path, filas: list[dict]):
    if not filas:
        return
    with ruta.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(filas[0].keys()), delimiter=";")
        w.writeheader()
        for f in filas:
            w.writerow({k: ("; ".join(v) if isinstance(v, list) else v) for k, v in f.items()})


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 1
    ruta, salida = Path(argv[1]), Path(argv[2])
    desde = hasta = None
    if "--desde" in argv:
        desde = dt.date.fromisoformat(argv[argv.index("--desde") + 1])
    if "--hasta" in argv:
        hasta = dt.date.fromisoformat(argv[argv.index("--hasta") + 1])
    salida.mkdir(parents=True, exist_ok=True)
    conts, estados = leer(ruta, desde, hasta)
    movs = movimientos(estados)
    _csv(salida / "contenedores.csv", [asdict(c) for c in conts])
    _csv(salida / "estado_diario.csv", [asdict(e) for e in estados])
    _csv(salida / "movimientos.csv", movs)
    (salida / "movimientos.json").write_text(json.dumps(movs, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"contenedores": len(conts), "estados": len(estados), "movimientos": len(movs)}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
