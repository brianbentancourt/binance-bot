# config.py
import json
import os

CONFIG_FILE = "config.json"
ENV_FILE = ".env"

# Variables de entorno que pisan lo que haya en config.json. Sirven para no
# escribir las credenciales en disco (útil en un VPS o en Docker).
ENV_OVERRIDES = {
    "api_key": "BINANCE_API_KEY",
    "api_secret": "BINANCE_SECRET_KEY",
    "testnet_api_key": "TESTNET_API_KEY",
    "testnet_api_secret": "TESTNET_SECRET_KEY",
    # El token de Telegram también es un secreto: mejor en el .env que en
    # config.json, que se abre y se comparte con más facilidad.
    "notify_telegram_token": "NOTIFY_TELEGRAM_TOKEN",
    "notify_telegram_chat_id": "NOTIFY_TELEGRAM_CHAT_ID",
}

# Claves que NUNCA deben persistirse si vinieron del entorno.
SECRET_KEYS = ("api_key", "api_secret", "testnet_api_key", "testnet_api_secret",
               "notify_telegram_token")


def get_default_config():
    """Devuelve un diccionario con la configuración por defecto."""
    return {
        # --- Credenciales: separadas para que un descuido no opere en real ---
        "api_key": "",
        "api_secret": "",
        "testnet_api_key": "",
        "testnet_api_secret": "",
        "testnet": True,

        # --- Mercado y estrategia ---
        "symbol": "BTCUSDT",
        "interval": "1h",
        # ma_cross: cruce de medias. tendencia: comprado mientras el cierre esté
        # sobre su media de N velas (pensada para interval=1d y stop ancho).
        "estrategia": "ma_cross",
        "tendencia_periodo": 100,
        "ma_fast": 10,
        "ma_slow": 50,
        "exit_on_cross": False,   # cerrar también si las medias se cruzan a la baja
        "take_profit": 0.0,       # 0 = sin objetivo fijo; 0.04 = +4%

        # --- Tamaño de la posición ---
        "usdt_amount": 1000.0,    # capital asignado al bot
        "risk": 0.01,
        # fixed_fraction: la posición es capital*risk (comportamiento histórico).
        # risk_based: se arriesga capital*risk y el tamaño sale de la distancia
        # al stop. Cambiarlo agranda MUCHO la posición: leer el Readme antes.
        "sizing_mode": "fixed_fraction",
        "max_position_pct": 0.25,  # tope duro del tamaño, sobre el capital

        # --- Salida y protección ---
        "trailing_stop": 0.02,
        "stop_on_exchange": True,   # deja el stop puesto en Binance
        "stop_limit_offset": 0.002,  # cuánto por debajo del disparo va el límite

        # --- Frenos de riesgo (0 = desactivado) ---
        "max_daily_loss_pct": 0.05,
        "max_daily_trades": 0,
        "max_consecutive_losses": 0,
        "max_drawdown_pct": 0.20,

        # --- Operativa ---
        "poll_seconds": 60,
        # Los resultados de testnet van a otro archivo: mezclarlos con los reales
        # falsearía el análisis y la comparación contra el backtest.
        "trades_file": "trades.csv",
        "trades_file_testnet": "trades_testnet.csv",

        # --- Alertas (Telegram) ---
        "notify_enabled": True,
        "notify_telegram_token": "",
        "notify_telegram_chat_id": "",
    }


def active_keys(config):
    """Devuelve el par de claves que corresponde al modo activo."""
    if config.get("testnet"):
        clave = config.get("testnet_api_key") or ""
        secreto = config.get("testnet_api_secret") or ""
        # Compatibilidad: configuraciones viejas tenían un único par de claves.
        if not clave and not secreto:
            clave, secreto = config.get("api_key", ""), config.get("api_secret", "")
        return clave, secreto
    return config.get("api_key", ""), config.get("api_secret", "")


def modo(config):
    """'simulado', 'testnet' o 'real'. Lo simulado tiene prioridad: nunca opera."""
    if config.get("simulado"):
        return "simulado"
    return "testnet" if config.get("testnet") else "real"


