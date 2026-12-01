"""Ruta con IA (modelo falso): los datos del guion de la declaración real llegan aunque el modelo los escriba a su manera."""

import asyncio
import json

import pytest

from app.agents import asistente
from tests.test_llm_simulado import _Falso, con_llm  # noqa: F401


@pytest.mark.parametrize("valor_modelo", ["27/08/2026", "2026-08-27", "27 de agosto de 2026", "2026-08-27T00:00:00", None])
def test_fecha_con_ia(con_llm, valor_modelo):
    anotar = [] if valor_modelo is None else [{"campo": "fecha_presentacion", "valor": valor_modelo}]
    con_llm(_Falso(lambda m: json.dumps({"respuesta": "Listo, lo anoté.", "anotar": anotar})))
    r = asyncio.run(asistente.responder(asistente.TurnoChat(mensaje="la presenté el 27 de agosto de 2026")))
    assert str(r.respuestas.fecha_presentacion) == "2026-08-27"


@pytest.mark.parametrize("valor_modelo", [False, "false", "No", "no", 0, None])
def test_componente_con_ia(con_llm, valor_modelo):
    anotar = [] if valor_modelo is None else [{"campo": "restar_componente_inflacionario", "valor": valor_modelo}]
    con_llm(_Falso(lambda m: json.dumps({"respuesta": "Listo, lo anoté.", "anotar": anotar})))
    r = asyncio.run(asistente.responder(asistente.TurnoChat(mensaje="no restes el componente inflacionario, déjalo como la sugerida")))
    assert r.respuestas.restar_componente_inflacionario is False


@pytest.mark.parametrize("anotar", [
    [{"campo": "rendimientos_financieros", "valor": 124004}],
    [{"campo": "rendimientos_financieros", "valor": "124.004"}],
    [{"campo": "rendimientos_financieros", "valor": 124004, "periodo": "anual"}],
    [],
])
def test_rendimientos_con_ia(con_llm, anotar):
    con_llm(_Falso(lambda m: json.dumps({"respuesta": "Listo, lo anoté.", "anotar": anotar})))
    r = asyncio.run(asistente.responder(asistente.TurnoChat(mensaje="me pagaron 124.004 de intereses de un CDT en el año")))
    assert r.respuestas.rendimientos_financieros == 124_004
