"""Motor tributario determinista.

Aquí NO hay IA: cada cifra sale de una regla del Estatuto Tributario cuyo parámetro
vive en el archivo de reglas del año (data/reglas/agAAAA.json).
"""

import math
from datetime import date
from typing import Any

from app.tax import formulario
from app.tax import reglas as repo_reglas
from app.tax.modelos import (
    Alerta,
    DatosDeclaracion,
    Linea,
    Liquidacion,
    Obligacion,
    Resumen,
    Seccion,
    TopeObligacion,
    Vencimiento,
)


def cop(valor: float) -> str:
    """Formato de pesos colombianos: $1.234.567"""
    return "$" + f"{valor:,.0f}".replace(",", ".")


def _redondear(valor: float, multiplo: int = 1000) -> float:
    """La DIAN aproxima los valores del formulario al múltiplo de mil más cercano."""
    if multiplo <= 1:
        return round(valor)
    return float(int(math.floor(valor / multiplo + 0.5)) * multiplo)


def impuesto_tabla_241(renta_gravable: float, uvt: float, tabla: list[dict[str, Any]]) -> float:
    base_uvt = max(renta_gravable, 0) / uvt
    for tramo in tabla:
        hasta = tramo["hasta_uvt"]
        if hasta is None or base_uvt <= hasta:
            impuesto_uvt = (base_uvt - tramo["base_uvt"]) * tramo["tarifa"] + tramo["impuesto_fijo_uvt"]
            return max(impuesto_uvt, 0) * uvt
    return 0.0


def _pct_cesantias(salario_promedio: float, uvt: float, tabla: list[dict[str, Any]]) -> float:
    if salario_promedio <= 0:
        return 1.0
    en_uvt = salario_promedio / uvt
    for tramo in tabla:
        if tramo["hasta_uvt"] is None or en_uvt <= tramo["hasta_uvt"]:
            return tramo["exento_pct"]
    return 0.0


def _meses_o_fraccion(desde: date, hasta: date) -> int:
    if hasta <= desde:
        return 0
    meses = (hasta.year - desde.year) * 12 + (hasta.month - desde.month)
    if hasta.day > desde.day:
        meses += 1
    return max(meses, 1)


def _uvt(n: float) -> str:
    return f"{n:,.0f}".replace(",", ".")