def config_simulacion(base, symbol, capital=1000.0):
    """Configuración para simular la tendencia diaria sobre un par.

    Parte de la del usuario (Telegram, etc.) pero no la modifica ni la guarda.
    Los frenos van apagados a propósito: el objetivo es medir la estrategia, y
    un freno que la corta a mitad de camino mediría otra cosa."""
    cfg = dict(base)
    cfg.update({
        "simulado": True, "symbol": symbol, "interval": "1d",
        "estrategia": "tendencia", "tendencia_periodo": 100,
        "exit_on_cross": True, "take_profit": 0.0,
        "usdt_amount": float(capital),
        # 95% y no 100%: deja margen para la comisión y el deslizamiento.
        "sizing_mode": "fixed_fraction", "risk": 0.95,
        # Ancho a propósito: la salida normal es la media. En el backtest, stops
        # más ajustados empeoran el resultado; éste es sólo para derrumbes.
        "trailing_stop": 0.50, "stop_on_exchange": True,
        "max_daily_loss_pct": 0.0, "max_daily_trades": 0,
        "max_consecutive_losses": 0, "max_drawdown_pct": 0.0,
    })
    return cfg


def state_file(config):
    """Archivo de estado del modo activo. Cada par simulado tiene el suyo."""
    if modo(config) == "simulado":
        return os.path.join("simulacion", f"state_{config['symbol']}.json")
    return "state.json"


def trades_file(config):
    """Archivo de operaciones que corresponde al modo activo.

    Testnet y real nunca comparten archivo: un PnL de juguete mezclado con el
    real haría mentir al análisis y a la comparación contra el backtest."""
    if modo(config) == "simulado":
        return os.path.join("simulacion", f"trades_{config['symbol']}.csv")
    if config.get("testnet"):
        return config.get("trades_file_testnet") or "trades_testnet.csv"
    return config.get("trades_file") or "trades.csv"


def validate_config(config):
    """Devuelve una lista de problemas. Vacía si la configuración es usable."""
    problemas = []

    try:
        rapida, lenta = int(config["ma_fast"]), int(config["ma_slow"])
        if rapida <= 0 or lenta <= 0:
            problemas.append("Los periodos de las medias deben ser mayores que cero.")
        elif rapida >= lenta:
            problemas.append(f"La media rápida ({rapida}) debe ser menor que la lenta ({lenta}).")
    except (KeyError, TypeError, ValueError):
        problemas.append("Los periodos de las medias deben ser números enteros.")

    for clave, minimo, maximo in [
        ("risk", 0.0, 1.0),
        ("trailing_stop", 0.0, 1.0),
        ("take_profit", 0.0, 10.0),
        ("max_position_pct", 0.0, 1.0),
        ("stop_limit_offset", 0.0, 0.5),
        ("max_daily_loss_pct", 0.0, 1.0),
        ("max_drawdown_pct", 0.0, 1.0),
    ]:
        try:
            valor = float(config[clave])
        except (KeyError, TypeError, ValueError):
            problemas.append(f"'{clave}' debe ser un número.")
            continue
        if not (minimo <= valor <= maximo):
            problemas.append(f"'{clave}' = {valor} está fuera del rango [{minimo}, {maximo}].")

    if float(config.get("risk", 0)) <= 0:
        problemas.append("'risk' debe ser mayor que cero o el bot no puede comprar nada.")
    if float(config.get("trailing_stop", 0)) <= 0:
        problemas.append("'trailing_stop' debe ser mayor que cero o la posición no tiene stop.")
    if float(config.get("usdt_amount", 0)) <= 0:
        problemas.append("'usdt_amount' debe ser mayor que cero.")

    estrategia = config.get("estrategia", "ma_cross")
    if estrategia not in ("ma_cross", "tendencia"):
        problemas.append("'estrategia' debe ser 'ma_cross' o 'tendencia'.")
    elif estrategia == "tendencia":
        try:
            if int(config.get("tendencia_periodo", 100)) <= 1:
                problemas.append("'tendencia_periodo' debe ser mayor que 1.")
        except (TypeError, ValueError):
            problemas.append("'tendencia_periodo' debe ser un número entero.")

    if config.get("sizing_mode") not in ("fixed_fraction", "risk_based"):
        problemas.append("'sizing_mode' debe ser 'fixed_fraction' o 'risk_based'.")

    try:
        if int(config.get("poll_seconds", 60)) < 5:
            problemas.append("'poll_seconds' no debería bajar de 5 segundos (límites de la API).")
    except (TypeError, ValueError):
        problemas.append("'poll_seconds' debe ser un número entero.")

    # La simulación no usa claves: sólo lee precios públicos.
    if modo(config) != "simulado":
        clave, secreto = active_keys(config)
        if not clave or not secreto:
            problemas.append(f"Faltan las credenciales para el modo {modo(config)}.")

    return problemas


