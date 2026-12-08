"""Excel simplificada (TRAMOS + CÓDIGOS): Odoo manda en el precio y el coste."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "argon"))

import argon_escritor as E  # noqa: E402
import argon_facturacion as F  # noqa: E402
import argon_lector as L  # noqa: E402
import argon_referencias as R  # noqa: E402


def _tramo(s, o, d, c="", cod="", pid=None, vid=None, ref="X", km=None, fila=4):
    return {"Servicio": s, "Origen": o, "Destino": d, "Cargado/Vacío": c, "Código": cod, "Ref. producto": ref,
            "ID producto": pid, "ID proveedor": vid, "Km": km, "_hoja": "TRAMOS", "_fila": fila, "_s": L.norm(s),
            "_o": L.norm(o), "_d": L.norm(d), "_c": L.norm(c or "*"), "_k": L.norm(cod or "*")}


def _tablas():
    info = _tramo("INFORMATIVO", "*", "*", pid=9, ref="SEG", fila=20)
    tarifas = [_tramo("TREN", "LA LLAGOSTA", "AMBERES", "Vacío", pid=1, vid=100, fila=4),
               _tramo("CARGA", "*", "GENT", pid=2, fila=5),
               _tramo("CARGA", "*", "MORELL", pid=9, ref="SEG", fila=6),
               _tramo("TRAYECTO", "LA NEGRILLA", "PK ALGECIRAS", cod="*", pid=3, km=210, fila=7),
               info]
    return {"nueva": True, "tarifas": tarifas, "productos": {"INFORMATIVO": info},
            "conductores": {"CL": {"Código": "CL", "Tipo": "Proveedor", "ID proveedor": 200, "Nombre en Odoo": "CRYO", "_fila": 4},
                            "MBA": {"Código": "MBA", "Tipo": "Proveedor", "_fila": 5},
                            "JE": {"Código": "JE", "Tipo": "Conductor propio", "ID proveedor": 300, "ID conductor en Odoo": 300,
                                   "Tractora habitual": "8734KDW", "ID tractora": 7, "_fila": 6},
                            "I": {"Código": "I", "Tipo": "Proveedor", "ID proveedor": 400, "_fila": 7},
                            "CVA": {"Código": "CVA", "Tipo": "Informativo", "_fila": 8}},
            "chasis": {}, "ids_ubic": {}, "tipos": {}, "precios": {1: 901.0, 2: 690.0, 3: 1.22, 9: 0.0},
            "costes": {(1, 100): 795.5, (2, 200): 600.0, (3, 400): 1.08}, "odoo_url": "https://odoo"}


def _serv(servicio, destino, origen=None, cargado="", cod=None, fecha="2026-11-18"):
    return F.Servicio(id_servicio="x", fecha=fecha, fecha_fin=None, contenedor="AIRU 600149-6", codigo_corto="149",
                      servicio=servicio, origen=origen, destino=destino, via=None, expedicion=None, cargado=cargado,
                      cantidad=1, unidad="servicio", conductor_codigo=cod, chasis=None, texto="", celda="J100")


def test_tren_precio_y_coste_de_odoo():
    s = _serv("TREN", "AMBERES", "LA LLAGOSTA", "Vacío")
    F.tarificar([s], _tablas())
    assert s.estado == "LISTO PARA ODOO" and (s.precio, s.coste, s.proveedor_id) == (901.0, 795.5, 100)


def test_carga_en_gent_el_codigo_dice_el_proveedor():
    s = _serv("CARGA", "GENT", cod="CL")
    F.tarificar([s], _tablas())
    assert s.estado == "LISTO PARA ODOO" and (s.producto_id, s.precio, s.coste, s.proveedor_id) == (2, 690.0, 600.0, 200)


def test_carga_con_codigo_sin_proveedor_lo_pide_en_codigos():
    s = _serv("CARGA", "GENT", cod="MBA")
    F.tarificar([s], _tablas())
    ir = s.ir["proveedor de MBA en CÓDIGOS"]
    assert s.falta == ["proveedor de MBA en CÓDIGOS"] and ir.startswith("'CÓDIGOS'!") and ir.endswith("5")


def test_carga_en_morell_es_informativa():
    s = _serv("CARGA", "MORELL")
    F.tarificar([s], _tablas())
    assert s.estado == "INFORMATIVO" and s.producto_id == 9 and s.precio == 0


def test_tramo_que_no_existe_se_pide_en_tramos():
    s = _serv("TREN", "CONSTANTI", "MAJARABIQUE", "Vacío")
    F.tarificar([s], _tablas())
    assert "tramo en TRAMOS" in s.falta and s.ir["tramo en TRAMOS"].startswith("'TRAMOS'!")


def test_acarreo_con_conductor_propio_coste_cero_y_sin_proveedor():
    s = _serv("TRAYECTO", "PK ALGECIRAS", "LA NEGRILLA", cod="JE")
    F.tarificar([s], _tablas())
    assert s.estado == "LISTO PARA ODOO"
    assert (s.coste, s.proveedor_id, s.conductor_id, s.tractora_id, s.cantidad, s.unidad) == (0.0, None, 300, 7, 210, "km")


def test_acarreo_de_empresa_externa_coste_del_proveedor_en_odoo():
    s = _serv("TRAYECTO", "PK ALGECIRAS", "LA NEGRILLA", cod="I")
    F.tarificar([s], _tablas())
    assert s.estado == "LISTO PARA ODOO" and (s.precio, s.coste, s.proveedor_id) == (1.22, 1.08, 400)


def test_cva_es_informativo():
    s = _serv("TRAYECTO", "PK ALGECIRAS", "LA NEGRILLA", cod="CVA")
    F.tarificar([s], _tablas())
    assert s.estado == "INFORMATIVO"


def test_proveedor_sin_precio_en_el_producto_enlaza_a_odoo():
    t = _tablas()
    t["costes"].pop((2, 200))
    s = _serv("CARGA", "GENT", cod="CL")
    F.tarificar([s], t)
    assert s.falta == ["coste del proveedor en Odoo"] and s.ir["coste del proveedor en Odoo"] == "https://odoo/odoo/product.product/2"


def test_gent_cl_con_salida_el_mismo_dia_guarda_el_codigo():
    alias = {"GENT": "GENT", "AMBERES": "AMBERES"}
    assert L._codigo_llegada("GENT CL-SL AMBERES", alias) == "CL"


def test_precios_odoo_coste_por_proveedor_de_la_empresa():
    class Odoo:
        url, empresa = "https://odoo", 1

        def __call__(self, modelo, metodo, args, **kw):
            if modelo == "product.product":
                return [{"id": 2, "lst_price": 690.0, "product_tmpl_id": [20, ""]}]
            return [{"partner_id": [200, ""], "price": 600.0, "product_tmpl_id": [20, ""], "product_id": False, "company_id": [1, ""]},
                    {"partner_id": [500, ""], "price": 350.0, "product_tmpl_id": [20, ""], "product_id": False, "company_id": [7, ""]}]
    t = {"nueva": True, "tarifas": [_tramo("CARGA", "*", "GENT", pid=2)]}
    R.precios_odoo(t, Odoo())
    assert t["precios"] == {2: 690.0} and t["costes"] == {(2, 200): 600.0}


def test_no_duplica_lo_que_ya_se_metio_a_mano():
    s = _serv("CARGA", "GENT", cod="CL")
    s.producto_id = 2
    assert E._ya_a_mano(s, [(2, "2026-11-17")]) and not E._ya_a_mano(s, [(2, "2026-11-25")]) and not E._ya_a_mano(s, [(3, "2026-11-18")])
