"""Pruebas de la integración Bomba Calor Predictor. Se ejecutan sin pytest:

    /tmp/hav/bin/python tests/test_bomba_calor_predictor.py

Arrancan un Home Assistant real (el del venv) en un directorio temporal, con
la integración enlazada en `custom_components/`. Las entidades de las que
lee (temperatura del agua, consumo, modo, interruptor, consigna y, opcionales,
aire exterior y compresor en marcha) son estados puestos a mano, y el reloj del coordinator es falso para poder
simular los 10 minutos de estabilidad sin esperarlos: los cambios de estado
se fechan con ese mismo reloj.

Los entity_id de origen son inventados: este repositorio es público.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import importlib
import json
import logging
import shutil
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
BASE = RAIZ / "custom_components" / "bomba_calor_predictor"
DOMINIO = "bomba_calor_predictor"

T_AGUA = "sensor.agua_piscina"
T_AGUA_2 = "sensor.agua_piscina_retorno"
CONSUMO = "sensor.consumo_bomba"
MODO = "select.modo_bomba"
BOMBA = "switch.bomba_calor"
CONSIGNA = "number.consigna_agua"
AIRE = "sensor.aire_exterior"
COMPRESOR = "binary_sensor.compresor_bomba"
OPCIONALES = {"sensor_t_ext", "sensor_compresor"}

DATOS_ALTA = {
    "sensor_t_agua": T_AGUA,
    "sensor_consumo": CONSUMO,
    "sensor_modo": MODO,
    "switch_bomba": BOMBA,
    "number_setpoint": CONSIGNA,
    "modo_silent_value": "Silent_heat",
    "modo_boost_value": "Boost_heat",
    "learning_rate": 0.0005,
}

fallos: list[str] = []


def comprobar(condicion: bool, etiqueta: str) -> None:
    if condicion:
        print(f"  OK    {etiqueta}")
    else:
        print(f"  FALLO {etiqueta}")
        fallos.append(etiqueta)


def importar(nombre: str):
    """El módulo de la integración, o None si todavía no existe."""
    try:
        return importlib.import_module(f"custom_components.bomba_calor_predictor.{nombre}")
    except ImportError:
        return None


# ── Ficheros estáticos ───────────────────────────────────────────────


def test_manifest_y_traducciones() -> None:
    print("\nManifest y traducciones")

    manifest = json.loads((BASE / "manifest.json").read_text("utf-8"))
    comprobar(
        "github.com/MaxiBass/" in manifest.get("documentation", "")
        and "github.com/MaxiBass/" in manifest.get("issue_tracker", ""),
        f"manifest apunta al repo ({manifest.get('documentation')})",
    )
    comprobar(manifest.get("codeowners") == ["@MaxiBass"], f"codeowners {manifest.get('codeowners')}")
    comprobar(manifest.get("iot_class") == "calculated",
              f"iot_class «calculated»: calcula a partir de otras entidades ({manifest.get('iot_class')!r})")
    comprobar(manifest.get("single_config_entry") is True, "solo se puede dar de alta una vez (comparten el modelo guardado)")
    comprobar(manifest.get("integration_type") == "service", f"integration_type {manifest.get('integration_type')!r}")
    comprobar("description" not in manifest, "sin la clave «description», que el manifest no admite")
    comprobar(
        "updatetest" not in (BASE / "__init__.py").read_text("utf-8"),
        "sin la marca de prueba de HACS en __init__.py",
    )

    carpeta = BASE / "translations"
    if not carpeta.exists():
        comprobar(False, "existe translations/ (HA no lee strings.json en una integración custom)")
        return
    es = json.loads((carpeta / "es.json").read_text("utf-8"))
    en = json.loads((carpeta / "en.json").read_text("utf-8"))
    cadenas = json.loads((BASE / "strings.json").read_text("utf-8"))

    def claves(d: dict, prefijo: str = "") -> set[str]:
        salida = set()
        for k, v in d.items():
            salida |= claves(v, f"{prefijo}{k}.") if isinstance(v, dict) else {f"{prefijo}{k}"}
        return salida

    comprobar(claves(es) == claves(en), "es.json y en.json tienen las mismas claves")
    comprobar(es == cadenas, "strings.json coincide con es.json")
    comprobar(es != en, "en.json no es una copia de es.json")
    for paso in (es["config"]["step"]["user"], es["options"]["step"]["init"]):
        comprobar(OPCIONALES <= set(paso["data"]) and OPCIONALES <= set(paso.get("data_description", {})),
                  "el aire y el compresor tienen etiqueta y explicación en el alta y en las opciones")

    from PIL import Image

    tamanos = {}
    for nombre in ("icon.png", "icon@2x.png"):
        ruta = BASE / "brand" / nombre
        tamanos[nombre] = Image.open(ruta).size if ruta.exists() else None
    comprobar(tamanos == {"icon.png": (256, 256), "icon@2x.png": (512, 512)},
              f"icono propio en brand/ con los tamaños de HA {tamanos}")
    comprobar(not (RAIZ / "icon.png").exists() and not (RAIZ / "logo.png").exists(),
              "sin iconos sueltos en la raíz del repo (HACS no los lee)")


# ── Home Assistant real ──────────────────────────────────────────────


class Reloj:
    """Sustituye a dt_util en el coordinator: utcnow() devuelve `ahora`."""

    def __init__(self) -> None:
        from homeassistant.util import dt as dt_util

        self._real = dt_util
        self.ahora = dt_util.utcnow()

    def utcnow(self):
        return self.ahora

    def avanzar(self, minutos: float) -> None:
        self.ahora += timedelta(minutes=minutos)

    def __getattr__(self, nombre):
        return getattr(self._real, nombre)


class _Registros(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.mensajes: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.mensajes.append(record.getMessage())


async def _arrancar_hass(directorio: Path):
    from homeassistant import bootstrap, config_entries, core, loader
    from homeassistant.core_config import async_process_ha_core_config
    from homeassistant.setup import async_setup_component

    hass = core.HomeAssistant(str(directorio))
    loader.async_setup(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    await loader.async_get_custom_components(hass)
    assert await bootstrap.async_load_base_functionality(hass)
    for dominio in bootstrap.CORE_INTEGRATIONS:
        assert await async_setup_component(hass, dominio, {}), dominio
    await async_process_ha_core_config(hass, {"time_zone": "Europe/Madrid"})
    hass.set_state(core.CoreState.running)
    return hass


def _entidad(hass, unique_id: str) -> str:
    from homeassistant.helpers import entity_registry as er

    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMINIO, unique_id)
    assert entity_id, f"no existe sensor {unique_id}"
    return entity_id


async def _paso(nombre: str, coro) -> None:
    """Un fallo inesperado en un apartado no impide ver los demás."""
    try:
        await coro
    except Exception as err:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        comprobar(False, f"{nombre}: excepción inesperada {err!r}")


async def _rechaza(coro) -> bool:
    """True si el formulario no acepta los datos (error en el formulario o datos inválidos)."""
    from homeassistant.data_entry_flow import InvalidData

    try:
        resultado = await coro
    except InvalidData:
        return True
    return resultado.get("type") == "form" and bool(resultado.get("errors"))


class Contexto:
    def __init__(self, hass, reloj: Reloj, registros: _Registros, directorio: Path) -> None:
        self.hass = hass
        self.reloj = reloj
        self.registros = registros
        self.directorio = directorio
        self.entrada = None

    def poner(self, entity_id: str, valor, **atributos) -> None:
        """Cambia una entidad de origen con la hora del reloj falso."""
        self.hass.states.async_set(entity_id, str(valor), atributos, timestamp=self.reloj.ahora.timestamp())

    @property
    def coord(self):
        return self.entrada.runtime_data

    def estado(self, unique_suffix: str):
        return self.hass.states.get(_entidad(self.hass, f"{self.entrada.entry_id}_{unique_suffix}"))

    async def ciclo(self, minutos: float = 5) -> None:
        """Avanza el reloj y hace una actualización, como cada 5 minutos en casa."""
        self.reloj.avanzar(minutos)
        await self.coord.async_refresh()
        await self.hass.async_block_till_done()

    @property
    def muestras(self) -> dict:
        return dict(self.coord.samples)


async def _recorrido(directorio: Path) -> None:
    registros = _Registros()
    logging.getLogger().addHandler(registros)
    hass = await _arrancar_hass(directorio)
    reloj = Reloj()
    coordinador = importar("coordinator")
    coordinador.dt_util = reloj
    ctx = Contexto(hass, reloj, registros, directorio)

    # La bomba se acaba de encender en Silent, calentando.
    ctx.poner(T_AGUA, 26.0, unit_of_measurement="°C")
    ctx.poner(T_AGUA_2, 24.0, unit_of_measurement="°C")
    ctx.poner(CONSUMO, 1100, unit_of_measurement="W")
    ctx.poner(MODO, "Silent_heat", options=["Silent_heat", "Boost_heat", "Auto_heat"])
    ctx.poner(BOMBA, "on")
    ctx.poner(CONSIGNA, 30)
    ctx.poner(AIRE, 30.0, unit_of_measurement="°C")
    ctx.poner(COMPRESOR, "on")

    try:
        await _paso("alta", _alta(ctx))
        if ctx.entrada is not None:
            for nombre, funcion in (
                ("entidades", _entidades),
                ("aprendizaje", _aprendizaje),
                ("arranque", _arranque),
                ("tope", _tope),
                ("estabilidad", _estabilidad),
                ("servicios", _servicios),
                ("opciones", _opciones),
                ("diagnóstico", _diagnostico),
                ("aire", _aire),
                ("rango", _rango_sgd),
                ("compresor", _compresor),
                ("guardado", _guardado),
                ("recarga", _recarga),
            ):
                await _paso(nombre, funcion(ctx))
    finally:
        await hass.async_stop(force=True)
        logging.getLogger().removeHandler(registros)


async def _formulario(hass, datos: dict) -> dict:
    """Un alta completa por el formulario. Si la integración la acepta por
    error, se borra la entrada creada para que no estorbe a lo siguiente."""
    from homeassistant.data_entry_flow import InvalidData

    flujo = await hass.config_entries.flow.async_init(DOMINIO, context={"source": "user"})
    if flujo.get("type") != "form":
        return flujo
    try:
        resultado = await hass.config_entries.flow.async_configure(flujo["flow_id"], datos)
    except InvalidData:
        hass.config_entries.flow.async_abort(flujo["flow_id"])
        return {"type": "form", "errors": {"base": "datos no válidos para el esquema"}}
    await hass.async_block_till_done()
    if resultado.get("type") == "form":
        hass.config_entries.flow.async_abort(flujo["flow_id"])
    return resultado


async def _alta(ctx: Contexto) -> None:
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.helpers import translation

    hass = ctx.hass
    print("\n  · alta por el formulario")
    textos = await translation.async_get_translations(hass, "es", "config", {DOMINIO})
    etiqueta = textos.get(f"component.{DOMINIO}.config.step.user.data.sensor_t_agua")
    esperada = json.loads((BASE / "strings.json").read_text("utf-8"))["config"]["step"]["user"]["data"]["sensor_t_agua"]
    comprobar(etiqueta == esperada,
              f"HA carga las traducciones del formulario, no salen las claves en crudo ({etiqueta!r})")

    async def rechazada(datos: dict) -> tuple[bool, dict]:
        resultado = await _formulario(hass, datos)
        aceptada = resultado.get("type") == "create_entry"
        for entrada in hass.config_entries.async_entries(DOMINIO):
            await hass.config_entries.async_remove(entrada.entry_id)
        await hass.async_block_till_done()
        return not aceptada, resultado.get("errors") or {}

    ok, errores = await rechazada({**DATOS_ALTA, "sensor_t_agua": "sensor.no_existe"})
    comprobar(ok and errores == {"sensor_t_agua": "entity_not_found"},
              f"una entidad que no existe se rechaza ({errores})")
    ok, _ = await rechazada({**DATOS_ALTA, "learning_rate": 0})
    comprobar(ok, "una learning rate de 0 se rechaza (con 0 el modelo no aprende nunca)")
    ok, _ = await rechazada({**DATOS_ALTA, "learning_rate": 0.002})
    comprobar(ok, "y una de 0,002 también: con el agua a 32 °C el SGD diverge (rango 0,000001–0,001, §R.7)")

    fin = await _formulario(hass, dict(DATOS_ALTA))
    await hass.async_block_till_done()
    entrada = fin.get("result")
    comprobar(fin.get("type") == "create_entry" and entrada is not None, f"crea la entrada ({fin.get('type')})")
    if entrada is None:
        return
    ctx.entrada = entrada
    comprobar(entrada.state is ConfigEntryState.LOADED, f"la entrada carga ({entrada.state})")
    comprobar(entrada.title == "Bomba Calor Predictor SC984" and entrada.version == 1
              and set(entrada.data) == set(DATOS_ALTA),
              "título, versión 1 y datos con la misma forma que la entrada de casa (no hace falta migrar)")

    otra = await _formulario(hass, dict(DATOS_ALTA))
    comprobar(otra.get("type") == "abort" and otra.get("reason") == "single_instance_allowed",
              f"una segunda entrada se rechaza: compartirían el modelo guardado ({otra.get('type')}, {otra.get('reason')})")
    for sobrante in hass.config_entries.async_entries(DOMINIO):
        if sobrante.entry_id != entrada.entry_id:
            await hass.config_entries.async_remove(sobrante.entry_id)
    await hass.async_block_till_done()


async def _entidades(ctx: Contexto) -> None:
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    hass, entrada = ctx.hass, ctx.entrada
    print("\n  · entidades y avisos de HA")
    registro_e = er.async_get(hass)
    entidades = er.async_entries_for_config_entry(registro_e, entrada.entry_id)
    eid = entrada.entry_id
    esperados = {f"{eid}_{tipo}_{modo}" for tipo in ("prediccion", "error", "muestras") for modo in ("silent", "boost")}
    comprobar({e.unique_id for e in entidades} == esperados, "los 6 sensores de siempre, con los mismos unique_id")
    comprobar({e.entity_id for e in entidades} == {
        "sensor.bdc_prediccion_consumo_silent", "sensor.bdc_prediccion_consumo_boost",
        "sensor.bdc_error_prediccion_silent", "sensor.bdc_error_prediccion_boost",
        "sensor.bdc_muestras_silent", "sensor.bdc_muestras_boost",
    }, f"y los mismos nombres y entity_id que en casa {sorted(e.entity_id for e in entidades)}")

    dispositivos = dr.async_entries_for_config_entry(dr.async_get(hass), eid)
    comprobar(not dispositivos and all(e.device_id is None for e in entidades),
              "sin dispositivo: con uno, HA 2026.9 pondría su nombre delante de los entity_id nuevos")
    nombre = hass.states.get("sensor.bdc_prediccion_consumo_silent").attributes.get("friendly_name")
    comprobar(nombre == "BDC Prediccion Consumo Silent", f"el nombre visible es el de siempre ({nombre!r})")

    propios = [m for m in ctx.registros.mensajes if DOMINIO in m and "has not been tested" not in m]
    comprobar(not propios, f"ningún aviso de HA sobre la integración ({propios})")

    silent = ctx.estado("prediccion_silent")
    boost = ctx.estado("prediccion_boost")
    # Priores: silent 950 − 3·26 = 872; boost 1900 + 15·26 = 2290.
    comprobar(silent.state == "872.0" and boost.state == "2290.0",
              f"predicciones con los priores y el agua a 26 °C ({silent.state}, {boost.state})")
    comprobar(silent.attributes.get("w0_base") == 950.0 and silent.attributes.get("muestras") == 0,
              "con los pesos y las muestras como atributos")


async def _aprendizaje(ctx: Contexto) -> None:
    hass = ctx.hass
    print("\n  · aprendizaje: solo con muestras estables")

    await ctx.ciclo(5)
    comprobar(ctx.muestras == {"silent": 0, "boost": 0},
              "a los 5 minutos de cargar aún no aprende (pide 10 de estabilidad)")
    await ctx.ciclo(6)
    comprobar(ctx.muestras["silent"] == 1, f"a los 11 minutos aprende una muestra Silent ({ctx.muestras})")
    error = ctx.estado("error_silent").state
    comprobar(error == str(round(1100 - 872.0, 1)), f"error = real − predicho ({error})")
    fichero = ctx.directorio / ".storage" / "bomba_calor_predictor_model"
    comprobar(not fichero.exists(), "no escribe en disco en cada muestra (guardado retrasado)")

    ctx.poner(CONSIGNA, "unavailable")
    await ctx.ciclo(5)
    comprobar(ctx.muestras["silent"] == 1,
              f"sin consigna conocida no aprende: no se sabe si la bomba está modulando ({ctx.muestras})")
    ctx.poner(CONSIGNA, 30)

    # Cambio a Boost y vuelta a Silent entre dos lecturas: el consumo aún
    # está en transición, aunque las dos lecturas vean Silent.
    ctx.reloj.avanzar(1)
    ctx.poner(MODO, "Boost_heat", options=["Silent_heat", "Boost_heat"])
    ctx.reloj.avanzar(2)
    ctx.poner(MODO, "Silent_heat", options=["Silent_heat", "Boost_heat"])
    await ctx.ciclo(2)
    comprobar(ctx.muestras["silent"] == 1,
              f"un cambio de modo entre dos lecturas también cuenta: no aprende ({ctx.muestras})")
    await ctx.ciclo(11)
    comprobar(ctx.muestras["silent"] == 2, "pasados 10 minutos desde ese cambio, vuelve a aprender")

    ctx.reloj.avanzar(1)
    ctx.poner(BOMBA, "off")
    ctx.reloj.avanzar(1)
    ctx.poner(BOMBA, "on")
    await ctx.ciclo(3)
    comprobar(ctx.muestras["silent"] == 2, f"la bomba apagada y encendida entre dos lecturas: no aprende ({ctx.muestras})")
    await ctx.ciclo(11)

    antes = dict(ctx.muestras)
    ctx.poner(CONSUMO, 150)
    await ctx.ciclo(5)
    ctx.poner(CONSUMO, 1100)
    ctx.poner(T_AGUA, 29.5)
    await ctx.ciclo(5)
    ctx.poner(T_AGUA, 26.0)
    comprobar(ctx.muestras == antes, "ni con consumo de standby ni con el agua casi en la consigna")

    ctx.poner(MODO, "Boost_heat", options=["Silent_heat", "Boost_heat"])
    ctx.poner(CONSUMO, 2400)
    await ctx.ciclo(5)
    comprobar(ctx.muestras["boost"] == 0, "recién pasada a Boost no aprende")
    comprobar(ctx.estado("error_silent").state == "unknown" and ctx.estado("error_boost").state != "unknown",
              "el error de Silent se vacía cuando la bomba está en Boost")
    await ctx.ciclo(6)
    comprobar(ctx.muestras["boost"] == 1,
              f"a los 11 minutos del cambio real a Boost aprende, aunque la integración lo viera 5 min tarde ({ctx.muestras})")
    ctx.poner(MODO, "Silent_heat", options=["Silent_heat", "Boost_heat"])
    ctx.poner(CONSUMO, 1100)
    await hass.async_block_till_done()


async def _arranque(ctx: Contexto) -> None:
    hass, entrada = ctx.hass, ctx.entrada
    print("\n  · arranque con el sensor del agua aún sin valor")
    ctx.poner(T_AGUA, "unavailable")
    await hass.config_entries.async_reload(entrada.entry_id)
    await hass.async_block_till_done()
    comprobar(ctx.estado("prediccion_boost").state == "unknown", "sin temperatura del agua no hay predicción")
    ctx.poner(T_AGUA, 26.0)
    await hass.async_block_till_done()
    estado = ctx.estado("prediccion_boost").state
    comprobar(estado != "unknown",
              f"en cuanto llega la temperatura hay predicción, sin esperar 5 minutos ({estado})")
    comprobar(ctx.muestras["boost"] == 1, "y el modelo guardado se conserva tras recargar")
    guardado = json.loads((ctx.directorio / ".storage" / "bomba_calor_predictor_model").read_text("utf-8"))
    comprobar(guardado["data"]["samples"] == {"silent": 3, "boost": 1},
              f"al descargar se escribe lo pendiente ({guardado['data']['samples']})")


async def _tope(ctx: Contexto) -> None:
    hass, entrada = ctx.hass, ctx.entrada
    print("\n  · tope de la predicción Silent")
    fichero = ctx.directorio / ".storage" / "bomba_calor_predictor_model"
    original = fichero.read_text("utf-8")

    async def predecir_con(pesos: dict) -> str:
        contenido = json.loads(original)
        contenido["data"]["weights"]["silent"] = pesos
        fichero.write_text(json.dumps(contenido), "utf-8")
        await hass.config_entries.async_reload(entrada.entry_id)
        await hass.async_block_till_done()
        return ctx.estado("prediccion_silent").state

    # Con la bomba apagada se predice igual, pero no se entrena al recargar.
    ctx.poner(BOMBA, "off")
    # Pesos del modelo de casa el 05/10/2026 (1136 muestras Silent); a 26 °C
    # la bomba consumía entre 1305 y 1335 W.
    estado = await predecir_con({"w0": 950.633, "w2": 13.556078})
    comprobar(estado == "1303.1",
              f"en Silent predice lo aprendido (1303 W a 26 °C), sin recortarlo a 1200 W ({estado})")
    estado = await predecir_con({"w0": 4000.0, "w2": 100.0})
    comprobar(estado == "1500.0", f"pero un modelo que se dispara sigue acotado a 1500 W ({estado})")

    contenido = json.loads(original)
    contenido["data"]["weights"] = {"silent": {"w0": 950.0, "w2": -3.0}}
    contenido["data"]["samples"] = {"silent": 4}
    fichero.write_text(json.dumps(contenido), "utf-8")
    await hass.config_entries.async_reload(entrada.entry_id)
    await hass.async_block_till_done()
    comprobar(ctx.estado("prediccion_boost").state == "2290.0" and ctx.muestras == {"silent": 4, "boost": 0},
              f"un fichero sin el modo Boost arranca ese modo con los priores, sin KeyError ({ctx.estado('prediccion_boost').state})")

    fichero.write_text(original, "utf-8")
    ctx.poner(BOMBA, "on")
    await hass.config_entries.async_reload(entrada.entry_id)
    await hass.async_block_till_done()


async def _estabilidad(ctx: Contexto) -> None:
    hass = ctx.hass
    print("\n  · estabilidad del SGD y consumo en kW")
    await hass.services.async_call(DOMINIO, "set_learning_rate", {"learning_rate": 0.001}, blocking=True)
    comprobar(await _rechaza_servicio(hass, {"learning_rate": 0.002}),
              "el servicio no admite tasas por encima de 0,001")
    # Agua a 32 °C (consigna 36) con la tasa máxima: antes, con hasta 0,1,
    # los pesos se disparaban hasta los límites en una muestra.
    ctx.poner(CONSIGNA, 36)
    ctx.poner(T_AGUA, 32.0)
    ctx.poner(CONSUMO, 1.4, unit_of_measurement="kW")
    await ctx.ciclo(11)
    antes = ctx.muestras["silent"]
    errores = []
    for _ in range(40):
        await ctx.ciclo(5)
        errores.append(abs(float(ctx.estado("error_silent").state)))
    comprobar(ctx.muestras["silent"] == antes + 40,
              f"un consumo en kW se pasa a W y aprende (antes 1,4 < 200 W y nunca aprendía) ({ctx.muestras})")
    from custom_components.bomba_calor_predictor.const import WEIGHT_LIMITS

    w = ctx.coord.weights["silent"]
    comprobar(errores[-1] < errores[0] and errores[-1] < 20
              and WEIGHT_LIMITS["w2"][0] < w["w2"] < WEIGHT_LIMITS["w2"][1],
              f"con la tasa máxima y el agua a 32 °C converge (error {errores[0]:.0f} → {errores[-1]:.0f} W, w2={w['w2']})")
    ctx.poner(CONSIGNA, 30)
    ctx.poner(T_AGUA, 26.0)
    ctx.poner(CONSUMO, 1100, unit_of_measurement="W")
    # Bomba recién encendida otra vez, para que lo siguiente no aprenda.
    ctx.poner(BOMBA, "off")
    ctx.poner(BOMBA, "on")
    await hass.async_block_till_done()


async def _rechaza_servicio(hass, datos: dict) -> bool:
    import voluptuous as vol

    try:
        await hass.services.async_call(DOMINIO, "set_learning_rate", datos, blocking=True)
    except vol.Invalid:
        return True
    return False


async def _servicios(ctx: Contexto) -> None:
    hass, entrada = ctx.hass, ctx.entrada
    print("\n  · servicios")
    coord = ctx.coord
    await hass.services.async_call(DOMINIO, "set_learning_rate", {"learning_rate": 0.0003}, blocking=True)
    await hass.async_block_till_done()
    comprobar(entrada.options.get("learning_rate") == 0.0003, "set_learning_rate guarda la tasa en las opciones")
    comprobar(ctx.coord is coord and coord._config.get("learning_rate") == 0.0003,
              "y la aplica en caliente, sin recargar (recargar reinicia los 10 min de estabilidad)")

    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized

    # (El primer usuario que se crea es el propietario.)
    jefe = await hass.auth.async_create_user("Jefe", group_ids=["system-admin"])
    normal = await hass.auth.async_create_user("Normal", group_ids=["system-users"])
    muestras = dict(ctx.muestras)
    negados = 0
    for servicio, datos in (("reset_modelo", {}), ("set_learning_rate", {"learning_rate": 0.0009})):
        try:
            await hass.services.async_call(DOMINIO, servicio, datos, blocking=True, context=Context(user_id=normal.id))
        except Unauthorized:
            negados += 1
    comprobar(negados == 2 and ctx.muestras == muestras and entrada.options.get("learning_rate") == 0.0003,
              "un usuario sin permisos de administrador no puede borrar lo aprendido ni cambiar la tasa")
    await hass.services.async_call(DOMINIO, "reset_modelo", {}, blocking=True, context=Context(user_id=jefe.id))
    await hass.async_block_till_done()
    pesos = ctx.coord.weights
    comprobar(ctx.muestras == {"silent": 0, "boost": 0} and pesos["silent"] == {"w0": 950.0, "w2": -3.0}
              and pesos["boost"] == {"w0": 1900.0, "w2": 15.0},
              "reset_modelo vuelve a los priores y pone las muestras a 0")
    comprobar(all(v is None for v in ctx.coord.last_trained.values()) and ctx.coord._errors["boost"] is None,
              "y olvida la última muestra aprendida y los errores del modelo anterior")
    error = ctx.estado("error_silent")
    comprobar(error.attributes.get("device_class") == "power", "el error es una potencia (device_class power)")


async def _opciones(ctx: Contexto) -> None:
    hass, entrada = ctx.hass, ctx.entrada
    print("\n  · opciones")
    flujo = await hass.config_entries.options.async_init(entrada.entry_id)
    campos = {str(k) for k in flujo["data_schema"].schema}
    comprobar(campos == set(DATOS_ALTA) | OPCIONALES,
              f"se pueden cambiar todas las entidades, los valores del modo y el aire y el compresor (opcionales) {sorted(campos)}")
    actuales = {**entrada.data, **entrada.options}

    comprobar(await _rechaza(hass.config_entries.options.async_configure(
        flujo["flow_id"], {k: actuales[k] for k in campos if k in actuales} | {"sensor_t_agua": "sensor.no_existe"}
    )), "una entidad que no existe se rechaza")
    if not hass.config_entries.options.async_progress_by_handler(entrada.entry_id):
        flujo = await hass.config_entries.options.async_init(entrada.entry_id)
    comprobar(await _rechaza(hass.config_entries.options.async_configure(
        flujo["flow_id"], {k: actuales[k] for k in campos if k in actuales} | {"learning_rate": 0}
    )), "una learning rate de 0 se rechaza")
    if not hass.config_entries.options.async_progress_by_handler(entrada.entry_id):
        flujo = await hass.config_entries.options.async_init(entrada.entry_id)

    fin = await hass.config_entries.options.async_configure(
        flujo["flow_id"], {k: actuales[k] for k in campos if k in actuales} | {"sensor_t_agua": T_AGUA_2}
    )
    await hass.async_block_till_done()
    comprobar(fin.get("type") == "create_entry", f"un cambio válido se guarda ({fin.get('type')})")
    # Priores tras el reset: boost 1900 + 15·24 = 2260.
    comprobar(ctx.estado("prediccion_boost").state == "2260.0",
              f"y se usa el sensor nuevo ({ctx.estado('prediccion_boost').state})")


async def _diagnostico(ctx: Contexto) -> None:
    from homeassistant import loader

    hass, entrada = ctx.hass, ctx.entrada
    print("\n  · icono y diagnóstico")
    integ = await loader.async_get_integration(hass, DOMINIO)
    comprobar(integ.has_branding, "HA ve el icono propio (carpeta brand/)")
    diagnostics = importar("diagnostics")
    comprobar(diagnostics is not None, "existe diagnostics.py")
    if diagnostics is None:
        return
    diag = await diagnostics.async_get_config_entry_diagnostics(hass, entrada)
    json.dumps(diag, default=str)
    comprobar(diag["config"]["sensor_t_agua"] == T_AGUA_2 and "silent" in diag["model"]["weights"]
              and "predictions" in diag["model"],
              "trae la configuración en uso y el modelo")
    fuentes = diag.get("sources", {})
    comprobar(fuentes.get(BOMBA, {}).get("state") == "on" and "last_changed" in fuentes.get(MODO, {}),
              "y el estado de cada entidad de origen, con cuándo cambió")
    comprobar("training" in diag and "can_train" in diag["training"],
              "y si ahora mismo aprendería y por qué no (lo que se buscaba en el incidente de Boost)")


async def _cambiar_opciones(ctx: Contexto, **cambios):
    """Guarda las opciones con estos cambios (None = dejar el campo vacío).
    Devuelve el resultado del formulario, o None si no admite los datos."""
    from homeassistant.data_entry_flow import InvalidData

    hass, entrada = ctx.hass, ctx.entrada
    flujo = await hass.config_entries.options.async_init(entrada.entry_id)
    campos = {str(k) for k in flujo["data_schema"].schema}
    actuales = {**entrada.data, **entrada.options}
    datos = {k: actuales[k] for k in campos if actuales.get(k) not in (None, "")}
    for clave, valor in cambios.items():
        if valor is None:
            datos.pop(clave, None)
        else:
            datos[clave] = valor
    try:
        fin = await hass.config_entries.options.async_configure(flujo["flow_id"], datos)
    except InvalidData:
        hass.config_entries.options.async_abort(flujo["flow_id"])
        return None
    await hass.async_block_till_done()
    if fin.get("type") == "form":
        hass.config_entries.options.async_abort(flujo["flow_id"])
    return fin


async def _prediccion_en(ctx: Contexto, t_agua: float, t_aire: float) -> float:
    """La predicción Silent con ese agua y ese aire, con la bomba apagada (no aprende)."""
    ctx.poner(BOMBA, "off")
    ctx.poner(T_AGUA_2, t_agua, unit_of_measurement="°C")
    ctx.poner(AIRE, t_aire, unit_of_measurement="°C")
    await ctx.ciclo(5)
    return float(ctx.estado("prediccion_silent").state)


def _consumo_real(t_agua: float, t_aire: float) -> float:
    """La bomba simulada: como en casa en verano, gasta menos cuanto más calor hace
    (el control baja la frecuencia del compresor) y algo más con el agua más caliente."""
    return 1100 + 8 * (t_agua - 27) - 38 * (t_aire - 30)


async def _aire(ctx: Contexto) -> None:
    hass, entrada = ctx.hass, ctx.entrada
    print("\n  · temperatura del aire: mínimos cuadrados recursivos")
    fichero = ctx.directorio / ".storage" / "bomba_calor_predictor_model"

    # El modelo de casa el 18/12/2026 (aprendido por SGD), con la bomba apagada.
    ctx.poner(BOMBA, "off")
    ctx.poner(T_AGUA_2, 26.0, unit_of_measurement="°C")
    fichero.write_text(json.dumps({"version": 1, "minor_version": 1, "key": "bomba_calor_predictor_model", "data": {
        "weights": {"silent": {"w0": 950.5975, "w2": 13.093791}, "boost": {"w0": 1899.6197, "w2": 3.876011}},
        "samples": {"silent": 1138, "boost": 148}}}), "utf-8")
    await hass.config_entries.async_reload(entrada.entry_id)
    await hass.async_block_till_done()
    antes = ctx.estado("prediccion_silent").state
    comprobar(antes == "1291.0", f"con el modelo de casa predice 1291 W con el agua a 26 °C ({antes})")

    rechazo = await _cambiar_opciones(ctx, sensor_t_ext="sensor.no_existe")
    comprobar(rechazo is None or bool(rechazo.get("errors")), "un sensor de aire que no existe se rechaza")
    fin = await _cambiar_opciones(ctx, sensor_t_ext=AIRE)
    comprobar(fin is not None and fin.get("type") == "create_entry", "el aire se añade desde las opciones")
    if fin is None or fin.get("type") != "create_entry":
        return
    estado = ctx.estado("prediccion_silent")
    comprobar(estado.state == "1291.0",
              f"al añadir el aire la predicción no salta: parte de lo aprendido, con la pendiente del aire a 0 ({estado.state})")
    comprobar(estado.attributes.get("metodo") == "mínimos cuadrados recursivos"
              and estado.attributes.get("w1_t_aire") == 0.0,
              f"y lo dice en los atributos ({estado.attributes.get('metodo')}, w1 {estado.attributes.get('w1_t_aire')})")

    # Ocho sesiones de una hora con distinto agua y aire, 12 muestras cada una.
    ctx.poner(CONSIGNA, 36)
    ruido = [15, -10, 5, -20, 10, 0, -5, 20, -15, 10, -5, 5]
    inicio = ctx.muestras["silent"]
    for t_agua, t_aire in [(26, 27), (26, 33), (28, 29), (28, 36), (30, 31), (30, 26), (27, 38), (29, 28)]:
        ctx.poner(BOMBA, "on")
        ctx.poner(T_AGUA_2, t_agua, unit_of_measurement="°C")
        ctx.poner(AIRE, t_aire, unit_of_measurement="°C")
        ctx.poner(CONSUMO, _consumo_real(t_agua, t_aire) + ruido[0], unit_of_measurement="W")
        await ctx.ciclo(11)
        for r in ruido[1:]:
            ctx.poner(CONSUMO, _consumo_real(t_agua, t_aire) + r, unit_of_measurement="W")
            await ctx.ciclo(5)
        ctx.poner(BOMBA, "off")
    aprendidas = ctx.muestras["silent"] - inicio
    comprobar(aprendidas == 96, f"aprende las 96 muestras ({aprendidas})")
    atributos = ctx.estado("prediccion_silent").attributes
    w1, w2 = atributos.get("w1_t_aire"), atributos.get("w2_t_agua")
    comprobar(w1 is not None and abs(w1 + 38) < 3 and abs(w2 - 8) < 4,
              f"encuentra el efecto del aire (−38 W/°C) y el del agua (+8 W/°C) en una tarde ({w1}, {w2})")
    p_27_30 = await _prediccion_en(ctx, 27, 30)
    p_28_36 = await _prediccion_en(ctx, 28, 36)
    comprobar(abs(p_27_30 - 1100) < 10 and abs(p_28_36 - 880) < 15,
              f"y predice bien: {p_27_30} W con 27/30 °C (real 1100) y {p_28_36} W con 28/36 °C (real 880)")

    # Una muestra mala (el compresor arrancando: 500 W) apenas mueve el modelo.
    ctx.poner(T_AGUA_2, 27.0, unit_of_measurement="°C")
    ctx.poner(AIRE, 30.0, unit_of_measurement="°C")
    ctx.poner(BOMBA, "on")
    ctx.poner(CONSUMO, 500, unit_of_measurement="W")
    n = ctx.muestras["silent"]
    await ctx.ciclo(11)
    comprobar(ctx.muestras["silent"] == n + 1, "la muestra mala se aprende (no hay nada que la distinga)")
    despues = await _prediccion_en(ctx, 27, 30)
    comprobar(abs(despues - p_27_30) < 30,
              f"una muestra mala de 500 W mueve la predicción {despues - p_27_30:+.1f} W (con el SGD de casa, ~−100 W)")

    # Sin aire no aprende, pero sigue prediciendo con el último valor.
    ctx.poner(CONSUMO, _consumo_real(27, 30), unit_of_measurement="W")
    ctx.poner(T_AGUA_2, 27.0, unit_of_measurement="°C")
    ctx.poner(AIRE, 30.0, unit_of_measurement="°C")
    ctx.poner(BOMBA, "on")
    await ctx.ciclo(11)
    n = ctx.muestras["silent"]
    ctx.poner(AIRE, "unavailable")
    await ctx.ciclo(5)
    prediccion = ctx.estado("prediccion_silent").state
    comprobar(ctx.muestras["silent"] == n and ctx.coord.entrenamiento["condiciones"].get("t_aire_valida") is False,
              "con el aire sin valor no aprende")
    comprobar(prediccion not in ("unknown", "unavailable"), f"pero sigue prediciendo con el último aire conocido ({prediccion})")

    # Fuera de lo aprendido (aire 26–38 °C) no extrapola: usa el borde, con 2 °C de margen.
    a24 = await _prediccion_en(ctx, 27, 24)
    a10 = await _prediccion_en(ctx, 27, 10)
    a25 = await _prediccion_en(ctx, 27, 25)
    comprobar(a10 == a24 and a25 != a24,
              f"con el aire a 10 °C predice lo mismo que a 24 °C, sin extrapolar la recta del verano ({a10}, {a24}, {a25})")

    # Se guarda y se recupera tal cual.
    a36 = await _prediccion_en(ctx, 27, 36)
    await hass.config_entries.async_reload(entrada.entry_id)
    await hass.async_block_till_done()
    guardado = json.loads(fichero.read_text("utf-8"))["data"]
    estado_filtro = (guardado.get("kalman") or {}).get("silent") or {}
    comprobar(len(estado_filtro.get("b", [])) == 3 and len(estado_filtro.get("P", [])) == 3 and "silent" in guardado.get("rango", {}),
              "guarda el estado del filtro (pesos y covarianza) y el rango aprendido")
    tras_recarga = await _prediccion_en(ctx, 27, 36)
    comprobar(tras_recarga == a36, f"y tras recargar predice lo mismo ({tras_recarga}, antes {a36})")

    diagnostics = importar("diagnostics")
    diag = await diagnostics.async_get_config_entry_diagnostics(hass, entrada)
    json.dumps(diag, default=str)
    comprobar(diag["model"].get("metodo") == "mínimos cuadrados recursivos" and "silent" in diag["model"].get("kalman", {})
              and AIRE in diag["sources"],
              "el diagnóstico trae el método, el estado del filtro y el sensor de aire")

    # Quitar el aire vuelve al SGD sin saltos, y ponerlo otra vez recupera la pendiente.
    fin = await _cambiar_opciones(ctx, sensor_t_ext=None)
    comprobar(fin is not None and fin.get("type") == "create_entry" and entrada.options.get("sensor_t_ext") == "",
              "el aire se puede quitar desde las opciones (queda vacío aunque el alta lo tuviera)")
    sin_aire = await _prediccion_en(ctx, 27, 36)
    estado = ctx.estado("prediccion_silent")
    comprobar(estado.attributes.get("metodo") == "SGD" and abs(sin_aire - p_27_30) < 15,
              f"sin aire vuelve al SGD con lo aprendido a 30 °C de aire ({sin_aire} W, con aire a 30 °C {p_27_30})")
    await _cambiar_opciones(ctx, sensor_t_ext=AIRE)
    otra_vez = await _prediccion_en(ctx, 27, 36)
    comprobar(otra_vez == a36, f"y al volver a poner el aire recupera su efecto ({otra_vez}, antes {a36})")

    await hass.services.async_call(DOMINIO, "reset_modelo", {}, blocking=True)
    await hass.async_block_till_done()
    reseteado = await _prediccion_en(ctx, 26, 35)
    guardado = json.loads(fichero.read_text("utf-8"))["data"]
    comprobar(reseteado == 872.0 and not guardado.get("kalman") and not guardado.get("rango"),
              f"reset_modelo vuelve a los priores y olvida el filtro y el rango ({reseteado})")
    ctx.poner(CONSIGNA, 30)


async def _rango_sgd(ctx: Contexto) -> None:
    """Una muestra suelta de invierno no debe recortar la predicción del verano."""
    print("\n  · el rango cuenta con lo aprendido por SGD")
    hass, entrada, modelo = ctx.hass, ctx.entrada, importar("modelo")
    fichero = ctx.directorio / ".storage" / "bomba_calor_predictor_model"

    async def cargar(datos: dict) -> None:
        # Descargar antes de escribir: la descarga guarda lo pendiente.
        await hass.config_entries.async_unload(entrada.entry_id)
        fichero.write_text(json.dumps({"version": 1, "minor_version": 1, "key": "bomba_calor_predictor_model",
                                       "data": datos}), "utf-8")
        await hass.config_entries.async_setup(entrada.entry_id)
        await hass.async_block_till_done()

    # Casa el 26/12/2026: una muestra de Boost con 12,9 °C de agua y 21,8 °C de aire.
    ctx.poner(BOMBA, "off")
    pesos = {"silent": {"w0": 950.5975, "w2": 13.093791}, "boost": {"w0": 1899.6197, "w2": 3.876011}}
    filtro, _ = modelo.aprender(modelo.estado_inicial(pesos["boost"]), 1696, 12.9, 21.8)
    await cargar({"weights": {**pesos, "boost": modelo.pesos(filtro)}, "samples": {"silent": 1138, "boost": 149},
                  "kalman": {"boost": filtro}, "rango": {"boost": {"t_agua": [12.9, 12.9], "t_aire": [21.8, 21.8]}}})
    await _prediccion_en(ctx, 28, 33)
    verano = float(ctx.estado("prediccion_boost").state)
    comprobar(abs(verano - 2004) < 5, f"Boost con 28/33 °C predice como en verano ({verano} W; antes 1743, real ~2010)")
    await _prediccion_en(ctx, 12.9, 13.9)
    invierno = float(ctx.estado("prediccion_boost").state)
    comprobar(abs(invierno - 1686) < 2, f"y con 12,9/13,9 °C no cambia ({invierno} W)")
    silent = await _prediccion_en(ctx, 12.9, 13.9)
    comprobar(abs(silent - 1119.5) < 1, f"Silent sin muestras con aire tampoco cambia ({silent} W)")

    # Lo mismo cuando la primera muestra con aire llega con esta versión.
    await cargar({"weights": pesos, "samples": {"silent": 1138, "boost": 148}, "rango_sgd": True})
    ctx.poner(CONSIGNA, 30)
    ctx.poner(T_AGUA_2, 13.0, unit_of_measurement="°C")
    ctx.poner(AIRE, 14.0, unit_of_measurement="°C")
    ctx.poner(CONSUMO, 1025, unit_of_measurement="W")
    ctx.poner(BOMBA, "on")
    await ctx.ciclo(11)
    rango = ctx.coord.rangos.get("silent")
    comprobar(rango == {"t_agua": [13.0, 32.0], "t_aire": [14.0, 39.0]},
              f"la primera muestra amplía el rango del verano, no lo sustituye ({rango})")
    ctx.poner(BOMBA, "off")
    await hass.services.async_call(DOMINIO, "reset_modelo", {}, blocking=True)
    await hass.async_block_till_done()


async def _compresor(ctx: Contexto) -> None:
    print("\n  · compresor: aprende solo con el compresor en marcha y estable")
    ctx.poner(COMPRESOR, "off")
    rechazo = await _cambiar_opciones(ctx, sensor_compresor="binary_sensor.no_existe")
    comprobar(rechazo is None or bool(rechazo.get("errors")), "un compresor que no existe se rechaza")
    fin = await _cambiar_opciones(ctx, sensor_compresor=COMPRESOR)
    comprobar(fin is not None and fin.get("type") == "create_entry", "el compresor se añade desde las opciones")
    if fin is None or fin.get("type") != "create_entry":
        return
    ctx.poner(T_AGUA_2, 27.0, unit_of_measurement="°C")
    ctx.poner(AIRE, 30.0, unit_of_measurement="°C")
    ctx.poner(CONSUMO, 1100, unit_of_measurement="W")
    ctx.poner(BOMBA, "on")
    n = ctx.muestras["silent"]
    await ctx.ciclo(11)
    comprobar(ctx.muestras["silent"] == n
              and ctx.coord.entrenamiento["condiciones"].get("compresor_en_marcha") is False,
              "con el interruptor encendido pero el compresor parado no aprende")
    ctx.poner(COMPRESOR, "on")
    await ctx.ciclo(5)
    comprobar(ctx.muestras["silent"] == n
              and ctx.coord.entrenamiento["condiciones"].get("compresor_estable") is False,
              "a los 5 minutos de arrancar el compresor aún no (el consumo sube durante ~5 min)")
    await ctx.ciclo(6)
    comprobar(ctx.muestras["silent"] == n + 1, f"a los 11 minutos sí ({ctx.muestras})")
    ctx.reloj.avanzar(1)
    ctx.poner(COMPRESOR, "off")
    ctx.reloj.avanzar(1)
    ctx.poner(COMPRESOR, "on")
    await ctx.ciclo(3)
    comprobar(ctx.muestras["silent"] == n + 1,
              "si el compresor para y vuelve a arrancar entre dos lecturas, no aprende con el arranque")
    ctx.poner(COMPRESOR, "unavailable")
    await ctx.ciclo(11)
    comprobar(ctx.muestras["silent"] == n + 1, "con el compresor sin valor tampoco")
    ctx.poner(COMPRESOR, "on")
    fin = await _cambiar_opciones(ctx, sensor_compresor=None)
    antes = ctx.muestras["silent"]
    await ctx.ciclo(5)
    comprobar(fin is not None and ctx.muestras["silent"] > antes,
              "sin el compresor configurado aprende como antes (con el interruptor)")


async def _guardado(ctx: Contexto) -> None:
    print("\n  · guardado en disco mientras aprende sin parar")
    coordinador = importar("coordinator")
    fichero = ctx.directorio / ".storage" / "bomba_calor_predictor_model"
    coord, retraso = ctx.coord, coordinador.RETRASO_GUARDADO
    await coord._store.async_save(coord._datos())
    al_empezar = coord._samples["silent"]

    def en_disco() -> int:
        return json.loads(fichero.read_text("utf-8"))["data"]["samples"]["silent"]

    async def aprender(veces: int) -> None:
        for _ in range(veces):
            coord._samples["silent"] += 1
            coord._guardar_luego()
            await asyncio.sleep(0.05)

    try:
        coordinador.RETRASO_GUARDADO = 0.4
        await aprender(4)
        comprobar(en_disco() == al_empezar, "no escribe en cada muestra")
        await aprender(12)
        primera = en_disco()
        comprobar(primera > al_empezar, f"pero escribe aunque no deje de aprender ({al_empezar} → {primera})")
        await aprender(12)
        comprobar(en_disco() > primera, "y sigue escribiendo con lo último")
    finally:
        coordinador.RETRASO_GUARDADO = retraso
        coord._samples["silent"] = al_empezar
        await coord._store.async_save(coord._datos())


async def _recarga(ctx: Contexto) -> None:
    from homeassistant.config_entries import ConfigEntryState

    hass, entrada = ctx.hass, ctx.entrada
    print("\n  · descarga y borrado")
    await hass.config_entries.async_unload(entrada.entry_id)
    await hass.async_block_till_done()
    from homeassistant.exceptions import ServiceValidationError

    try:
        await hass.services.async_call(DOMINIO, "reset_modelo", {}, blocking=True)
        aviso = None
    except ServiceValidationError as err:
        aviso = err.translation_key
    comprobar(entrada.state is ConfigEntryState.NOT_LOADED and hass.services.has_service(DOMINIO, "reset_modelo")
              and aviso == "no_cargada",
              f"descargada, los servicios siguen (async_setup) y avisan de que no está cargada ({aviso})")
    await hass.config_entries.async_setup(entrada.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(DOMINIO, "reset_modelo", {}, blocking=True)
    comprobar(entrada.state is ConfigEntryState.LOADED, "y al volver a cargar, funcionan")
    await hass.config_entries.async_remove(entrada.entry_id)
    await hass.async_block_till_done()
    comprobar(not hass.config_entries.async_entries(DOMINIO), "la entrada se borra sin errores")


def test_home_assistant() -> None:
    try:
        import homeassistant  # noqa: F401
    except ImportError:
        # Cuenta como fallo: un «Todo OK» sin el bloque de HA engañaría.
        print("\nAVISO: Home Assistant no instalado: se saltan las pruebas de integración")
        fallos.append("bloque de Home Assistant saltado (instala homeassistant en el venv)")
        return

    print("\nIntegración en un Home Assistant real")
    directorio = Path(tempfile.mkdtemp(prefix="bomba_calor_"))
    try:
        (directorio / "custom_components").mkdir()
        (directorio / "custom_components" / DOMINIO).symlink_to(BASE)
        asyncio.run(_recorrido(directorio))
    finally:
        shutil.rmtree(directorio, ignore_errors=True)


if __name__ == "__main__":
    test_manifest_y_traducciones()
    test_home_assistant()
    print()
    if fallos:
        print(f"{len(fallos)} FALLOS:")
        for f in fallos:
            print(f"  - {f}")
    else:
        print("Todo OK")
    # os._exit y no sys.exit: con HA 2026.9 y el Python 3.14 del venv, el
    # intérprete da un segfault al cerrarse si hay cualquier entrada de
    # configuración cargada (lo mismo pasa en Integracion_Matriculas).
    sys.stdout.flush()
    sys.stderr.flush()
    import os

    os._exit(1 if fallos else 0)
