"""Las cargas se siguen por su bulto, no por la referencia del pedido (caso real 21/12/2026: al facturar «PR NOVIEMBRE APP»
la app dejó de ver 8 cargas que seguían en la nave)."""
import pytest

from app.pr import pr_odoo as O
from app.pr import pr_reglas as R

OBS = "[PR SAICA]\nAlbarán salida: {}"


class Odoo:
    def __init__(self):
        self.pedidos = {1: {"name": "S26116056", "client_order_ref": "PR NOVIEMBRE APP", "state": "sale"},
                        2: {"name": "S26117108", "client_order_ref": "PR DICIEMBRE APP", "state": "sale"},
                        3: {"name": "S26100555", "client_order_ref": "PR NOVIEMBRE", "state": "sale"}}   # el manual
        self.bultos = {11: OBS.format("NOV-STOCK"), 12: OBS.format("NOV-TREN") + "\nTren: 91\nCaja móvil: ICR1", 13: OBS.format("DIC"),
                       14: False, 15: "[PR SAICA]\nCódigo carga Paper: S1"}   # 14 y 15: pedido manual (el 15, retocado con la app)
        self.lineas = {101: (1, 11), 102: (1, 12), 103: (2, 13), 104: (3, 14), 105: (3, 15)}

    def __call__(self, modelo, metodo, args, **kw):
        assert (modelo, metodo) in O.PERMITIDO and metodo == "search_read"
        dom = args[0]
        c = {x[0]: x[2] for x in dom if isinstance(x, list)}
        if modelo == "sale.order" and "client_order_ref" in c:
            return [{"id": i, "name": p["name"]} for i, p in self.pedidos.items() if p["client_order_ref"] in c["client_order_ref"] and p["state"] != "cancel"]
        if modelo == "sale.order":
            return [dict(self.pedidos[i], id=i) for i in c["id"]]
        if modelo == "tms.package":
            ids = [c["id"]] if isinstance(c.get("id"), int) else c.get("id") or [i for i, t in self.bultos.items() if t and "[PR SAICA]" in t and "Albarán salida:" in t]
            return [{"id": i, "name": f"PK{i}", "unload_note": self.bultos[i], "sale_line_ids": [l for l, (_, b) in self.lineas.items() if b == i]} for i in ids]
        if modelo == "sale.order.line" and "id" in c:
            return [{"id": i, "order_id": [self.lineas[i][0], ""]} for i in c["id"]]
        if modelo == "sale.order.line":
            assert ["state", "!=", "cancel"] in dom and "|" in dom
            de_app = [x[2] for x in dom if isinstance(x, list) and x[:2] == ["tms_package_ids", "in"]][0]
            return [{"id": i, "order_id": [o, self.pedidos[o]["name"]], "tms_package_ids": [b], "name": "PR", "pickup_date": "2026-11-25 08:00:00"}
                    for i, (o, b) in sorted(self.lineas.items()) if self.pedidos[o]["state"] != "cancel" and (o in c["order_id"] or b in de_app)]
        return []


@pytest.fixture(autouse=True)
def _sufijo(monkeypatch):
    monkeypatch.setenv("PR_PEDIDO_SUFIJO", " APP")


def ver(odoo):
    return {v["albaran"]: (v["pedido"], v["estado"]) for v in O.viajes(odoo, "2026-11-01")}


TODO = {"NOV-STOCK": ("S26116056", "En stock"), "NOV-TREN": ("S26116056", "Tren 91"), "DIC": ("S26117108", "En stock")}


def test_sin_cambios_igual_que_antes_y_sin_el_pedido_manual():
    assert ver(Odoo()) == TODO


@pytest.mark.parametrize("ref", ["PR NOVIEMBRE", "FACTURA NOVIEMBRE", False])
def test_se_ven_aunque_cambie_la_referencia(ref):
    odoo = Odoo()
    odoo.pedidos[1]["client_order_ref"] = ref
    assert ver(odoo) == TODO
    O.comprobar_de_app(odoo, {"id": 11})                       # y se pueden asignar a una caja
    for manual in (14, 15):
        with pytest.raises(O.ErrorPR, match="no es de la app"):
            O.comprobar_de_app(odoo, {"id": manual})


def test_carga_pasada_al_mes_siguiente():
    odoo = Odoo()
    odoo.lineas[101] = (2, 11)                                  # se mueve la línea
    assert ver(odoo)["NOV-STOCK"] == ("S26117108", "En stock")
    odoo.lineas[101], odoo.lineas[110] = (1, 11), (2, 11)       # o se hace otra con el mismo bulto y queda la vieja
    lista = [v for v in O.viajes(odoo, "2026-11-01") if v["albaran"] == "NOV-STOCK"]
    assert [(v["pedido"], v["linea_id"]) for v in lista] == [("S26117108", 110)]   # una sola vez, en el pedido nuevo


def test_pedido_cancelado_no_cuenta():
    odoo = Odoo()
    odoo.pedidos[1]["state"] = "cancel"
    assert set(ver(odoo)) == {"DIC"}


def test_marca_sin_albaran_no_es_de_la_app():
    assert R.es_carga_de_app(OBS.format("A1")) and R.es_carga_de_app("Nota\n" + OBS.format("A1"))
    assert not R.es_carga_de_app("[PR SAICA]\nCódigo carga Paper: S1") and not R.es_carga_de_app("Albarán salida: A1") and not R.es_carga_de_app(False)