def _cargar_dotenv():
    """Carga el archivo .env al entorno del proceso.

    Se hace acá y no en cada punto de entrada: antes vivía en Bot.setup(), así
    que cualquier script que llamara a load_config() por su cuenta (el chequeo
    de testnet, la GUI al validar) no veía las credenciales del .env y reportaba
    que faltaban. Poniéndolo donde se aplican las variables, nadie puede
    olvidarse.
    """
    try:
        from dotenv import load_dotenv
    except ImportError:
        return False
    # Se busca en el directorio de trabajo, igual que config.json. Sin ruta
    # explícita, load_dotenv() busca desde la ubicación de este archivo: dentro
    # de un .exe eso es la carpeta temporal de PyInstaller, y el .env que el
    # usuario dejó junto al ejecutable nunca se encontraría.
    # override=False: una variable de entorno real siempre gana sobre el .env.
    return load_dotenv(dotenv_path=os.path.join(os.getcwd(), ENV_FILE),
                       override=False)


def apply_env_overrides(config):
    """Pisa las credenciales con las del entorno (o del .env), si están definidas."""
    _cargar_dotenv()
    for clave, variable in ENV_OVERRIDES.items():
        valor = os.getenv(variable)
        if valor:
            config[clave] = valor
    return config


def load_config(aplicar_entorno=True):
    """Carga la configuración desde config.json, completando lo que falte.

    Las credenciales del entorno se aplican en memoria pero nunca se guardan
    en disco.
    """
    defaults = get_default_config()

    if not os.path.exists(CONFIG_FILE):
        print(f"No se encontró {CONFIG_FILE}, creando uno nuevo con valores por defecto.")
        save_config(defaults)
        config = dict(defaults)
        return apply_env_overrides(config) if aplicar_entorno else config

    try:
        # utf-8-sig: el Bloc de notas de Windows guarda con BOM y json.load
        # lo rechaza. Sin esto, un archivo editado a mano se descarta en
        # silencio y el bot arranca con los valores por defecto.
        with open(CONFIG_FILE, 'r', encoding='utf-8-sig') as f:
            config = json.load(f)
        if not isinstance(config, dict):
            raise ValueError("el contenido no es un objeto JSON")
    except (json.JSONDecodeError, IOError, ValueError) as e:
        print(f"Error al leer {CONFIG_FILE}: {e}. Se usará la configuración por defecto.")
        config = dict(defaults)
        return apply_env_overrides(config) if aplicar_entorno else config

    faltantes = [k for k in defaults if k not in config]
    if faltantes:
        print(f"Advertencia: faltan claves en {CONFIG_FILE}: {faltantes}. "
              f"Se añadirán con valores por defecto.")
        for k in faltantes:
            config[k] = defaults[k]
        save_config(config)

    return apply_env_overrides(config) if aplicar_entorno else config


def save_config(config_data):
    """Guarda el diccionario de configuración en config.json (escritura atómica)."""
    try:
        tmp = CONFIG_FILE + ".tmp"
        # Encoding explícito: sin él se usa el del sistema (cp1252 en Windows)
        # y un símbolo con acentos rompería el archivo.
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(config_data, f, indent=4, ensure_ascii=False)
        os.replace(tmp, CONFIG_FILE)
        return True, f"Configuración guardada en {CONFIG_FILE}"
    except (IOError, OSError) as e:
        return False, f"Error al guardar la configuración: {e}"
