"""Mínimos cuadrados recursivos con olvido: el modelo con temperatura del aire.

    consumo = b0 + b2·(T_agua − 27) + b1·(T_aire − 30)

Por qué no el SGD de siempre (DECISIONES §R.8): con las horas de verano de
casa, añadir el aire al SGD apenas mejora (error medio de 90 a 85 W antes de
encender), porque con la tasa de casa cada muestra corrige el 15-35 % de su
error y el modelo se limita a seguir el consumo de los últimos minutos; no
llega a separar el efecto del aire del del agua, que en verano suben juntos.
Este estimador es el equivalente en línea de la regresión por mínimos
cuadrados: con las mismas horas, 68 W, y una muestra mala (un arranque del
compresor a 500 W) lo mueve ~10 W en vez de ~100 W.

Funciones puras, sin Home Assistant: el estado es un dict que se guarda tal
cual en el fichero del modelo.
"""
from __future__ import annotations

import math

from .const import (
    MARGEN_EXTRAPOLACION,
    MCR_OLVIDO,
    MCR_RUIDO_W,
    MCR_SIGMA_INICIAL,
    T_AGUA_REF,
    T_AIRE_REF,
)


def estado_inicial(pesos: dict) -> dict:
    """Arranca desde unos pesos w0, w2 (y w1, si los hay) con la misma
    predicción que daban: así, al añadir el aire o al actualizar desde el SGD,
    la predicción no salta."""
    w0 = float(pesos["w0"])
    w2 = float(pesos["w2"])
    w1 = float(pesos.get("w1", 0.0))
    return {
        "b": [w0 + T_AGUA_REF * w2, w2, w1],
        "P": [
            [MCR_SIGMA_INICIAL[i] ** 2 if i == j else 0.0 for j in range(3)]
            for i in range(3)
        ],
    }


def pesos(estado: dict) -> dict:
    """Los pesos de siempre: consumo = w0 + w2·T_agua + w1·(T_aire − 30).

    Sin el término del aire es el modelo con 30 °C de aire: si se quita el
    sensor, el SGD sigue desde aquí sin saltos."""
    b0, b2, b1 = estado["b"]
    return {
        "w0": round(b0 - T_AGUA_REF * b2, 4),
        "w2": round(b2, 6),
        "w1": round(b1, 6),
    }


def _acotar(valor: float, limites: list[float] | None) -> float:
    if not limites:
        return valor
    return max(limites[0] - MARGEN_EXTRAPOLACION, min(limites[1] + MARGEN_EXTRAPOLACION, valor))


def entradas(t_agua: float, t_aire: float, rango: dict | None = None) -> list[float]:
    """Vector de entrada. Con `rango`, las temperaturas se acotan a lo ya
    aprendido (más el margen): fuera de ahí no se extrapola la recta."""
    if rango:
        t_agua = _acotar(t_agua, rango.get("t_agua"))
        t_aire = _acotar(t_aire, rango.get("t_aire"))
    return [1.0, t_agua - T_AGUA_REF, t_aire - T_AIRE_REF]


def predecir(estado: dict, t_agua: float, t_aire: float, rango: dict | None = None) -> float:
    return sum(b * x for b, x in zip(estado["b"], entradas(t_agua, t_aire, rango)))


def aprender(estado: dict, consumo: float, t_agua: float, t_aire: float) -> tuple[dict, float] | None:
    """Un paso. Devuelve el estado nuevo y el error antes de aprender, o None
    si el paso no es numéricamente válido (entonces no se aplica)."""
    x = entradas(t_agua, t_aire)
    b, P = estado["b"], estado["P"]
    n = len(x)
    px = [sum(P[i][j] * x[j] for j in range(n)) for i in range(n)]
    s = sum(x[i] * px[i] for i in range(n)) + MCR_OLVIDO * MCR_RUIDO_W**2
    ganancia = [v / s for v in px]
    error = consumo - sum(bi * xi for bi, xi in zip(b, x))
    b_nuevo = [b[i] + ganancia[i] * error for i in range(n)]
    p_nuevo = [[(P[i][j] - ganancia[i] * px[j]) / MCR_OLVIDO for j in range(n)] for i in range(n)]
    # Simétrica a la fuerza (los redondeos la tuercen con miles de pasos).
    p_nuevo = [[(p_nuevo[i][j] + p_nuevo[j][i]) / 2 for j in range(n)] for i in range(n)]
    # Sin muestras variadas el olvido haría crecer la incertidumbre sin
    # límite: nunca por encima de la de partida.
    traza_max = sum(sig**2 for sig in MCR_SIGMA_INICIAL)
    traza = sum(p_nuevo[i][i] for i in range(n))
    if traza > traza_max:
        p_nuevo = [[v * traza_max / traza for v in fila] for fila in p_nuevo]
    valores = b_nuevo + [v for fila in p_nuevo for v in fila] + [error]
    if not all(math.isfinite(v) for v in valores) or any(p_nuevo[i][i] <= 0 for i in range(n)):
        return None
    return {"b": b_nuevo, "P": p_nuevo}, error


def ampliar_rango(rango: dict | None, t_agua: float, t_aire: float) -> dict:
    """Temperaturas mínima y máxima con las que ya ha aprendido."""
    if not rango:
        return {"t_agua": [t_agua, t_agua], "t_aire": [t_aire, t_aire]}
    return {
        "t_agua": [min(rango["t_agua"][0], t_agua), max(rango["t_agua"][1], t_agua)],
        "t_aire": [min(rango["t_aire"][0], t_aire), max(rango["t_aire"][1], t_aire)],
    }


def unir_rangos(a: dict, b: dict) -> dict:
    """El rango que cubre los dos."""
    return {
        clave: [min(a[clave][0], b[clave][0]), max(a[clave][1], b[clave][1])]
        for clave in ("t_agua", "t_aire")
    }


def estado_valido(estado: object) -> bool:
    """Un estado guardado que se pueda usar (por si el fichero se edita a mano)."""
    try:
        b, P = estado["b"], estado["P"]  # type: ignore[index]
        return (
            len(b) == 3 and len(P) == 3 and all(len(f) == 3 for f in P)
            and all(math.isfinite(float(v)) for v in b)
            and all(math.isfinite(float(v)) for f in P for v in f)
            and all(float(P[i][i]) > 0 for i in range(3))
        )
    except (KeyError, TypeError, ValueError):
        return False