class _Calculo:
    """Una liquidación completa para una opción de independiente dada."""

    def __init__(self, d: DatosDeclaracion, r: dict[str, Any], opcion_ind: str, adicional: float = 0.0, dep_solo_72: bool = False):
        self.d = d
        self.r = r
        self.uvt = float(r["uvt"])
        self.opcion_ind = opcion_ind
        # Sin salarios, cada dependiente da derecho a una sola de las dos deducciones (num. 1.1.2 art. 1.2.1.20.3 DUR,
        # Decreto 2231 de 2023): o el 10 % del art. 387 o 72 UVT. Con esto se usa 72 UVT para todos.
        self.dep_solo_72 = dep_solo_72
        self.adicional = adicional  # rentas gravables (casilla 96): la renta por comparación patrimonial
        self.secciones: list[Seccion] = []
        self.alertas: list[Alerta] = []
        self.valores: dict[str, Any] = {}  # cifras intermedias para el formulario 210

    def u(self, cantidad_uvt: float) -> float:
        return cantidad_uvt * self.uvt

    # ---------- Cédula general ----------
    def cedula_general(self) -> dict[str, float]:
        d, cg = self.d, self.r["cedula_general"]
        lab, ind, cap, nl, ded = d.laboral, d.independiente, d.capital, d.no_laborales, d.deducciones
        ex, per = d.exterior, d.perdidas
        con_costos = self.opcion_ind == "costos"

        # Las rentas del exterior van en la misma subcédula que las del país (residentes: renta mundial, art. 9 ET)
        ingresos_lab = lab.salarios_y_pagos_laborales + lab.cesantias_e_intereses + ex.salarios
        vol_rais = min(
            lab.aportes_voluntarios_rais,
            ingresos_lab * cg["aportes_voluntarios_rais_pct"],
            self.u(cg["aportes_voluntarios_rais_tope_uvt"]),
        )
        incr_lab = lab.aportes_obligatorios_pension + lab.aportes_obligatorios_salud + vol_rais
        neto_lab = max(ingresos_lab - incr_lab, 0)

        ingresos_ind = ind.honorarios_y_servicios + ex.honorarios
        incr_ind = ind.aportes_obligatorios_pension + ind.aportes_obligatorios_salud
        neto_ind = max(ingresos_ind - incr_ind, 0)
        # Los costos se declaran completos: si pasan de los ingresos queda una pérdida (casillas 55, 71 y 88)
        costos_ind_total = ind.costos_gastos_procedentes if con_costos else 0.0
        costos_ind = min(costos_ind_total, neto_ind)

        ingresos_cap = cap.rendimientos_financieros + cap.arrendamientos + cap.regalias_y_otros + ex.rentas_capital
        # Componente inflacionario (art. 38 ET): un beneficio opcional; la declaración sugerida de la DIAN no lo resta
        componente = cap.rendimientos_financieros * cg["componente_inflacionario_rendimientos_pct"]
        incr_cap = componente if cap.restar_componente_inflacionario else 0.0
        costos_cap_total = cap.costos_gastos_procedentes
        costos_cap = min(costos_cap_total, max(ingresos_cap - incr_cap, 0))
        ece_cap = ex.ece_rentas_pasivas_capital
        neto_cap = max(ingresos_cap - incr_cap - costos_cap, 0) + ece_cap

        ingresos_nl = nl.ingresos + ex.otras_rentas
        incr_nl = min(nl.ingresos_no_constitutivos, ingresos_nl)
        costos_nl_total = nl.costos_gastos_procedentes
        costos_nl = min(costos_nl_total, ingresos_nl - incr_nl)
        ece_nl = ex.ece_rentas_pasivas_no_laborales
        neto_nl = max(ingresos_nl - incr_nl - costos_nl, 0) + ece_nl

        perdidas_ejercicio = {
            "43": max(costos_ind_total - neto_ind, 0) if con_costos else 0.0,
            "cap": max(costos_cap_total - max(ingresos_cap - incr_cap, 0), 0),
            "nl": max(costos_nl_total - (ingresos_nl - incr_nl), 0),
        }

        ingresos_total = ingresos_lab + ingresos_ind + ingresos_cap + ingresos_nl
        incr_total = incr_lab + incr_ind + incr_cap + incr_nl
        ingreso_neto = max(ingresos_total - incr_total, 0)

        # Subcédulas como en el formulario 210. Los honorarios van con las rentas de trabajo
        # (casilla 32) si toman el 25 % exento, o en su propia sección (casilla 43) si restan costos.
        rl_trab = neto_lab + (0 if con_costos else neto_ind)
        rl_43 = max(neto_ind - costos_ind, 0) if con_costos else 0.0
        renta_liquida = rl_trab + rl_43 + neto_cap + neto_nl

        ingresos_trabajo = ingresos_lab + ingresos_ind
        hay_trabajo = ingresos_trabajo > 0

        # Deducciones y rentas exentas sujetas al límite del 40 % (1.340 UVT desde 2023; 5.040 UVT antes)
        dep_387 = 0.0
        solo_72 = self.dep_solo_72 and ingresos_lab <= 0
        if ded.dependientes >= 1 and hay_trabajo and not solo_72:
            dep_387 = min(ingresos_trabajo * cg["dependiente_art387_pct"], self.u(cg["dependiente_art387_tope_uvt"]))
        prepagada = min(ded.medicina_prepagada, self.u(cg["medicina_prepagada_tope_uvt"])) if hay_trabajo else 0
        intereses = min(ded.intereses_vivienda, self.u(cg["intereses_vivienda_tope_uvt"]))
        icetex = min(ded.intereses_icetex, self.u(cg.get("intereses_icetex_tope_uvt", 100)))
        gmf = ded.gmf_pagado * cg["gmf_deducible_pct"]
        afc = min(
            ded.aportes_voluntarios_afc_fpv,
            ingresos_total * cg["aportes_voluntarios_afc_fpv_pct"],
            self.u(cg["aportes_voluntarios_afc_fpv_tope_uvt"]),
        )
        pct_ces = _pct_cesantias(lab.salario_promedio_mensual_6m, self.uvt, cg["cesantias_exencion_por_salario_promedio_uvt"])
        cesantias_exentas = lab.cesantias_e_intereses * pct_ces

        # A qué subcédula se imputa cada beneficio (casillas 35-40, 47-52, 63-68 y 80-85). Los de
        # trabajo (dependiente, prepagada, cesantías, 25 %) van a las rentas de trabajo; los demás,
        # a las rentas de trabajo hasta donde alcance su renta líquida y lo que sobre, a las siguientes.
        sub = {k: {"afc": 0.0, "otras_exentas": 0.0, "intereses": 0.0, "otras_deducciones": 0.0} for k in ("trab", "43", "cap", "nl")}
        rl = {"trab": rl_trab, "43": rl_43, "cap": neto_cap, "nl": neto_nl}
        propia = "trab" if rl_trab > 0 or not con_costos else "43"
        sub[propia]["otras_deducciones"] += dep_387 + prepagada
        sub["trab"]["otras_exentas"] += cesantias_exentas
        usado = {k: sum(v.values()) for k, v in sub.items()}
        for nombre, casilla, valor in (("afc", "afc", afc), ("intereses", "intereses", intereses), ("gmf", "otras_deducciones", gmf), ("icetex", "otras_deducciones", icetex)):
            resto = valor
            for k in ("trab", "43", "cap", "nl"):
                cabe = max(rl[k] - usado[k], 0)
                poner = min(resto, cabe)
                if poner > 0:
                    sub[k][casilla] += poner
                    usado[k] += poner
                    resto -= poner
            if resto > 0:  # no cabe en ninguna: queda en trabajo (la ley no deja restarlo)
                sub[propia][casilla] += resto
                usado[propia] += resto

        # 25 % exento sobre lo que queda de las rentas de trabajo (num. 10 art. 206 ET)
        base_trabajo_25 = rl_trab
        otras = dep_387 + prepagada + intereses + gmf + icetex + afc + cesantias_exentas
        base_25 = max(base_trabajo_25 - usado["trab"], 0)
        exenta_25 = min(base_25 * cg["renta_exenta_laboral_pct"], self.u(cg["renta_exenta_laboral_tope_uvt"]))
        sub["trab"]["otras_exentas"] += exenta_25

        # Límite global y reparto en orden: trabajo, trabajo sin relación laboral, capital, no laborales
        sujetas = otras + exenta_25
        limite = min(ingreso_neto * cg["limite_rentas_exentas_deducciones_pct"], self.u(cg["limite_rentas_exentas_deducciones_uvt"]))
        cupo = limite
        limitadas: dict[str, float] = {}
        for k in ("trab", "43", "cap", "nl"):
            limitadas[k] = min(sum(sub[k].values()), cupo, rl[k])
            cupo -= limitadas[k]
        aceptadas = sum(limitadas.values())
        recorte = sujetas - aceptadas
        if recorte > 1000:
            self.alertas.append(
                Alerta(
                    nivel="info",
                    titulo="Tus beneficios superan el límite legal",
                    detalle=(
                        f"Sumaste {cop(sujetas)} en rentas exentas y deducciones, pero la ley solo deja restar "
                        f"{cop(aceptadas)} (40 % del ingreso neto, máximo {_uvt(cg['limite_rentas_exentas_deducciones_uvt'])} UVT). La diferencia no reduce tu impuesto."
                    ),
                )
            )

        # Proporción de lo aceptado que son rentas exentas (para la comparación patrimonial, art. 237)
        reclamado = sum(sum(v.values()) for v in sub.values())
        exentas_reclamadas = sum(v["afc"] + v["otras_exentas"] for v in sub.values())
        exentas_aceptadas = aceptadas * exentas_reclamadas / reclamado if reclamado else 0.0

        # Compensación de pérdidas de años anteriores: cada una contra su misma subcédula (art. 330 ET)
        comp = {
            "43": min(per.trabajo_no_laboral, max(rl["43"] - limitadas["43"], 0)),
            "cap": min(per.capital, max(rl["cap"] - limitadas["cap"], 0)),
            "nl": min(per.no_laborales, max(rl["nl"] - limitadas["nl"], 0)),
        }
        comp_sub = sum(comp.values())

        # Fuera del límite
        n_72 = 0
        if hay_trabajo and ded.dependientes > 0:
            if ingresos_lab > 0 or solo_72:
                n_72 = min(ded.dependientes, cg["dependiente_adicional_max"])
            else:
                n_72 = min(max(ded.dependientes - 1, 0), cg["dependiente_adicional_max"])
        dep_72 = n_72 * self.u(cg["dependiente_adicional_uvt"])
        factura = min(ded.compras_factura_electronica * cg["factura_electronica_pct"], self.u(cg["factura_electronica_tope_uvt"]))
        fuera = min(dep_72 + factura, max(renta_liquida - comp_sub - aceptadas, 0))

        rlo = max(renta_liquida - comp_sub - aceptadas - fuera, 0)
        comp_2018 = min(per.anios_2018_y_anteriores, rlo)  # pérdidas de 2018 y anteriores (casilla 94)
        rlg = max(rlo - comp_2018 + self.adicional, 0)

        for k, nombre in (("43", "rentas de trabajo sin relación laboral"), ("cap", "rentas de capital"), ("nl", "rentas no laborales")):
            if perdidas_ejercicio[k] > 1000:
                self.alertas.append(Alerta(nivel="info", titulo=f"Pérdida en {nombre}",
                                           detalle=f"Tus costos superan tus ingresos de {nombre} en {cop(perdidas_ejercicio[k])}. Esa pérdida no se resta de otras rentas, "
                                                   "pero puedes compensarla contra la misma cédula en los próximos 12 años (arts. 147 y 330 ET). Guarda esta declaración como soporte."))
        compensado = comp_sub + comp_2018
        pedido = per.trabajo_no_laboral + per.capital + per.no_laborales + per.anios_2018_y_anteriores
        if pedido > compensado + 1000:
            self.alertas.append(Alerta(nivel="info", titulo="Pérdidas que quedan para otros años",
                                       detalle=f"De {cop(pedido)} en pérdidas por compensar, este año alcanzas a usar {cop(compensado)}: cada pérdida solo se resta de "
                                               "la renta de su misma subcédula. El resto sigue disponible dentro de los 12 años."))

        # Lo que necesita el formulario 210, casilla por casilla
        self.valores["cg"] = {
            "trab": {"ingresos": ingresos_lab + (0 if con_costos else ingresos_ind), "incr": incr_lab + (0 if con_costos else incr_ind), "rl": rl_trab},
            "43": {"ingresos": ingresos_ind if con_costos else 0.0, "incr": incr_ind if con_costos else 0.0, "costos": costos_ind_total, "rl": rl_43},
            "cap": {"ingresos": ingresos_cap, "incr": incr_cap, "costos": costos_cap_total, "rl": neto_cap, "ece": ece_cap,
                    "componente_no_restado": componente - incr_cap},
            "nl": {"ingresos": ingresos_nl, "incr": incr_nl, "costos": costos_nl_total, "rl": neto_nl, "ece": ece_nl},
            "comp": comp,
            "comp_2018": comp_2018,
            "rentas_gravables": self.adicional,
            "exentas_aceptadas": exentas_aceptadas,
            "sub": sub,
            "limitadas": limitadas,
            "factura": factura,
            "dep_72": dep_72,
            "n_dependientes": ded.dependientes,
            "renta_liquida": renta_liquida,
            "aceptadas": aceptadas,
            "rlg": rlg,
        }

        lineas = [
            Linea(clave="ing_lab", concepto="Ingresos por rentas de trabajo (salarios y cesantías)", valor=ingresos_lab, norma="Art. 103 ET", campos=["laboral.salarios_y_pagos_laborales", "laboral.cesantias_e_intereses", "exterior.salarios"]),
            Linea(clave="incr_lab", concepto="Aportes obligatorios a pensión y salud (no constituyen renta)", valor=incr_lab, norma="Arts. 55 y 56 ET", campos=["laboral.aportes_obligatorios_pension", "laboral.aportes_obligatorios_salud", "laboral.aportes_voluntarios_rais"]),
            Linea(clave="ing_ind", concepto="Ingresos por honorarios y servicios (independiente)", valor=ingresos_ind, norma="Art. 335 ET", campos=["independiente.honorarios_y_servicios", "exterior.honorarios"]),
            Linea(clave="incr_ind", concepto="Aportes a seguridad social como independiente", valor=incr_ind, campos=["independiente.aportes_obligatorios_pension", "independiente.aportes_obligatorios_salud"]),
            Linea(clave="costos_ind", concepto="Costos y gastos del independiente", valor=costos_ind, norma="Num. 4 art. 336 ET", campos=["independiente.costos_gastos_procedentes"]),
            Linea(clave="ing_cap", concepto="Ingresos por rentas de capital (intereses, arriendos)", valor=ingresos_cap, norma="Art. 338 ET", campos=["capital.rendimientos_financieros", "capital.arrendamientos", "capital.regalias_y_otros", "exterior.rentas_capital"]),
            Linea(clave="incr_cap", concepto="Componente inflacionario de los rendimientos (no constituye renta)", valor=incr_cap, norma="Art. 38 ET y decreto anual", campos=["capital.rendimientos_financieros"]),
            Linea(clave="costos_cap", concepto="Costos y gastos de rentas de capital", valor=costos_cap, campos=["capital.costos_gastos_procedentes"]),
            Linea(clave="ing_nl", concepto="Ingresos por rentas no laborales", valor=ingresos_nl, norma="Art. 340 ET", campos=["no_laborales.ingresos", "exterior.otras_rentas"]),
            Linea(clave="incr_nl", concepto="Ingresos no constitutivos de rentas no laborales", valor=incr_nl, campos=["no_laborales.ingresos_no_constitutivos"]),
            Linea(clave="costos_nl", concepto="Costos y gastos de rentas no laborales", valor=costos_nl, campos=["no_laborales.costos_gastos_procedentes"]),
            Linea(clave="ece", concepto="Rentas pasivas de entidades controladas del exterior (ECE)", valor=ece_cap + ece_nl, norma="Arts. 882 a 893 ET",
                  campos=["exterior.ece_rentas_pasivas_capital", "exterior.ece_rentas_pasivas_no_laborales"]),
            Linea(clave="renta_liquida_cg", concepto="Renta líquida de la cédula general", valor=renta_liquida),
            Linea(clave="dep_387", concepto="Deducción por dependiente (10 % de los ingresos de trabajo)", valor=dep_387, norma="Art. 387 ET", campos=["deducciones.dependientes"]),
            Linea(clave="prepagada", concepto="Medicina prepagada", valor=prepagada, norma="Art. 387 ET", campos=["deducciones.medicina_prepagada"]),
            Linea(clave="intereses_vivienda", concepto="Intereses de crédito de vivienda", valor=intereses, norma="Art. 119 ET", campos=["deducciones.intereses_vivienda"]),
            Linea(clave="gmf", concepto="50 % del gravamen a los movimientos financieros (4x1000)", valor=gmf, norma="Art. 115 ET", campos=["deducciones.gmf_pagado"]),
            Linea(clave="icetex", concepto="Intereses de crédito educativo del ICETEX (máx. 100 UVT)", valor=icetex, norma="Art. 119 ET", campos=["deducciones.intereses_icetex"]),
            Linea(clave="afc_fpv", concepto="Aportes voluntarios a pensión y cuentas AFC", valor=afc, norma="Arts. 126-1 y 126-4 ET", campos=["deducciones.aportes_voluntarios_afc_fpv"]),
            Linea(clave="cesantias_exentas", concepto=f"Cesantías exentas ({pct_ces:.0%})", valor=cesantias_exentas, norma="Num. 4 art. 206 ET", campos=["laboral.cesantias_e_intereses", "laboral.salario_promedio_mensual_6m"]),
            Linea(clave="exenta_25", concepto=f"Renta exenta del 25 % (máx. {_uvt(cg['renta_exenta_laboral_tope_uvt'])} UVT al año)", valor=exenta_25, norma="Num. 10 art. 206 ET"),
            Linea(clave="limite_40", concepto=f"Límite legal de exentas y deducciones (40 % o {_uvt(cg['limite_rentas_exentas_deducciones_uvt'])} UVT)", valor=limite, norma="Art. 336 ET"),
            Linea(clave="aceptadas", concepto="Rentas exentas y deducciones que sí se restan", valor=aceptadas, norma="Art. 336 ET"),
            Linea(clave="dep_72", concepto=f"Deducción adicional por {n_72} dependiente(s) (72 UVT c/u)", valor=dep_72, norma="Num. 3 art. 336 ET", campos=["deducciones.dependientes"]),
            Linea(clave="factura_1", concepto="1 % de compras con factura electrónica (máx. 240 UVT)", valor=factura, norma="Num. 5 art. 336 ET", campos=["deducciones.compras_factura_electronica"]),
            Linea(clave="comp_perdidas", concepto="Compensación de pérdidas de años anteriores", valor=comp_sub + comp_2018, norma="Arts. 147 y 330 ET",
                  campos=["perdidas.trabajo_no_laboral", "perdidas.capital", "perdidas.no_laborales", "perdidas.anios_2018_y_anteriores"]),
            Linea(clave="renta_comparacion", concepto="Renta gravable por comparación patrimonial", valor=self.adicional, norma="Arts. 236 a 239 ET",
                  campos=["comparacion.patrimonio_liquido_anterior", "patrimonio.bienes", "patrimonio.deudas"]),
            Linea(clave="rlg_cg", concepto="Renta líquida gravable de la cédula general", valor=rlg, norma="Art. 336 ET"),
        ]
        self.secciones.append(
            Seccion(id="cedula_general", titulo="Cédula general", lineas=[ln for ln in lineas if ln.valor or ln.clave in {"renta_liquida_cg", "rlg_cg"}])
        )
        return {
            "ingresos": ingresos_total,
            "rlg": rlg,
            "ingresos_trabajo": ingresos_trabajo,
        }

    # ---------- Pensiones ----------
    def cedula_pensiones(self) -> dict[str, float]:
        p, ext = self.d.pensiones, self.d.exterior.pensiones
        if p.pensiones_nacionales + ext <= 0:
            return {"ingresos": 0, "rlg": 0}
        rp = self.r["cedula_pensiones"]
        neto = max(p.pensiones_nacionales + ext - p.aportes_salud, 0)
        # Desde la Ley 2277 (AG 2023) las pensiones del exterior tienen la misma exención (par. 3 art. 206 ET)
        exterior_exenta = rp.get("pensiones_exterior_exentas", self.d.anio_gravable >= 2023)
        base_exenta = neto if exterior_exenta else max(p.pensiones_nacionales - p.aportes_salud, 0)
        exenta = min(base_exenta, self.u(rp["renta_exenta_mensual_uvt"] * 12))
        rlg = neto - exenta
        if ext and not exterior_exenta:
            self.alertas.append(Alerta(nivel="info", titulo="Pensión del exterior sin exención",
                                       detalle=f"Para el año {self.d.anio_gravable} la exención de pensiones no cubría las del exterior (salvo convenios). Revisa con un contador si hay un convenio con ese país."))
        self.valores["pen"] = {"ingresos": p.pensiones_nacionales + ext, "incr": p.aportes_salud, "rl": neto, "exenta": exenta, "rlg": rlg}
        self.secciones.append(
            Seccion(
                id="cedula_pensiones",
                titulo="Cédula de pensiones",
                lineas=[
                    Linea(clave="ing_pen", concepto="Ingresos por pensiones", valor=p.pensiones_nacionales + ext, norma="Art. 337 ET", campos=["pensiones.pensiones_nacionales", "exterior.pensiones"]),
                    Linea(clave="incr_pen", concepto="Aportes a salud", valor=p.aportes_salud, campos=["pensiones.aportes_salud"]),
                    Linea(clave="exenta_pen", concepto="Renta exenta (hasta 1.000 UVT mensuales)", valor=exenta, norma="Num. 5 art. 206 ET"),
                    Linea(clave="rlg_pen", concepto="Renta líquida gravable de pensiones", valor=rlg),
                ],
            )
        )
        return {"ingresos": p.pensiones_nacionales + ext, "rlg": rlg}

    # ---------- Dividendos ----------
    def cedula_dividendos(self) -> dict[str, float]:
        dv, rd = self.d.dividendos, self.r["dividendos"]
        sub1, sub2 = dv.no_gravados_subcedula1, dv.gravados_subcedula2
        # Dividendos del exterior: van aparte (casilla 109) con la tarifa del art. 240 (casilla 120)
        ex = self.d.exterior
        div_ext = ex.dividendos
        ext_exentos = min(ex.dividendos_exentos, div_ext)
        imp_ext = (div_ext - ext_exentos) * rd.get("tarifa_subcedula_gravada", 0.35)
        self.valores["div_ext"] = {"ingresos": div_ext, "exentos": ext_exentos, "impuesto": imp_ext, "neto": div_ext - ext_exentos}
        lineas_ext = [
            Linea(clave="div_ext", concepto="Dividendos recibidos del exterior", valor=div_ext, norma="Arts. 242 y 245 ET", campos=["exterior.dividendos"]),
            Linea(clave="div_ext_exentos", concepto="Parte exenta de los dividendos del exterior", valor=ext_exentos, campos=["exterior.dividendos_exentos"]),
            Linea(clave="imp_div_ext", concepto=f"Impuesto sobre dividendos del exterior ({rd.get('tarifa_subcedula_gravada', 0.35):.0%})", valor=imp_ext, norma="Art. 240 ET"),
        ] if div_ext else []
        if sub1 + sub2 <= 0:
            if div_ext:
                self.secciones.append(Seccion(id="cedula_dividendos", titulo="Cédula de dividendos y participaciones", lineas=lineas_ext))
            return {"ingresos": div_ext, "base_241": 0, "impuesto_sub2": 0, "descuento": 0, "impuesto_ext": imp_ext}
        if rd.get("regimen") == "tabla_propia":
            out = self._dividendos_tabla_propia(sub1, sub2, rd)
            self.secciones[-1].lineas += lineas_ext
            return {**out, "ingresos": out["ingresos"] + div_ext, "impuesto_ext": imp_ext}
        impuesto_sub2 = sub2 * rd["tarifa_subcedula_gravada"]
        base_241 = sub1 + (sub2 - impuesto_sub2)
        descuento = max(base_241 / self.uvt - rd["descuento_art254_1_umbral_uvt"], 0) * rd["descuento_art254_1_pct"] * self.uvt
        self.valores["div"] = {"sub1": sub1, "sub2": sub2, "impuesto_sub2": impuesto_sub2}
        self.secciones.append(
            Seccion(
                id="cedula_dividendos",
                titulo="Cédula de dividendos y participaciones",
                lineas=[
                    Linea(clave="div_sub1", concepto="Dividendos no gravados (subcédula 1)", valor=sub1, norma="Art. 242 ET", campos=["dividendos.no_gravados_subcedula1"]),
                    Linea(clave="div_sub2", concepto="Dividendos gravados (subcédula 2)", valor=sub2, norma="Inc. 2 art. 242 ET", campos=["dividendos.gravados_subcedula2"]),
                    Linea(clave="imp_sub2", concepto="Impuesto del 35 % sobre dividendos gravados", valor=impuesto_sub2, norma="Art. 240 ET"),
                    Linea(clave="div_base", concepto="Dividendos que se suman a la tabla del art. 241", valor=base_241, norma="Art. 331 ET"),
                    Linea(clave="desc_div", concepto="Descuento por dividendos (19 % sobre lo que pase de 1.090 UVT)", valor=descuento, norma="Art. 254-1 ET"),
                    *lineas_ext,
                ],
            )
        )
        return {"ingresos": sub1 + sub2 + div_ext, "base_241": base_241, "impuesto_sub2": impuesto_sub2, "descuento": descuento, "impuesto_ext": imp_ext}

    def _dividendos_tabla_propia(self, sub1: float, sub2: float, rd: dict[str, Any]) -> dict[str, float]:
        """Antes de la Ley 2277 (AG 2021-2022): los dividendos tributan aparte con su propia tabla."""
        impuesto_sub2 = sub2 * rd["tarifa_subcedula_gravada"]
        base = sub1 + (sub2 - impuesto_sub2)
        base_uvt = base / self.uvt
        impuesto_tabla = 0.0
        for tramo in rd["tabla_dividendos"]:
            hasta = tramo["hasta_uvt"] if tramo["hasta_uvt"] is not None else float("inf")
            if base_uvt > tramo["desde_uvt"]:
                impuesto_tabla += (min(base_uvt, hasta) - tramo["desde_uvt"]) * tramo["tarifa"] * self.uvt
        self.secciones.append(
            Seccion(
                id="cedula_dividendos",
                titulo="Cédula de dividendos y participaciones",
                lineas=[
                    Linea(clave="div_sub1", concepto="Dividendos no gravados (subcédula 1)", valor=sub1, norma="Art. 242 ET (Ley 2010 de 2019)", campos=["dividendos.no_gravados_subcedula1"]),
                    Linea(clave="div_sub2", concepto="Dividendos gravados (subcédula 2)", valor=sub2, campos=["dividendos.gravados_subcedula2"]),
                    Linea(clave="imp_sub2", concepto=f"Impuesto del {rd['tarifa_subcedula_gravada']:.0%} sobre dividendos gravados", valor=impuesto_sub2, norma="Art. 240 ET"),
                    Linea(clave="imp_div_tabla", concepto="Impuesto de dividendos (10 % sobre lo que pase de 300 UVT)", valor=impuesto_tabla, norma="Art. 242 ET"),
                ],
            )
        )
        return {"ingresos": sub1 + sub2, "base_241": 0, "impuesto_sub2": impuesto_sub2 + impuesto_tabla, "descuento": 0}

    # ---------- Ganancias ocasionales ----------
    def ganancias_ocasionales(self) -> dict[str, float]:
        g, rg = self.d.ganancias_ocasionales, self.r["ganancias_ocasionales"]
        exencion_casa = self.u(rg["exencion_venta_casa_habitacion_uvt"]) if g.cumple_requisitos_exencion_casa else 0
        partes = [
            ("Venta de casa o apartamento de habitación", g.utilidad_venta_casa_habitacion, min(g.utilidad_venta_casa_habitacion, exencion_casa), "Art. 311-1 ET"),
            ("Venta de otros activos poseídos 2 años o más", g.utilidad_venta_otros_activos, 0, "Art. 300 ET"),
            ("Herencia: vivienda del causante", g.herencia_vivienda_causante, min(g.herencia_vivienda_causante, self.u(rg["exencion_herencia_vivienda_causante_uvt"])), "Num. 1 art. 307 ET"),
            ("Herencia: otros inmuebles", g.herencia_otros_inmuebles, min(g.herencia_otros_inmuebles, self.u(rg["exencion_herencia_otros_inmuebles_uvt"])), "Num. 2 art. 307 ET"),
            ("Herencia o legado recibido como heredero", g.herencia_porcion_heredero, min(g.herencia_porcion_heredero, self.u(rg["exencion_herencia_porcion_heredero_uvt"])), "Num. 3 art. 307 ET"),
            ("Donaciones recibidas", g.donaciones_recibidas, min(g.donaciones_recibidas * rg["exencion_donaciones_pct"], self.u(rg["exencion_donaciones_tope_uvt"])), "Num. 4 art. 307 ET"),
            ("Indemnizaciones de seguros de vida", g.seguros_vida, min(g.seguros_vida, self.u(rg["exencion_seguros_vida_uvt"])), "Art. 303-1 ET"),
            ("Ganancias ocasionales del exterior", self.d.exterior.ganancias_ocasionales, 0, "Arts. 299 y 300 ET"),
        ]
        bruto = sum(p[1] for p in partes) + g.loterias_premios
        if bruto <= 0:
            return {"ingresos": 0, "impuesto": 0, "desc_ext": 0}
        exentas = sum(p[2] for p in partes)
        gravable_general = sum(p[1] - p[2] for p in partes)
        impuesto = gravable_general * rg["tarifa_general"] + g.loterias_premios * rg["tarifa_loterias"]
        # Descuento por impuestos pagados en el exterior sobre esas ganancias (art. 254), hasta el impuesto colombiano que les toca
        ex = self.d.exterior
        desc_ext = min(ex.impuesto_pagado_go, ex.ganancias_ocasionales * rg["tarifa_general"], impuesto)
        self.valores["go"] = {"ingresos": bruto, "exentas": exentas, "gravables": gravable_general + g.loterias_premios, "impuesto": impuesto, "desc_ext": desc_ext}
        lineas = [Linea(clave=f"go_{i}", concepto=p[0], valor=p[1], norma=p[3]) for i, p in enumerate(partes) if p[1]]
        if g.loterias_premios:
            lineas.append(Linea(clave="go_loterias", concepto="Loterías, rifas y premios (tarifa 20 %)", valor=g.loterias_premios, norma="Art. 317 ET"))
        lineas += [
            Linea(clave="go_exentas", concepto="Ganancias ocasionales exentas", valor=exentas),
            Linea(clave="go_gravables", concepto="Ganancias ocasionales gravables", valor=gravable_general + g.loterias_premios),
            Linea(clave="go_impuesto", concepto="Impuesto de ganancias ocasionales", valor=impuesto, norma="Arts. 314 y 317 ET"),
        ]
        if desc_ext:
            lineas.append(Linea(clave="go_desc_ext", concepto="Descuento por impuestos pagados en el exterior por ganancias ocasionales", valor=desc_ext,
                                norma="Art. 254 ET", campos=["exterior.impuesto_pagado_go"]))
        self.secciones.append(Seccion(id="ganancias_ocasionales", titulo="Ganancias ocasionales", lineas=lineas))
        if g.utilidad_venta_casa_habitacion and not g.cumple_requisitos_exencion_casa:
            self.alertas.append(
                Alerta(
                    nivel="advertencia",
                    titulo="Venta de vivienda sin exención",
                    detalle="Para que las primeras 5.000 UVT de la utilidad queden exentas, el dinero debe ir a una cuenta AFC, a otra vivienda o al crédito hipotecario.",
                )
            )
        return {"ingresos": bruto, "impuesto": impuesto, "desc_ext": desc_ext}

    # ---------- Ejecución ----------
    def ejecutar(self) -> dict[str, Any]:
        cg = self.cedula_general()
        pen = self.cedula_pensiones()
        div = self.cedula_dividendos()
        go = self.ganancias_ocasionales()

        rlg_total = cg["rlg"] + pen["rlg"] + div["base_241"]
        impuesto_241 = impuesto_tabla_241(rlg_total, self.uvt, self.r["tabla_renta_art241"])
        impuesto_ext = div.get("impuesto_ext", 0.0)
        impuesto_renta = impuesto_241 + div["impuesto_sub2"] + impuesto_ext
        # Descuentos: impuestos pagados en el exterior (art. 254), dividendos (art. 254-1) y donaciones
        # (arts. 257 y 258: máximo 25 % del impuesto); en total no pueden pasar del impuesto (art. 259 ET)
        rdesc = self.r.get("descuentos", {})
        dn, ex = self.d.descuentos, self.d.exterior
        donaciones = (dn.donaciones * rdesc.get("donaciones_pct", 0.25) + dn.donaciones_alimentos * rdesc.get("donaciones_alimentos_pct", 0.25))
        donaciones = min(donaciones, impuesto_renta * rdesc.get("limite_donaciones_pct_impuesto", 0.25))
        desc_div = min(div["descuento"], impuesto_241)
        # El descuento por impuestos del exterior no pasa del impuesto colombiano de esas mismas rentas:
        # la parte del impuesto de la tabla que corresponde a su peso en los ingresos, más el de los dividendos del exterior
        ext_ingresos = ex.salarios + ex.honorarios + ex.rentas_capital + ex.otras_rentas + ex.pensiones
        ing_cg_pen = cg["ingresos"] + pen["ingresos"]
        atribuible = impuesto_241 * (ext_ingresos / ing_cg_pen if ing_cg_pen else 0) + impuesto_ext
        desc_ext = min(ex.impuesto_pagado_renta, atribuible)
        if ex.impuesto_pagado_renta > desc_ext + 1000:
            self.alertas.append(Alerta(nivel="info", titulo="Descuento por impuestos del exterior limitado",
                                       detalle=f"Pagaste {cop(ex.impuesto_pagado_renta)} en el exterior, pero solo puedes descontar {cop(desc_ext)}: lo que te cobraría Colombia "
                                               "por esas mismas rentas (art. 254 ET). Guarda el certificado del impuesto pagado afuera."))
        descuentos = min(desc_ext + desc_div + donaciones, impuesto_renta)
        desc_ext = min(desc_ext, descuentos)
        desc_div = min(desc_div, max(descuentos - desc_ext, 0))
        donaciones = max(descuentos - desc_div - desc_ext, 0)
        impuesto_neto = max(impuesto_renta - descuentos, 0)
        if donaciones:
            self.alertas.append(Alerta(nivel="info", titulo="Descuento por donaciones",
                                       detalle=f"Restaste {cop(donaciones)} del impuesto por tus donaciones. Necesitas el certificado de la entidad que recibió la donación."))
        self.valores["liq"] = {"rlg_total": rlg_total, "impuesto_241": impuesto_241, "impuesto_sub2": div["impuesto_sub2"], "impuesto_ext": impuesto_ext,
                               "desc_ext": desc_ext, "desc_div": desc_div, "desc_donaciones": donaciones, "impuesto_neto": impuesto_neto}
        return {
            "cg": cg,
            "pen": pen,
            "div": div,
            "go": go,
            "rlg_total": rlg_total,
            "impuesto_241": impuesto_241,
            "impuesto_renta": impuesto_renta,
            "descuentos": descuentos,
            "impuesto_neto": impuesto_neto,
        }


