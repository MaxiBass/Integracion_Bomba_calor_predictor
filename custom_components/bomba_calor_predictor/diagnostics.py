"""Diagnóstico descargable (Ajustes → Dispositivos y servicios → la entrada →
⋮ → Descargar diagnóstico).

Reúne de una vez lo que en el incidente de «Boost no se activa» hubo que
pedir a mano (DECISIONES, «Valores que se pidió revisar»): la configuración
en uso, el modelo (con el método y, si hay aire, el estado del filtro), el
estado de cada entidad de origen con cuándo cambió, y si en la última
lectura habría aprendido y qué condición faltaba. No hay credenciales que
tapar: solo entity_id de la instalación.
"""
from __future__ import annotations

import math
from typing import Any

from homeassistant.core import HomeAssistant

from . import BombaCalorConfigEntry
from .config_flow import ENTIDADES, OPCIONALES
from .const import CLAMP


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: BombaCalorConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    config = coordinator.config
    fuentes = {}
    for clave in [*ENTIDADES, *(c for c in OPCIONALES if config.get(c))]:
        estado = hass.states.get(config.get(clave, ""))
        fuentes[config.get(clave)] = (
            {"state": estado.state, "last_changed": estado.last_changed.isoformat()}
            if estado
            else None
        )
    return {
        "entry": {"data": dict(entry.data), "options": dict(entry.options)},
        "config": dict(config),
        "model": {
            "metodo": coordinator.metodo,
            "weights": coordinator.weights,
            "samples": coordinator.samples,
            "predictions": coordinator.predictions,
            # Con aire: pesos centrados (consumo con el agua a 27 °C y el aire
            # a 30 °C, pendientes del agua y del aire), su desviación típica y
            # las temperaturas con las que ya ha aprendido.
            "kalman": {
                modo: {
                    "b": estado["b"],
                    "desviacion": [math.sqrt(estado["P"][i][i]) for i in range(3)],
                }
                for modo, estado in coordinator.filtros.items()
            },
            "rango": coordinator.rangos,
            "clamp": CLAMP,
            "last_trained": {
                modo: momento.isoformat() if momento else None
                for modo, momento in coordinator.last_trained.items()
            },
        },
        "sources": fuentes,
        "training": coordinator.entrenamiento,
        "last_update_success": coordinator.last_update_success,
    }
