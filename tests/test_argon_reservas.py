import app.argon  # noqa: F401  (añade la carpeta al path)
import argon_lector as L  # noqa: E402


def test_numero_de_reserva_en_la_celda_no_es_matricula_ni_sitio():
    # el planificador escribe el nº de reserva (6 dígitos) en la celda: no es un remolque ni un sitio
    for t in ("914616", "SL MORROT 914616", "914616 MORROT", "MORROT 914616 SL"):
        n = L.norm(t)
        assert not L.RE_SOLO_CHASIS.match(n), t
        assert not L.RE_CHASIS_PREF.match(n), t
    assert L.ubicacion_de("914616", {})[0] is None