def _obligacion(d: DatosDeclaracion, r: dict[str, Any], ingresos_totales: float, patrimonio_bruto: float) -> Obligacion:
    uvt = float(r["uvt"])
    t = r["topes_obligacion_uvt"]
    ind = d.indicadores
    ingresos = max(ingresos_totales, ind.ingresos_reportados_exogena)
    patrimonio = max(patrimonio_bruto, ind.patrimonio_reportado_exogena)
    filas = [
        ("Patrimonio bruto a 31 de diciembre", patrimonio, t["patrimonio_bruto"] * uvt),
        ("Ingresos brutos del año", ingresos, t["ingresos_brutos"] * uvt),
        ("Consumos con tarjeta de crédito", ind.consumos_tarjeta_credito, t["consumos_tarjeta_credito"] * uvt),
        ("Compras y consumos totales", ind.compras_consumos, t["compras_consumos"] * uvt),
        ("Consignaciones, depósitos e inversiones", ind.consignaciones_depositos_inversiones, t["consignaciones_depositos_inversiones"] * uvt),
    ]
    topes = []
    razones = []
    for nombre, valor, limite in filas:
        # Patrimonio: "superior a"; ingresos y demás: "iguales o superiores a"
        supera = valor > limite if nombre.startswith("Patrimonio") else valor >= limite
        topes.append(TopeObligacion(tope=nombre, valor=valor, limite=limite, supera=supera))
        if supera:
            razones.append(f"{nombre}: {cop(valor)} supera el tope de {cop(limite)}")
    if ind.responsable_iva:
        razones.append("Eres responsable de IVA")
    return Obligacion(obligado=bool(razones), razones=razones, topes=topes)


