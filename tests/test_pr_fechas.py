"""Fechas de los albaranes: formato español DD/MM/AAAA (caso real 02/12/2026: «01/12/2026» leído como 12 de enero)."""
import datetime as dt

from app.pr import pr_reglas as R

HOY = dt.date(2026, 12, 2)


def test_corrige_dia_mes_cambiados():
    assert R.fecha_probable("2026-01-12", HOY) == ("2026-12-01", True)


def test_fecha_buena_no_se_toca():
    assert R.fecha_probable("2026-12-01", HOY) == ("2026-12-01", False)
    assert R.fecha_probable("2026-11-28", HOY) == ("2026-11-28", False)


def test_no_inventa_si_el_cambio_tampoco_cuadra():
    assert R.fecha_probable("2026-03-05", HOY) == ("2026-03-05", False)   # 3 de mayo tampoco es cerca de hoy
    assert R.fecha_probable("2026-01-25", HOY) == ("2026-01-25", False)   # día > 12: no puede ser mes
    assert R.fecha_probable("", HOY) == ("", False)


def test_limpiar_corrige_y_avisa():
    v = R.limpiar({"fecha": "2026-01-12", "numero_albaran": "502612000007"}, HOY)
    assert v.fecha == "2026-12-01"
    assert any("corregida a 01/12/2026" in a for a in v.avisos)


def test_comprobar_fecha():
    assert R.comprobar_fecha("2026-12-01", HOY) is None
    assert R.comprobar_fecha("2026-10-15", HOY) is None
    assert "más de dos meses" in R.comprobar_fecha("2026-01-12", HOY)
    assert "posterior a hoy" in R.comprobar_fecha("2026-12-12", HOY)


def test_punto_dia_dos_hermanas():
    # albarán real 502612T00020 (02/12/2026): punto de carga «DIA RETAIL ESPAÑA, S.A.U. CL VIAL, 8 - 2º 41700 DOS HERMANAS»
    p = R.punto_de_carga("DIA RETAIL ESPAÑA, S.A.U. CL VIAL, 8 - 2º 41700 DOS HERMANAS SEVILLA", "SAICA NATUR")
    assert p.clave == "DIA" and p.origen_id == 53454 and p.producto_id == 712 and p.precio_t == 4.72
    assert R.punto_de_carga("ALDI DOS HERMANAS SUPERMERCADOS") is None   # Dos Hermanas solo no basta
    assert R.punto_de_carga("SAICA NATUR CL LA RED 11 ALCALA DE GUADAIRA").clave == "SEVILLA"
