"""Comprueba con los datos de casa si el aire mejora la predicción (DECISIONES §R.8).

Lee las estadísticas horarias de una COPIA de la base de datos de Home
Assistant (nunca la de HA en marcha: SQLite por la red no es seguro):

    cp /Volumes/config/home-assistant_v2.db /tmp/ha.db
    python3 -m venv /tmp/analisis && /tmp/analisis/bin/pip install numpy
    /tmp/analisis/bin/python docs/analisis/comprobar_aire.py /tmp/ha.db [desde] [hasta]

Toma las horas con la bomba en Silent toda la hora (consumo mínimo > 900 W y
máximo < 1700 W) y compara, en orden temporal, el SGD de la 1.1.2 con los
mínimos cuadrados recursivos de la 1.2.0 (los mismos números de const.py).
La métrica que importa es la predicción «antes de encender»: cada día se
predice con lo aprendido hasta el anterior, que es lo que usa el umbral de
encendido de la piscina. Cada hora cuenta como 12 muestras de 5 minutos.
"""
from __future__ import annotations

import datetime as dt
import sqlite3
import sys

import numpy as np

CONSUMO = "sensor.consumo_bomba_piscina"
AGUA = "sensor.temperatura_del_agua"  # la de Tuya hasta el 18/12/2026
AIRE = "sensor.estacion_meteorologica_outdoor_temperature"
W_CASA = (950.5975, 13.093791)  # pesos Silent de casa el 18/12/2026

# Los de const.py
T_AGUA_REF, T_AIRE_REF = 27.0, 30.0
RUIDO, OLVIDO, SIGMA = 60.0, 0.9995, (200.0, 30.0, 30.0)


def horas_silent(bd: str, desde: str, hasta: str):
    con = sqlite3.connect(f"file:{bd}?immutable=1", uri=True)
    # Fechas y días en la hora local del equipo (la de casa).
    ini = dt.datetime.fromisoformat(desde).timestamp()
    fin = dt.datetime.fromisoformat(hasta).timestamp()
    series = {}
    for clave, sid in (("P", CONSUMO), ("Tw", AGUA), ("Ta", AIRE)):
        series[clave] = {
            int(ts): (media, mn, mx)
            for ts, media, mn, mx in con.execute(
                "select s.start_ts, s.mean, s.min, s.max from statistics s join statistics_meta m "
                "on m.id = s.metadata_id where m.statistic_id = ? and s.start_ts >= ? and s.start_ts < ?",
                (sid, ini, fin),
            )
        }
    filas = []
    for ts in sorted(series["P"]):
        p, pmin, pmax = series["P"][ts]
        if pmin is None or not (pmin > 900 and pmax < 1700) or ts not in series["Tw"] or ts not in series["Ta"]:
            continue
        filas.append((dt.datetime.fromtimestamp(ts).date().toordinal(), p, series["Tw"][ts][0], series["Ta"][ts][0]))
    return filas


class SGD:
    def __init__(self, lr):
        self.w = np.array(W_CASA, float)
        self.lr = lr

    def pred(self, tw, ta):
        return self.w[0] + self.w[1] * tw

    def aprender(self, y, tw, ta):
        x = np.array([1.0, tw])
        self.w += self.lr * (y - self.w @ x) * x


class MCR:
    def __init__(self, aire=True):
        self.aire = aire
        n = 3 if aire else 2
        self.b = np.array([W_CASA[0] + T_AGUA_REF * W_CASA[1], W_CASA[1], 0.0][:n])
        self.P = np.diag(np.array(SIGMA[:n]) ** 2)

    def x(self, tw, ta):
        v = [1.0, tw - T_AGUA_REF, ta - T_AIRE_REF]
        return np.array(v if self.aire else v[:2])

    def pred(self, tw, ta):
        return float(self.b @ self.x(tw, ta))

    def aprender(self, y, tw, ta):
        x = self.x(tw, ta)
        px = self.P @ x
        k = px / (x @ px + OLVIDO * RUIDO**2)
        self.b = self.b + k * (y - self.b @ x)
        self.P = (self.P - np.outer(k, px)) / OLVIDO


def evaluar(modelo, filas, dias_calentamiento=5):
    errores, vistos = [], set()
    for dia in sorted({f[0] for f in filas}):
        del_dia = [f for f in filas if f[0] == dia]
        if len(vistos) >= dias_calentamiento:
            errores += [p - modelo.pred(tw, ta) for _, p, tw, ta in del_dia]
        for _, p, tw, ta in del_dia:
            for _ in range(12):
                modelo.aprender(p, tw, ta)
        vistos.add(dia)
    e = np.array(errores)
    return np.abs(e).mean(), np.sqrt((e**2).mean()), (np.abs(e) > 150).mean() * 100, len(e)


if __name__ == "__main__":
    bd = sys.argv[1]
    desde = sys.argv[2] if len(sys.argv) > 2 else "2026-06-01"
    hasta = sys.argv[3] if len(sys.argv) > 3 else "2026-11-01"
    filas = horas_silent(bd, desde, hasta)
    P = np.array([f[1] for f in filas]); Tw = np.array([f[2] for f in filas]); Ta = np.array([f[3] for f in filas])
    print(f"{len(filas)} horas en Silent toda la hora, {len({f[0] for f in filas})} días ({desde} – {hasta})")
    print(f"correlación consumo–aire {np.corrcoef(P, Ta)[0, 1]:+.2f}, consumo–agua {np.corrcoef(P, Tw)[0, 1]:+.2f}, "
          f"agua–aire {np.corrcoef(Tw, Ta)[0, 1]:+.2f}\n")
    print("Antes de encender (con lo aprendido hasta el día anterior):")
    for nombre, modelo in (
        ("SGD de la 1.1.2, tasa 0,0002", SGD(0.0002)),
        ("SGD de la 1.1.2, tasa 0,0005", SGD(0.0005)),
        ("MCR solo con el agua", MCR(aire=False)),
        ("MCR con agua y aire (1.2.0)", MCR(aire=True)),
    ):
        mae, rmse, grandes, n = evaluar(modelo, filas)
        print(f"  {nombre:30s} error medio {mae:5.1f} W, RMSE {rmse:5.1f} W, horas con error > 150 W: {grandes:4.1f} % (n={n})")