def _vencimiento(d: DatosDeclaracion, r: dict[str, Any]) -> Vencimiento | None:
    digitos = d.control.ultimos_dos_digitos_nit
    calendario = r.get("vencimientos") or {}
    if not digitos or not calendario:
        return None
    n = int(digitos)
    n = 100 if n == 0 else n
    clave = next((k for k in calendario if int(k[:2]) <= n <= (100 if k[3:] == "00" else int(k[3:]))), None)
    if clave is None:
        return None
    fecha = date.fromisoformat(calendario[clave])
    presentacion = d.control.fecha_presentacion or date.today()
    meses = _meses_o_fraccion(fecha, presentacion)
    return Vencimiento(fecha=fecha, fecha_presentacion=presentacion, extemporanea=meses > 0, meses_retraso=meses)


def liquidar(d: DatosDeclaracion, r: dict[str, Any] | None = None) -> Liquidacion:
    r = r or repo_reglas.cargar(d.anio_gravable)
    uvt = float(r["uvt"])
    redondeo = int(r.get("redondeo_pesos", 1000))

    # Independientes: elegir costos o renta exenta del 25 %, lo que resulte más favorable. Y si solo hay honorarios
    # (sin salarios), elegir también para los dependientes entre el 10 % del art. 387 y 72 UVT por cada uno.
    opcion = d.independiente.opcion
    if d.independiente.honorarios_y_servicios <= 0:
        opcion = "renta_exenta_25"
    opciones = ["costos", "renta_exenta_25"] if opcion == "auto" else [opcion]
    sin_salarios = d.laboral.salarios_y_pagos_laborales + d.laboral.cesantias_e_intereses + d.exterior.salarios <= 0
    hay_ind = d.independiente.honorarios_y_servicios + d.exterior.honorarios > 0
    hay_72 = r["cedula_general"].get("dependiente_adicional_uvt", 0) > 0  # desde el AG 2023 (Ley 2277)
    variantes_dep = [False, True] if (sin_salarios and hay_ind and hay_72 and d.deducciones.dependientes >= 1) else [False]
    candidatos = []
    for op in opciones:
        for solo_72 in variantes_dep:
            c = _Calculo(d, r, op, dep_solo_72=solo_72)
            candidatos.append((c, c.ejecutar()))
    calc, res = min(candidatos, key=lambda cr: cr[1]["impuesto_neto"])  # en empate, el primero
    opcion_elegida = calc.opcion_ind if d.independiente.honorarios_y_servicios > 0 else None
    if opcion == "auto":
        calc.alertas.append(
            Alerta(
                nivel="info",
                titulo="Elegimos la opción más favorable para tus honorarios",
                detalle=(
                    "Restar tus costos y gastos" if opcion_elegida == "costos" else "Tomar la renta exenta del 25 %"
                )
                + " te deja un impuesto menor. La ley no permite usar ambas a la vez.",
            )
        )
    otra_dep = [res_o["impuesto_neto"] for c_o, res_o in candidatos if c_o.opcion_ind == calc.opcion_ind and c_o.dep_solo_72 != calc.dep_solo_72]
    if otra_dep and otra_dep[0] > res["impuesto_neto"]:
        calc.alertas.append(Alerta(
            nivel="info", titulo="Elegimos cómo tomar la deducción por dependientes",
            detalle=("Como tus ingresos de trabajo son honorarios (sin contrato laboral), cada dependiente da derecho a una sola deducción: "
                     "el 10 % del art. 387 o 72 UVT (num. 3 art. 336 ET y art. 1.2.1.20.3 del DUR). "
                     + ("Te conviene más tomar 72 UVT por cada uno, fuera del límite del 40 %." if calc.dep_solo_72
                        else "Te conviene más el 10 % por uno de ellos y 72 UVT por cada uno de los demás.")),
        ))

    # Patrimonio
    bruto = sum(b.valor for b in d.patrimonio.bienes)
    deudas = sum(x.valor for x in d.patrimonio.deudas)
    liquido = max(bruto - deudas, 0)

    # Renta por comparación patrimonial (arts. 236 a 239 ET): si el patrimonio líquido creció más que lo que
    # explican las rentas del año, la diferencia es renta gravable (casilla 96), salvo causas justificativas
    cp = d.comparacion
    rentas_justificadas = (res["rlg_total"] + calc.valores.get("div_ext", {}).get("neto", 0.0) + calc.valores["cg"]["exentas_aceptadas"]
                           + calc.valores.get("pen", {}).get("exenta", 0.0) + res["go"]["ingresos"])
    impuestos_pagados = cp.impuestos_pagados_en_el_anio if cp.impuestos_pagados_en_el_anio is not None else d.pagos.impuesto_neto_anio_anterior
    justificado = rentas_justificadas - impuestos_pagados + cp.causas_justificativas
    comparacion = None
    if cp.patrimonio_liquido_anterior is not None:
        incremento = liquido - cp.patrimonio_liquido_anterior
        renta_comp = _redondear(max(incremento - justificado, 0), redondeo)
        comparacion = (incremento, renta_comp)
        if renta_comp > 0:
            alertas_previas = [a for a in calc.alertas if a.titulo.startswith("Elegimos")]
            calc = _Calculo(d, r, calc.opcion_ind, adicional=renta_comp, dep_solo_72=calc.dep_solo_72)
            res = calc.ejecutar()
            calc.alertas += alertas_previas
            calc.alertas.append(Alerta(
                nivel="critica", titulo="Renta por comparación patrimonial",
                detalle=f"Tu patrimonio líquido creció {cop(incremento)}, pero tus rentas del año (más exentas y ganancias ocasionales, menos impuestos pagados) "
                        f"solo explican {cop(max(justificado, 0))}. La diferencia, {cop(renta_comp)}, se suma como renta gravable (arts. 236 y 237 ET). "
                        "Si el aumento tiene otra causa (valorizaciones, un préstamo, ingresos no gravados, errores del año pasado), anótala como causa justificativa con sus soportes.",
            ))
    elif d.pagos.declaraciones_previas == 0 and liquido > max(justificado, 0) + 1000:
        calc.alertas.append(Alerta(
            nivel="info", titulo="Primera declaración: tu patrimonio frente a tus rentas",
            detalle=f"Como es tu primera declaración, la DIAN puede comparar tu patrimonio líquido ({cop(liquido)}) con las rentas de este año (art. 238 ET). "
                    "Si lo construiste en años anteriores, guarda los soportes: escrituras, extractos, herencias o préstamos.",
        ))
    if comparacion:
        incremento, renta_comp = comparacion
        calc.secciones.append(Seccion(id="comparacion_patrimonial", titulo="Comparación patrimonial", lineas=[
            Linea(clave="pl_actual", concepto="Patrimonio líquido a 31 de diciembre", valor=liquido, campos=["patrimonio.bienes", "patrimonio.deudas"]),
            Linea(clave="pl_anterior", concepto="Patrimonio líquido del año anterior", valor=cp.patrimonio_liquido_anterior, campos=["comparacion.patrimonio_liquido_anterior"]),
            Linea(clave="pl_incremento", concepto="Aumento del patrimonio líquido", valor=max(incremento, 0), norma="Art. 236 ET"),
            Linea(clave="pl_justificado", concepto="Rentas, exentas y ganancias ocasionales menos impuestos pagados", valor=max(justificado, 0), norma="Art. 237 ET",
                  campos=["comparacion.impuestos_pagados_en_el_anio", "comparacion.causas_justificativas"]),
            Linea(clave="pl_renta", concepto="Renta gravable por comparación patrimonial", valor=renta_comp, norma="Arts. 236 y 237 ET"),
        ]))

    calc.secciones.insert(
        0,
        Seccion(
            id="patrimonio",
            titulo="Patrimonio",
            lineas=[
                Linea(clave="patrimonio_bruto", concepto="Patrimonio bruto", valor=bruto, norma="Art. 261 ET", campos=["patrimonio.bienes"]),
                Linea(clave="deudas", concepto="Deudas", valor=deudas, norma="Art. 283 ET", campos=["patrimonio.deudas"]),
                Linea(clave="patrimonio_liquido", concepto="Patrimonio líquido", valor=liquido),
            ],
        ),
    )

    ingresos_totales = res["cg"]["ingresos"] + res["pen"]["ingresos"] + res["div"]["ingresos"] + res["go"]["ingresos"]
    obligacion = _obligacion(d, r, ingresos_totales, bruto)

    # Anticipo del año siguiente (art. 807 ET)
    pagos, ra = d.pagos, r["anticipo"]
    if pagos.declaraciones_previas == 0:
        pct = ra["pct_primera_declaracion"]
    elif pagos.declaraciones_previas == 1:
        pct = ra["pct_segunda_declaracion"]
    else:
        pct = ra["pct_siguientes"]

    def anticipo_de(impuesto_neto: float, retenciones: float) -> float:
        """Procedimiento 1 (impuesto de este año) o 2 (promedio de los dos últimos), el que sea menor."""
        opciones = [impuesto_neto * pct - retenciones]
        if pagos.declaraciones_previas >= 1 and pagos.impuesto_neto_anio_anterior > 0:
            opciones.append((impuesto_neto + pagos.impuesto_neto_anio_anterior) / 2 * pct - retenciones)
        return max(min(opciones), 0)

    impuesto_neto = res["impuesto_neto"]
    anticipo = anticipo_de(impuesto_neto, pagos.retenciones_renta)

    total_cargo = max(impuesto_neto + res["go"]["impuesto"] - res["go"].get("desc_ext", 0.0), 0)
    saldo_sin_sancion = total_cargo + anticipo - pagos.anticipo_anio_anterior - pagos.saldo_favor_anterior - pagos.retenciones_renta
    favor_sin_sancion = max(-saldo_sin_sancion, 0)

    # Sanción por extemporaneidad (art. 641 ET)
    venc = _vencimiento(d, r)
    sancion = 0.0
    rs = r["sanciones"]
    if venc and venc.extemporanea:
        uvt_pres = repo_reglas.uvt_del_anio(venc.fecha_presentacion.year) or float(r.get("uvt_anio_presentacion") or uvt)
        if total_cargo > 0:
            plena = min(total_cargo * rs["extemporaneidad_pct_mes_impuesto"] * venc.meses_retraso, total_cargo * rs["extemporaneidad_tope_pct_impuesto"])
        else:
            tope = min(
                ingresos_totales * rs["extemporaneidad_tope_pct_ingresos"],
                2 * favor_sin_sancion if favor_sin_sancion > 0 else rs["extemporaneidad_tope_uvt_sin_saldo_favor"] * uvt_pres,
            )
            plena = min(ingresos_totales * rs["extemporaneidad_pct_mes_ingresos_sin_impuesto"] * venc.meses_retraso, tope)
        minima = rs["sancion_minima_uvt"] * uvt_pres
        plena = max(plena, minima)
        sancion = max(plena * rs["reduccion_art640_pct"], minima) if d.control.sin_sanciones_ultimos_2_anios else plena
        sancion = _redondear(sancion, redondeo)
        calc.alertas.append(
            Alerta(
                nivel="critica",
                titulo="La declaración ya está vencida",
                detalle=(
                    f"Tu plazo era el {venc.fecha.strftime('%d/%m/%Y')}. Con {venc.meses_retraso} mes(es) o fracción de retraso, "
                    f"la sanción estimada es de {cop(sancion)}"
                    + (" (ya reducida al 50 % por el art. 640, si no te han sancionado por lo mismo en los últimos 2 años)" if d.control.sin_sanciones_ultimos_2_anios else "")
                    + (f", con la UVT {venc.fecha_presentacion.year} estimada porque la DIAN aún no la publica" if repo_reglas.uvt_provisional(venc.fecha_presentacion.year) else "")
                    + ". Entre más pronto declares, menor es. Si ya la presentaste, dime en el chat la fecha en que lo hiciste y recalculo con esa fecha."
                ),
            )
        )

    # Como en el formulario 210, la sanción se suma antes de determinar el saldo
    saldo = saldo_sin_sancion + sancion
    saldo_pagar, saldo_favor = (saldo, 0.0) if saldo > 0 else (0.0, -saldo)

    calc.secciones.append(
        Seccion(
            id="liquidacion",
            titulo="Liquidación del impuesto",
            lineas=[
                Linea(clave="rlg_total", concepto="Renta líquida gravable (general + pensiones + dividendos)", valor=res["rlg_total"], norma="Art. 331 ET"),
                Linea(clave="impuesto_241", concepto="Impuesto según la tabla del art. 241", valor=res["impuesto_241"], norma="Art. 241 ET", nota=f"{res['rlg_total'] / uvt:,.0f} UVT".replace(",", ".")),
                Linea(clave="impuesto_renta", concepto="Impuesto sobre la renta", valor=res["impuesto_renta"]),
                Linea(clave="descuentos", concepto="Descuentos tributarios", valor=res["descuentos"], norma="Arts. 254, 254-1, 257, 258 y 259 ET"),
                Linea(clave="impuesto_neto", concepto="Impuesto neto de renta", valor=impuesto_neto),
                Linea(clave="impuesto_go", concepto="Impuesto de ganancias ocasionales", valor=res["go"]["impuesto"]),
                Linea(clave="desc_go_ext", concepto="Menos: descuento por impuestos de ganancias ocasionales pagados en el exterior", valor=res["go"].get("desc_ext", 0.0),
                      norma="Art. 254 ET", campos=["exterior.impuesto_pagado_go"]),
                Linea(clave="total_cargo", concepto="Total impuesto a cargo", valor=total_cargo),
                Linea(clave="anticipo_sig", concepto=f"Anticipo del año siguiente ({pct:.0%})", valor=anticipo, norma="Art. 807 ET", campos=["pagos.declaraciones_previas", "pagos.impuesto_neto_anio_anterior"]),
                Linea(clave="anticipo_ant", concepto="Menos: anticipo liquidado el año anterior", valor=pagos.anticipo_anio_anterior, campos=["pagos.anticipo_anio_anterior"]),
                Linea(clave="saldo_favor_ant", concepto="Menos: saldo a favor del año anterior", valor=pagos.saldo_favor_anterior, campos=["pagos.saldo_favor_anterior"]),
                Linea(clave="retenciones", concepto="Menos: retenciones en la fuente", valor=pagos.retenciones_renta, campos=["pagos.retenciones_renta"]),
                Linea(clave="sancion", concepto="Más: sanción por extemporaneidad (estimada)", valor=sancion, norma="Arts. 639, 640 y 641 ET"),
                Linea(clave="saldo_pagar", concepto="Saldo a pagar", valor=saldo_pagar),
                Linea(clave="saldo_favor", concepto="Saldo a favor", valor=saldo_favor),
            ],
        )
    )

    # Redondeo DIAN a miles en todo lo que se muestra
    for s in calc.secciones:
        for ln in s.lineas:
            ln.valor = _redondear(ln.valor, redondeo)

    # Formulario 210 casilla por casilla (2023 y siguientes). Sus totales salen de casillas ya
    # aproximadas a miles, como en MUISCA; el resumen y el borrador usan esos mismos totales.
    form = formulario.armar(
        d, r, calc.valores,
        {"patrimonio_bruto": bruto, "deudas": deudas, "sancion": sancion, "anticipo_de": anticipo_de},
        lambda base: impuesto_tabla_241(base, uvt, r["tabla_renta_art241"]),
    )
    if form.disponible:
        c = {x.numero: x.valor for sec in form.secciones for x in sec.casillas}
        alinear = {
            "rlg_total": c[111], "impuesto_241": c[116], "impuesto_renta": c[121], "descuentos": c[125], "impuesto_neto": c[126],
            "impuesto_go": c[127], "total_cargo": c[129], "anticipo_sig": c[133], "saldo_pagar": c[136], "saldo_favor": c[137],
        }
        alinear_otras = {
            "patrimonio_bruto": c[29], "deudas": c[30], "patrimonio_liquido": c[31],
            "renta_liquida_cg": c[91], "aceptadas": c[41] + c[53] + c[69] + c[86], "rlg_cg": c[97],
            "rlg_pen": c[103], "imp_sub2": c[118], "desc_div": c[124], "go_gravables": c[115], "go_impuesto": c[127],
        }
        for sec in calc.secciones:
            for ln in sec.lineas:
                if sec.id == "liquidacion" and ln.clave in alinear:
                    ln.valor = alinear[ln.clave]
                elif sec.id != "liquidacion" and ln.clave in alinear_otras:
                    ln.valor = alinear_otras[ln.clave]
        impuesto_neto, anticipo, total_cargo = c[126], c[133], c[129]
        saldo_pagar, saldo_favor = c[136], c[137]
        res = {**res, "rlg_total": c[111], "impuesto_renta": c[121], "descuentos": c[125], "go": {**res["go"], "impuesto": c[127]}}

    resumen = Resumen(
        patrimonio_bruto=_redondear(bruto, redondeo),
        deudas=_redondear(deudas, redondeo),
        patrimonio_liquido=_redondear(liquido, redondeo),
        ingresos_brutos_totales=_redondear(ingresos_totales, redondeo),
        renta_liquida_gravable=_redondear(res["rlg_total"], redondeo),
        impuesto_renta=_redondear(res["impuesto_renta"], redondeo),
        descuentos=_redondear(res["descuentos"], redondeo),
        impuesto_neto_renta=_redondear(impuesto_neto, redondeo),
        impuesto_ganancias_ocasionales=_redondear(res["go"]["impuesto"], redondeo),
        total_impuesto_cargo=_redondear(total_cargo, redondeo),
        anticipo_siguiente=_redondear(anticipo, redondeo),
        anticipo_anterior=_redondear(pagos.anticipo_anio_anterior, redondeo),
        saldo_favor_anterior=_redondear(pagos.saldo_favor_anterior, redondeo),
        retenciones=_redondear(pagos.retenciones_renta, redondeo),
        saldo_pagar=_redondear(saldo_pagar, redondeo),
        saldo_favor=_redondear(saldo_favor, redondeo),
        sancion=sancion,
        total_a_pagar=_redondear(saldo_pagar, redondeo),
    )

    if not obligacion.obligado:
        calc.alertas.insert(
            0,
            Alerta(
                nivel="info",
                titulo="Según los topes, no estás obligado a declarar",
                detalle="Puedes declarar de forma voluntaria (por ejemplo, para pedir la devolución de un saldo a favor).",
            ),
        )

    return Liquidacion(
        anio_gravable=d.anio_gravable,
        uvt=uvt,
        obligacion=obligacion,
        resumen=resumen,
        secciones=calc.secciones,
        alertas=calc.alertas,
        vencimiento=venc,
        opcion_independiente=opcion_elegida,
        formulario=form,
    )
