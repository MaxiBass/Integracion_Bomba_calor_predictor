"""Constantes del componente bomba_calor_predictor."""

DOMAIN = "bomba_calor_predictor"
STORAGE_KEY = "bomba_calor_predictor_model"
STORAGE_VERSION = 1
UPDATE_INTERVAL_MINUTES = 5

# Sin sensor de aire: consumo = w0 + w2*T_agua, aprendido por SGD (como
# hasta la v1.1.2).
# Con sensor de aire (v1.2.0): consumo = w0 + w2*T_agua + w1*(T_aire - 30),
# aprendido por mínimos cuadrados recursivos (modelo.py). En casa, en Silent,
# el control de la bomba baja la frecuencia del compresor cuanto más calor
# hace: ~1350 W con 26-27 °C de aire y ~930 W con 36-39 °C, con el agua igual
# (DECISIONES §R.8). El w1 de los priores es 0 (no se incluye aquí para que
# los pesos del SGD sigan siendo w0 y w2).
PRIORS = {
    "silent": {
        "w0": 950.0,
        "w2": -3.0,   # efecto T_agua: mas fria -> mas consumo
    },
    "boost": {
        "w0": 1900.0,
        "w2": 15.0,
    },
}

# Clamps para evitar divergencia. Solo recortan la prediccion publicada; el
# entrenamiento usa la prediccion sin recortar.
# Silent llegaba hasta 1200 W, pero en casa la bomba consume 1050-1330 W en
# Silent (sube con el agua) y el modelo daba 1303 W a 26 C: la prediccion se
# quedaba pegada al tope y el umbral de encendido de la piscina, ~130 W corto.
# 1500 W deja margen hasta el agua a 32 C (~1385 W) sin solaparse con Boost.
CLAMP = {
    "silent": {"min": 300.0,  "max": 1500.0},
    "boost":  {"min": 1500.0, "max": 3000.0},
}

# Limites de los pesos (regularizacion implicita)
WEIGHT_LIMITS = {
    "w0": (-500.0, 4000.0),
    "w2": (-100.0, 100.0),
}

DEFAULT_LEARNING_RATE = 0.0001
# Mismo rango en el alta, las opciones y el servicio set_learning_rate: con 0
# el modelo no aprende nunca. El tope sale de la estabilidad del SGD con
# T_agua sin centrar: cada muestra es estable solo si
# lr * (1 + T_agua²) < 2, es decir lr < ~0,0025 con el agua a 28 °C y
# < ~0,0019 a 32 °C. Con 0,001 queda margen hasta ~44 °C. Antes se admitía
# hasta 0,1, que diverge en una sola muestra (DECISIONES §R.7).
MIN_LEARNING_RATE = 0.000001
MAX_LEARNING_RATE = 0.001
# Segundos de retraso al guardar el modelo tras aprender una muestra (una
# cada 5 min como mucho). Al descargar la entrada o parar HA se guarda ya.
RETRASO_GUARDADO = 600
MIN_CONSUMO_VALIDO = 200.0
MARGEN_MODULACION = 1.0
MIN_TIEMPO_ESTABLE_MINUTOS = 10

# Mínimos cuadrados recursivos (con sensor de aire), DECISIONES §R.8.
# Entradas centradas: [1, T_agua - 27, T_aire - 30]; así b0 es el consumo con
# el agua a 27 °C y el aire a 30 °C, y los números quedan bien condicionados.
T_AGUA_REF = 27.0
T_AIRE_REF = 30.0
# Ruido de una muestra (W): el consumo en Silent salta entre escalones de
# frecuencia de ~100-250 W que el modelo no puede saber de antemano.
MCR_RUIDO_W = 60.0
# Olvido por muestra: memoria efectiva de ~2000 muestras (unas dos
# temporadas en casa). Sin olvido el modelo se vuelve rígido con los años;
# con más olvido persigue la última semana y empeora al empezar el verano.
MCR_OLVIDO = 0.9995
# Incertidumbre al empezar: consumo base (W), pendiente del agua y del aire (W/°C).
MCR_SIGMA_INICIAL = (200.0, 30.0, 30.0)
# Fuera de las temperaturas ya aprendidas no se extrapola la recta: se usa
# el borde, con este margen (°C). El control de la bomba no es lineal fuera
# del verano: en diciembre, con 9-15 °C de aire, gastaba ~1000-1050 W.
MARGEN_EXTRAPOLACION = 2.0
# Temperaturas con las que aprendió el SGD de casa (horas en Silent del
# verano de 2026). El SGD no guardaba su rango: al pasar al filtro, la
# primera muestra dejaba como «aprendidas» solo sus propias temperaturas. Una
# sola muestra de Boost en diciembre (12,9 °C de agua, 21,8 °C de aire)
# recortaba así la predicción del verano a ~1740 W, cuando gasta ~2010 W.
RANGO_SGD = {"t_agua": [25.0, 32.0], "t_aire": [26.0, 39.0]}
METODO_SGD = "SGD"
METODO_MCR = "mínimos cuadrados recursivos"

# Config Flow - claves
CONF_SENSOR_T_AGUA   = "sensor_t_agua"
CONF_SENSOR_CONSUMO  = "sensor_consumo"
CONF_SENSOR_MODO     = "sensor_modo"
CONF_SWITCH_BOMBA    = "switch_bomba"
CONF_NUMBER_SETPOINT = "number_setpoint"
CONF_LEARNING_RATE   = "learning_rate"
CONF_MODO_SILENT     = "modo_silent_value"
CONF_MODO_BOOST      = "modo_boost_value"
# Opcionales (v1.2.0). «sensor_t_ext» es el nombre que ya usaba la versión de
# tres parámetros (la entrada de casa lo conserva en `data`, DECISIONES §R.6).
CONF_SENSOR_T_EXT     = "sensor_t_ext"
CONF_SENSOR_COMPRESOR = "sensor_compresor"

# Valores por defecto entity_ids (los de casa desde el 18/12/2026, con la
# bomba por RS485; antes, los de localtuya)
DEFAULT_T_AGUA   = "sensor.temperatura_del_agua_con_bomba_encendida"
DEFAULT_CONSUMO  = "sensor.consumo_bomba_piscina"
DEFAULT_MODO     = "select.bomba_calor_rs485_modo_combinado"
DEFAULT_BOMBA    = "switch.bomba_calor_rs485"
DEFAULT_SETPOINT = "number.bomba_calor_rs485_consigna_ajuste"
DEFAULT_SILENT_V = "Silent_heat"
DEFAULT_BOOST_V  = "Boost_heat"
